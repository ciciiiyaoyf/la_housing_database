"""Fixed-specification county finalization from nonmissing live DuckDB inputs.

Reproduce with ``python -m src.forecasting.final_county``. Historical results
are revised-history assessments, never an untouched or real-time final test.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from src.forecasting.payment_bvar import design, spectral_radius
from src.forecasting.final_core import fit, paths

AS_OF = "2026-12-10"
FLOOR = "2015-01"
VALIDATION = ["2020-12", "2021-03", "2021-06", "2021-09", "2021-12"]
RETROSPECTIVE = [str(p) for p in pd.period_range("2023-01", "2025-04", freq="3M")]
HORIZONS = [3, 6, 12]
ALIASES = {"p": "zhvi", "r": "zori_smoothed_sa", "i": "active_inventory",
           "m": "mortgage_rate_30y_monthly_average", "u": "unemployment_rate",
           "s": "homes_sold", "n": "new_listings", "c": "cpi_u_all_items_la_nsa"}
LEVEL = {"m", "u"}


def configurations():
    result = []
    for cohort in ["price_only", "price_rent"]:
        core = ["p"] + (["r"] if cohort == "price_rent" else []) + ["i"]
        for family, extra in [("M1", []), ("M2", ["m"]), ("M3", ["u"]), ("M8", ["m", "u", "c"])]:
            vs = core + extra
            result.append(dict(spec_id=f"county_{family}_{cohort}", family=family,
                               variables=vs, cohort=cohort,
                               outcomes=[v for v in vs if v in {"p", "r", "i", "s"}]))
    result.append(dict(spec_id="county_M4_price_only", family="M4", variables=["p", "i", "s", "n"],
                       cohort="price_only", outcomes=["p", "i", "s"]))
    return result


def dump(path, value):
    Path(path).write_text(json.dumps(value, indent=2, default=str), encoding="utf-8")


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1048576), b""):
            h.update(block)
    return h.hexdigest()


def load_inputs(database, output, *, as_of=AS_OF):
    """Read values and exact five-key source lineage, without reading raw files."""
    output = Path(output)
    with duckdb.connect(str(database), read_only=True) as connection:
        universe = connection.execute("""SELECT geo_id, min(geo_name) county_name,
            min(county_fips) county_fips FROM metadata.geography
            WHERE geo_type='county' AND state_fips='06' GROUP BY geo_id ORDER BY geo_id""").df()
        facts = connection.execute("""SELECT f.*, fm.relative_path archive_path,
            fm.download_url, fm.provider_release_date, fm.provider_release_date_status
            FROM analytics.fact_housing_observation f LEFT JOIN raw.file_manifest fm
            ON (f.source_id,f.source_vintage,f.retrieved_at,f.source_filename,f.checksum_sha256)
              =(fm.source_id,fm.data_vintage,fm.retrieved_at,fm.source_filename,fm.checksum_sha256)
            WHERE f.geo_id IN (SELECT unnest(?)) AND f.variable_id IN (SELECT unnest(?))
            ORDER BY f.geo_id,f.variable_id,f.observation_date""",
            [universe.geo_id.tolist() + ["US", "METRO_31080"], list(ALIASES.values())]).df()
        dictionary = connection.execute("SELECT * FROM metadata.variable_dictionary WHERE variable_id IN (SELECT unnest(?))",
                                        [list(ALIASES.values())]).df()
    if len(universe) != 58:
        raise ValueError(f"Expected 58 California counties in live geography reference, found {len(universe)}")
    if facts.duplicated(["geo_id", "variable_id", "observation_date"]).any():
        raise ValueError("Duplicate fact key or ambiguous source-manifest join")
    dates = pd.to_datetime(facts.observation_date)
    if not dates.dt.is_month_end.all():
        raise ValueError("Non-month-end observation")
    # A monthly average can exist for an unfinished current month. Its period
    # end is not yet observed: preserve it in an exclusion audit, not training.
    facts[dates > pd.Timestamp(as_of)].to_csv(output / "unfinished_month_exclusions.csv", index=False)
    facts = facts[dates <= pd.Timestamp(as_of)].copy()
    dates = pd.to_datetime(facts.observation_date)
    observed = facts[facts.value.notna()]
    if observed.archive_path.isna().any() or not observed.checksum_sha256.str.fullmatch(r"[a-fA-F0-9]{64}", na=False).all():
        raise ValueError("Observed facts lack exact checksummed source lineage")
    if observed.is_imputed.fillna(True).any() or observed.is_interpolated.fillna(True).any():
        raise ValueError("Filled or unclassified observed inputs are prohibited")
    facts.to_csv(output / "fact_inputs_and_provenance.csv", index=False)
    dictionary.to_csv(output / "source_variable_dictionary.csv", index=False)
    facts["month_key"] = dates.dt.to_period("M")
    panels, coverage, exclusions = {}, [], []
    for county in universe.itertuples():
        parts = {}
        for alias, variable in ALIASES.items():
            source_geo = "US" if alias == "m" else ("METRO_31080" if alias == "c" else county.geo_id)
            series = facts[(facts.geo_id == source_geo) & (facts.variable_id == variable)]
            # LA metropolitan CPI has no geographic support for other counties here.
            if alias == "c" and county.geo_id != "COUNTY_06037":
                series = series.iloc[:0]
            values = pd.Series(series.value.to_numpy(float), index=pd.PeriodIndex(series.month_key, freq="M"))
            parts[alias] = values
            good = values.dropna()
            latest_source = series[series.value.notna()].sort_values("observation_date").tail(1)
            latest_metadata = {key: (latest_source.iloc[0][key] if len(latest_source) else "")
                               for key in ["source_vintage", "retrieved_at", "source_filename", "checksum_sha256"]}
            coverage.append(dict(geo_id=county.geo_id, alias=alias, variable_id=variable,
                                 source_geo_id=source_geo, nonmissing=len(good),
                                 first_nonmissing=str(good.index.min()) if len(good) else "",
                                 latest_nonmissing=str(good.index.max()) if len(good) else "",
                                 internal_missing_months="|".join(map(str, pd.period_range(good.index.min(), good.index.max(), freq="M").difference(good.index))) if len(good) else "",
                                 geography_eligible=alias != "c" or county.geo_id == "COUNTY_06037", **latest_metadata))
        panel = pd.DataFrame(parts).sort_index()
        panel = panel.reindex(pd.period_range(panel.index.min(), panel.index.max(), freq="M"))
        missing_core = [a for a in ["p", "i"] if not panel[a].notna().any()]
        exclusions.append(dict(geo_id=county.geo_id, county_fips=county.county_fips,
                               county_name=county.county_name, eligible_core=not missing_core,
                               reason="eligible_live_core" if not missing_core else "no_nonmissing_live_DuckDB_core:" + "|".join(missing_core)))
        if not missing_core:
            panels[county.geo_id] = panel
    pd.DataFrame(coverage).to_csv(output / "input_coverage.csv", index=False)
    pd.DataFrame(exclusions).to_csv(output / "county_universe_and_exclusions.csv", index=False)
    rows = []
    for geo, panel in panels.items():
        table = panel.copy()
        table.insert(0, "month", table.index.to_timestamp("M").strftime("%Y-%m-%d"))
        table.insert(0, "geo_id", geo)
        table.insert(0, "geo_level", "county")
        rows.append(table.reset_index(drop=True))
    pd.concat(rows, ignore_index=True).to_csv(output / "model_panel.csv", index=False)
    return panels, facts


def specification_sample(panel, variables):
    absent = [v for v in variables if not panel[v].notna().any()]
    if absent:
        return None, None, "required_series_absent=" + "|".join(absent)
    start = max([pd.Period(FLOOR, "M")] + [panel[v].first_valid_index() for v in variables])
    complete = panel[variables].notna().all(axis=1)
    endpoint = complete[complete].index.max() if complete.any() else None
    return start, endpoint, "" if endpoint is not None else "no_complete_joint_month"


def metrics_from_forecasts(forecasts):
    keys = ["geo_id", "cohort", "spec_id", "family", "phase", "estimator", "outcome", "horizon", "train_start"]
    use = forecasts[forecasts.actual.notna() & forecasts.phase.isin(["validation", "retrospective"])].copy()
    if use.empty:
        return pd.DataFrame()
    use["direction_correct"] = (np.sign(use.predicted - use.origin_value) == np.sign(use.actual - use.origin_value)).astype(float)
    result = use.groupby(keys).agg(n=("error", "size"), origins=("origin", lambda s: "|".join(sorted(s))),
                                  rmse=("error", lambda s: float(np.sqrt(np.mean(s * s)))),
                                  mae=("error", lambda s: float(np.mean(np.abs(s)))),
                                  directional_accuracy=("direction_correct", "mean"),
                                  stable_all=("stable", "all"), variables=("variables", "first")).reset_index()
    result["expected_origins"] = result.phase.map({"validation": 5, "retrospective": 10})
    result["complete_origin_cohort"] = result.n.eq(result.expected_origins)
    join = [k for k in keys if k != "estimator"]
    for base in ["AR3", "NAIVE"]:
        b = result[result.estimator == base][join + ["n", "origins", "rmse", "mae"]].rename(columns={c: c + "_" + base for c in ["n", "origins", "rmse", "mae"]})
        result = result.merge(b, on=join, how="left")
        result["matched_" + base] = result.n.eq(result["n_" + base]) & result.origins.eq(result["origins_" + base])
        result["rmse_improvement_vs_" + base + "_pct"] = np.where(result["matched_" + base], 100 * (1 - result.rmse / result["rmse_" + base]), np.nan)
    return result


def select_validation(metrics):
    """Freeze selection solely on the five validation origins, never assessment."""
    q = metrics[metrics.phase.eq("validation") & metrics.complete_origin_cohort].copy()
    q = q[((q.outcome == "r") & (q.cohort == "price_rent")) | ((q.outcome != "r") & (q.cohort == "price_only"))]
    q = q[q.stable_all & q.matched_AR3 & q.matched_NAIVE]
    expected = "|".join(VALIDATION)
    q = q[q.origins.eq(expected)]
    # Comparable designs must share the same start within a county/outcome.
    if (q.groupby(["geo_id", "outcome", "horizon"]).train_start.nunique() > 1).any():
        raise ValueError("Validation candidates have incomparable training starts")
    q["complexity"] = q.apply(lambda r: 0 if r.estimator == "NAIVE" else (1 if r.estimator == "AR3" else 1 + 3 * len(r.variables.split("|"))), axis=1)
    q = q.sort_values(["rmse", "complexity", "mae", "spec_id", "estimator"], kind="stable")
    selected = q.drop_duplicates(["geo_id", "outcome", "horizon"]).copy()
    selected["selection_basis"] = "validation_only; five fixed origins; RMSE then simpler tie then MAE; stable candidates"
    selected["production_ready"] = False
    selected["test_used_for_selection"] = False
    return selected


def export_stata_input(output, forecasts, metrics, selected, specs, *, as_of=AS_OF):
    """One explicit estimator per native Stata job; no model-type ambiguity."""
    native = output / "stata_input"
    native.mkdir(exist_ok=True)
    config_by_id = {s["spec_id"]: s for s in specs}
    complete = metrics[(metrics.phase == "validation") & metrics.complete_origin_cohort]
    columns = ["geo_id", "spec_id", "estimator", "outcome", "horizon"]
    eligible = set(map(tuple, complete[columns].to_numpy()))
    frozen = set(map(tuple, selected[columns].to_numpy()))
    keep = []
    for row in forecasts.itertuples():
        key = tuple(getattr(row, k) for k in columns)
        keep.append(row.phase == "current" or (row.phase == "validation" and key in eligible)
                    or (row.phase == "retrospective" and key in frozen))
    wanted = forecasts[keep].copy()
    specrows, jobs, references, mappings = {}, [], [], []

    def native_spec(source, estimator, outcome):
        cfg = config_by_id[source]
        sid = source if estimator == "BVAR" else source + "_" + estimator + "_" + outcome
        vs = cfg["variables"] if estimator == "BVAR" else [outcome]
        specrows[sid] = dict(spec_id=sid, family=cfg["family"] if estimator == "BVAR" else estimator,
                            variables="|".join(vs), lags=3, **{"lambda": .2}, window_months=0,
                            model_type="AR" if estimator == "AR3" else estimator)
        return sid

    for identifier, row in enumerate(wanted.itertuples(), 500000):
        sid = native_spec(row.spec_id, row.estimator, row.outcome)
        jobs.append(dict(job_id=identifier, geo_level="county", geo_id=row.geo_id, spec_id=sid,
                         origin_month=row.origin, phase=row.phase, horizon=row.horizon,
                         train_start=row.train_start, outcomes=row.outcome, issue_month=as_of[:7]))
        references.append(dict(job_id=identifier, outcome=row.outcome, forecast=row.predicted))
        mappings.append(dict(job_id=identifier, source_job_id=row.job_id, source_spec_id=row.spec_id,
                             estimator=row.estimator, outcome=row.outcome))
    selection = []
    for row in selected.itertuples():
        value = row._asdict()
        value.update(geo_level="county", source_spec_id=row.spec_id,
                     spec_id=native_spec(row.spec_id, row.estimator, row.outcome))
        selection.append(value)
    pd.DataFrame(jobs).to_csv(native / "forecast_jobs.csv", index=False)
    pd.DataFrame(references).to_csv(native / "python_reference_forecasts.csv", index=False)
    pd.DataFrame(mappings).to_csv(native / "source_job_mapping.csv", index=False)
    pd.DataFrame(specrows.values()).to_csv(native / "model_specifications.csv", index=False)
    pd.DataFrame(selection).to_csv(native / "selected_models.csv", index=False)
    # Panel values are the unchanged export of this live-DuckDB calculation.
    (native / "model_panel.csv").write_bytes((output / "model_panel.csv").read_bytes())
    pd.DataFrame([dict(alias=a, variable_id=v, transformation="level" if a in LEVEL else "logdiff100",
                       source_geography="US" if a == "m" else "LA metro; LA County only" if a == "c" else "native county")
                  for a, v in ALIASES.items()]).to_csv(native / "variable_contract.csv", index=False)
    (native / "data").mkdir(exist_ok=True)
    for name in ["model_panel.csv", "variable_contract.csv"]:
        (native / "data" / name).write_bytes((native / name).read_bytes())
    dump(native / "export_notes.json", dict(one_estimator_per_job=True,
         schedule="All successful complete validation candidates; frozen choices only on retrospective/current dates",
         benchmark_variables="Single outcome only; model_type AR or NAIVE; preserved matched-system training start and origin",
         current_endpoint_policy="County benchmark current origins retain the latest matched-system joint endpoint; no independent univariate endpoint extension",
         matrix_fixture_mapping="source_job_mapping.csv links BVAR jobs to parent python_coefficients.csv and python_covariance.csv",
         native_stata_execution="Not executed; no local Stata installation", job_count=len(jobs)))
    dump(native / "input_manifest.json", dict(source_of_record="live DuckDB; exact parent input export",
         provenance_file="../fact_inputs_and_provenance.csv", provenance_sha256=sha256(output / "fact_inputs_and_provenance.csv"),
         raw_archives_read=False, files={p.relative_to(native).as_posix(): sha256(p) for p in native.rglob("*")
                                        if p.is_file() and p.name != "input_manifest.json"}))


def run_county(database: Path, output: Path, *, as_of=AS_OF, example_target="2027-03"):
    as_of = pd.Timestamp(as_of).date().isoformat()
    target_period = pd.Period(example_target, "M")
    if target_period <= pd.Period(as_of[:7], "M"):
        raise ValueError("Example forecast target must be after the issue month")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    panels, facts = load_inputs(database, output, as_of=as_of)
    specs = configurations()
    spec_by_id = {s["spec_id"]: s for s in specs}
    table = pd.DataFrame([{**s, "variables": "|".join(s["variables"]), "outcomes": "|".join(s["outcomes"]),
                           "lags": 3, "lambda": .2, "window_months": 0, "model_type": "BVAR"} for s in specs])
    table.to_csv(output / "model_specifications.csv", index=False)
    config = dict(as_of=as_of, example_target=str(target_period), database=str(Path(database).resolve()), access="read_only", source="live DuckDB only",
                  eligible_counties=sorted(panels), lag=3, prior_lambda=.2, common_holdback=6, minimum_responses="max(36, regressors+12)",
                  training_floor=FLOOR, training_start_rule="max(floor, first nonmissing of required variables), frozen; stop at any gap",
                  validation_origins=VALIDATION, retrospective_origins=RETROSPECTIVE, horizons=HORIZONS,
                  selection="validation only, complete5 origins, stable candidates; min RMSE then simpler tie then MAE",
                  primary_cohorts="price/inventory/sales: price_only; rent: price_rent; do not mix unequal histories",
                  current_benchmark_inputs="Keep winning matched-system inputs and start; no univariate endpoint extension",
                  retrospective_warning="Previously examined revised-history dates, not untouched or real-time final test",
                  reason_for_rerun="Re-estimate the fixed specification on current live DuckDB histories; eligibility is actual nonmissing core coverage",
                  cpi_geography="LA metro CPI only for LA County; no substitution elsewhere", production_ready=False,
                  specifications=specs)
    dump(output / "config.json", config)
    samples, available, failures = {}, [], []
    for geo, panel in panels.items():
        for spec in specs:
            start, endpoint, reason = specification_sample(panel, spec["variables"])
            samples[(geo, spec["spec_id"])] = (start, endpoint, reason)
            available.append(dict(geo_id=geo, spec_id=spec["spec_id"], family=spec["family"], cohort=spec["cohort"],
                                  train_start=str(start) if start is not None else "", joint_endpoint=str(endpoint) if endpoint is not None else "",
                                  eligibility_reason=reason, variables="|".join(spec["variables"])))
    pd.DataFrame(available).to_csv(output / "specification_availability.csv", index=False)
    forecasts, diagnostics, jobs, coefficients, covariance, point_fixtures = [], [], [], [], [], []
    next_job = 500000

    def execute(geo, spec, phase, origin, horizons, wanted=None):
        nonlocal next_job
        start, endpoint, reason = samples[(geo, spec["spec_id"])]
        vs = spec["variables"]
        common = dict(geo_id=geo, spec_id=spec["spec_id"], family=spec["family"], cohort=spec["cohort"],
                      phase=phase, origin=str(origin), train_start=str(start) if start is not None else "", variables="|".join(vs))
        if reason:
            failures.append({**common, "reason": reason})
            return
        origin = pd.Period(origin, "M")
        try:
            fitted = fit(panels[geo], vs, start, origin, lag=3, prior_lambda=.2, holdback=6, minimum_responses=36, level_vars=LEVEL)
            predictions = paths(fitted, horizon=max(horizons))
            ar_radii = {}
            for j, v in enumerate(vs):
                x, y = design(fitted.values[:, j:j+1], 3, 6)
                beta = np.linalg.lstsq(x, y, rcond=None)[0]
                ar_radii[v] = spectral_radius(beta, 1, 3)
            diagnostics.append({**common, "response_rows": fitted.n, "regressors": fitted.q, "spectral_radius": fitted.radius,
                                "stable": fitted.radius < 1, "level_months": len(fitted.raw), "training_end": str(origin)})
            for h in horizons:
                job_id = next_job
                next_job += 1
                outputs = spec["outcomes"] if wanted is None else sorted({o for o, hh, e in wanted if hh == h})
                if not outputs:
                    continue
                jobs.append(dict(job_id=job_id, geo_level="county", geo_id=geo, spec_id=spec["spec_id"], origin_month=str(origin),
                                 phase=phase, horizon=h, train_start=str(start), outcomes="|".join(outputs)))
                for j, v in enumerate(vs):
                    for q in range(fitted.q):
                        coefficients.append(dict(job_id=job_id, equation=v, coefficient_index=q+1, value=float(fitted.beta[q, j])))
                    for jj, vv in enumerate(vs):
                        covariance.append(dict(job_id=job_id, equation=v, column_equation=vv, value=float(fitted.sigma[j, jj])))
                target = origin + h
                for estimator, pred in predictions.items():
                    for outcome in outputs:
                        j = vs.index(outcome)
                        value = float(pred[h-1, j])
                        point_fixtures.append(dict(job_id=job_id, estimator=estimator, outcome=outcome, horizon=h, predicted=value))
                        if wanted is not None and (outcome, h, estimator) not in wanted:
                            continue
                        actual = panels[geo].at[target, outcome] if phase != "current" and target in panels[geo].index else np.nan
                        stable = fitted.radius < 1 if estimator == "BVAR" else (ar_radii[outcome] < 1 if estimator == "AR3" else True)
                        forecasts.append({**common, "job_id": job_id, "estimator": estimator, "outcome": outcome, "horizon": h,
                                          "target_month": str(target), "origin_value": float(fitted.base[j]), "predicted": value,
                                          "actual": actual, "error": value-actual, "stable": bool(stable), "response_rows": fitted.n,
                                          "training_end": str(origin), "information_status": "revised-history; release vintages not reconstructed"})
        except (ValueError, np.linalg.LinAlgError, FloatingPointError) as exc:
            failures.append({**common, "reason": str(exc)})

    # Do not calculate the later assessment until the validation selection is saved.
    for geo in panels:
        for spec in specs:
            for origin in VALIDATION:
                execute(geo, spec, "validation", origin, HORIZONS)
    validation = metrics_from_forecasts(pd.DataFrame(forecasts))
    selected = select_validation(validation)
    selected.to_csv(output / "selected_validation_models.csv", index=False)
    dump(output / "selection_lock.json", dict(test_used_for_selection=False, validation_origins=VALIDATION,
         selected_sha256=sha256(output / "selected_validation_models.csv"), config_sha256=sha256(output / "config.json"),
         retrospective_lock=True, independent_final_test_available=False))
    for geo in panels:
        for spec in specs:
            for origin in RETROSPECTIVE:
                execute(geo, spec, "retrospective", origin, HORIZONS)
    for (geo, sid), group in selected.groupby(["geo_id", "spec_id"]):
        endpoint = samples[(geo, sid)][1]
        if endpoint is None:
            continue
        wanted = {(r.outcome, int(r.horizon), r.estimator) for r in group.itertuples()}
        # March is an illustration of the actual distance from joint data endpoint.
        march_h = target_period.ordinal - endpoint.ordinal
        if march_h > 0:
            # Keep the fixed twelve-month-choice policy for the example target;
            # only add if this system won that outcome's 12-month validation choice.
            wanted |= {(r.outcome, march_h, r.estimator) for r in group.itertuples() if r.horizon == 12}
        execute(geo, spec_by_id[sid], "current", endpoint, sorted({h for o, h, e in wanted}), wanted)
    predictions = pd.DataFrame(forecasts)
    metrics = metrics_from_forecasts(predictions)
    predictions.to_csv(output / "forecasts.csv", index=False)
    metrics.to_csv(output / "metrics.csv", index=False)
    pd.DataFrame(diagnostics).to_csv(output / "fit_diagnostics.csv", index=False)
    pd.DataFrame(failures).to_csv(output / "failed_jobs.csv", index=False)
    pd.DataFrame(jobs).to_csv(output / "forecast_jobs.csv", index=False)
    pd.DataFrame(coefficients).to_csv(output / "python_coefficients.csv", index=False)
    pd.DataFrame(covariance).to_csv(output / "python_covariance.csv", index=False)
    pd.DataFrame(point_fixtures).to_csv(output / "python_point_forecasts.csv", index=False)
    current = predictions[predictions.phase == "current"].copy()
    current["issue_date"] = as_of
    current["joint_data_age_months"] = current.origin.map(lambda x: pd.Period(as_of[:7], "M").ordinal - pd.Period(x, "M").ordinal)
    current["target_timing"] = current.target_month.map(lambda x: "future" if pd.Period(x, "M") > pd.Period(as_of[:7], "M") else "elapsed_or_current; not future forecast")
    current["operational_status"] = np.where(current.stable, "available_research_projection; no real-time validation", "blocked_unstable_selected_model")
    current.to_csv(output / "current_forecasts.csv", index=False)
    operational = []
    for choice in selected.itertuples():
        found = current[(current.geo_id == choice.geo_id) & (current.spec_id == choice.spec_id)
                        & (current.estimator == choice.estimator) & (current.outcome == choice.outcome)
                        & (current.horizon == choice.horizon)]
        blocked = [r["reason"] for r in failures if r["geo_id"] == choice.geo_id
                   and r["spec_id"] == choice.spec_id and r["phase"] == "current"]
        operational.append(dict(geo_id=choice.geo_id, outcome=choice.outcome, horizon=choice.horizon,
                                estimator=choice.estimator, spec_id=choice.spec_id,
                                train_start=choice.train_start, common_endpoint=str(samples[(choice.geo_id, choice.spec_id)][1]),
                                current_forecast_available=bool(len(found)),
                                status=found.iloc[0].operational_status if len(found) else "blocked_current_training_input_or_fit",
                                reason="|".join(blocked), production_ready=False))
    pd.DataFrame(operational).to_csv(output / "selected_operational_status.csv", index=False)
    target_status = []
    for geo in panels:
        for outcome in ["p", "r", "i", "s"]:
            for h in HORIZONS:
                found = selected[(selected.geo_id == geo) & (selected.outcome == outcome) & (selected.horizon == h)]
                target_status.append(dict(geo_id=geo, outcome=outcome, horizon=h, selected=bool(len(found)),
                                          reason="validation_choice_frozen" if len(found) else "no_complete_stable_five_origin_validation_candidate; inspect failed_jobs and input_coverage"))
    pd.DataFrame(target_status).to_csv(output / "target_selection_status.csv", index=False)
    assess = metrics[metrics.phase == "retrospective"].copy()
    keys = ["geo_id", "spec_id", "estimator", "outcome", "horizon"]
    comparison = selected.merge(assess[keys + ["n", "rmse", "mae", "directional_accuracy", "stable_all", "origins"]], on=keys, how="left", suffixes=("_validation", "_retrospective"))
    comparison["assessment_status"] = np.where(comparison.n_retrospective.eq(10) & comparison.stable_all_retrospective.eq(True), "retrospective_complete_stable; not independent test", "assessment_incomplete_or_unstable; no promotion")
    comparison.to_csv(output / "selected_model_assessment.csv", index=False)
    coverage = pd.read_csv(output / "input_coverage.csv")
    freshness = []
    for choice in selected.itertuples():
        for alias in choice.variables.split("|"):
            row = coverage[(coverage.geo_id == choice.geo_id) & (coverage.alias == alias)].iloc[0].to_dict()
            row.update(outcome=choice.outcome, horizon=choice.horizon, estimator=choice.estimator,
                       spec_id=choice.spec_id, training_start=choice.train_start,
                       joint_training_end=str(samples[(choice.geo_id, choice.spec_id)][1]), issue_date=as_of)
            freshness.append(row)
    pd.DataFrame(freshness).to_csv(output / "selected_input_freshness.csv", index=False)
    pd.DataFrame([dict(alias=a, variable_id=v, transformation="identity percentage-point level" if a in LEVEL else "100 * difference(natural logarithm)",
                       inverse="identity" if a in LEVEL else "origin level * exp(cumulative predicted growth / 100)",
                       missing_policy="no filling; complete monthly training rows required", source_frequency_rule="already monthly source-specific facts; US mortgage variable is average of weekly observations") for a, v in ALIASES.items()]).to_csv(output / "variable_dictionary.csv", index=False)
    dump(output / "transformation_log.json", dict(calendar_reindex_before_differencing=True, levels=sorted(LEVEL), logs=sorted(set(ALIASES)-LEVEL),
         holdback=6, all_geography_target_values_native=True, raw_archives_read=False, interpolation=False,
         selection_does_not_use_retrospective=True, benchmark_stability="independent AR3 spectral radius; constant-level NAIVE marked stable by definition",
         example_target=str(target_period), example_policy="uses frozen 12-month selected specification with target-specific step count; not a newly tuned horizon"))
    dump(output / "run_summary.json", dict(eligible_counties=len(panels), excluded_counties=58-len(panels),
         successful_fits=len(diagnostics), failed_fit_attempts=len(failures), forecast_rows=len(predictions),
         selected_assignments=len(selected), selection_estimator_counts=selected.estimator.value_counts().to_dict(),
         current_rows=len(current), production_ready=False, independent_final_test_available=False))
    export_stata_input(output, predictions, metrics, selected, specs, as_of=as_of)
    dump(output / "calculation_manifest.json", dict(command=f'.venv\\Scripts\\python.exe -m src.forecasting.final_county --database "{Path(database)}" --output "{output}" --as-of {as_of} --example-target {target_period}',
         module_sha256=sha256(__file__), kernel_sha256=sha256(Path(__file__).with_name("final_core.py")),
         input_sha256=sha256(output / "fact_inputs_and_provenance.csv"),
         files={p.relative_to(output).as_posix(): sha256(p) for p in output.rglob("*") if p.is_file() and p != output / "calculation_manifest.json"},
         no_raw_archive_inputs=True, source_metadata_fields=["source_vintage", "retrieved_at", "checksum_sha256", "source_filename", "geo_id"],
         information_warning="All historical validation/assessment uses revised histories; final independent evaluation remains future work"))
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("database/housing.duckdb"))
    parser.add_argument("--output", type=Path, default=Path("output/forecasting/finalization_2026_12_10/county"))
    parser.add_argument("--as-of", default=AS_OF)
    parser.add_argument("--example-target", default="2027-03")
    args = parser.parse_args()
    selected = run_county(args.database, args.output, as_of=args.as_of, example_target=args.example_target)
    print(f"County validation choices saved: {len(selected)}; research status, no untouched final test.")


if __name__ == "__main__":
    main()
