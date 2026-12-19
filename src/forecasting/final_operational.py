"""Operational LA ZIP fallbacks from the already frozen validation ranking.

The original research choices remain immutable. This layer skips candidates
that cannot produce a continuous, stable CURRENT fit; it never uses later
forecast errors or searches for new specifications or hyperparameters.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from .final_core import benchmark, fit
from .final_zip import ALIASES, VALIDATION
from .payment_bvar import iterate

FAMILIES = {"M1", "M2", "M3", "M4", "M8"}
ISSUE_DATE = "2026-12-10"
ISSUE_MONTH = "2026-12"
MARCH = pd.Period("2027-03", "M")


def rent_release_boundaries(facts):
    """Index the second month of each consecutive observed ZIP rent pair from different files.

    Use the live manifest-checked facts returned by load_live_panels. Downloading
    identical file contents again does not create a new rent series.
    """
    rent = facts.loc[
        facts.geo_id.str.startswith("ZIP_") & facts.variable_id.eq(ALIASES["r"]) & facts.value.notna(),
        ["geo_id", "month", "source_id", "checksum_sha256"],
    ].sort_values(["geo_id", "month"])
    rent["checksum_sha256"] = rent["checksum_sha256"].str.lower()
    previous = rent.groupby("geo_id", sort=False).shift()
    changed = rent.month.eq(previous.month + 1) & (
        rent.source_id.ne(previous.source_id) | rent.checksum_sha256.ne(previous.checksum_sha256)
    )
    return rent.loc[changed].groupby("geo_id", sort=False).month.agg(tuple).to_dict()


def crosses_rent_release(boundaries, choice, origin):
    """Both rent months must be inside this model's training window."""
    if choice.outcome != "r" or not origin:
        return False
    start, end = pd.Period(choice.train_start, "M"), pd.Period(origin, "M")
    return any(start < month <= end for month in boundaries.get(choice.geo_id, ()))


def _hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, default=str, allow_nan=False)+"\n", encoding="utf-8")


def _true(series):
    if series.dtype == bool:
        return series
    return series.astype(str).str.lower().eq("true")


def ranked_candidates(metrics, original, configuration):
    """Filter and order the original validation cohort, without later scores."""
    selected = metrics[
        metrics.phase.eq("validation") & metrics.geo_id.eq(original.geo_id)
        & metrics.outcome.eq(original.outcome) & metrics.horizon.eq(original.horizon)
        & metrics.n.eq(5) & metrics.origins.eq("|".join(VALIDATION))
        & metrics.train_start.eq(original.train_start) & _true(metrics.stable_all)
    ].copy()
    selected = selected[selected.spec_id.isin(configuration) & selected.estimator.isin(["BVAR", "AR3", "NAIVE"])]
    selected = selected[np.isfinite(selected.rmse) & np.isfinite(selected.mae)]
    if selected.duplicated(["spec_id", "estimator"]).any():
        raise ValueError("Duplicate candidate in frozen validation cohort")
    selected = selected.sort_values(["rmse", "mae", "spec_id", "estimator"], kind="stable").reset_index(drop=True)
    selected.insert(0, "validation_rank", np.arange(1, len(selected)+1))
    if selected.empty:
        raise ValueError("Frozen selected cell has no eligible validation candidates")
    best = selected.iloc[0]
    if best.spec_id != original.source_spec_id or best.estimator != original.estimator:
        raise ValueError("Frozen original choice does not match eligible validation rank 1")
    if not np.isclose(best.rmse, original.rmse, rtol=1e-12, atol=1e-10):
        raise ValueError("Frozen original validation score changed")
    return selected


def choose_available(candidates, evaluate):
    """Stop at the first healthy current candidate; no forecast errors enter."""
    attempts = []
    for candidate in candidates.itertuples(index=False):
        result = evaluate(candidate)
        attempts.append(dict(validation_rank=candidate.validation_rank, source_spec_id=candidate.spec_id,
                             estimator=candidate.estimator, validation_rmse=candidate.rmse,
                             current_status=result["status"], current_reason=result.get("reason", ""),
                             current_origin=result.get("origin", ""), current_radius=result.get("radius")))
        if result["status"] == "available_stable":
            return candidate, result, attempts
    return None, None, attempts


def load_live_panels(database, source, geographies, *, issue_date=ISSUE_DATE):
    """Reconcile the saved input export to fresh canonical DuckDB cells."""
    saved = pd.read_csv(source/"model_panel.csv", dtype={"geo_id": str, "month": str})
    saved = saved[saved.geo_id.isin(geographies)].copy()
    if saved.duplicated(["geo_id", "month"]).any():
        raise ValueError("Duplicate saved ZIP input month")
    with duckdb.connect(str(database), read_only=True) as connection:
        facts = connection.execute("""
            SELECT f.*, fm.relative_path AS archive_path
            FROM analytics.fact_housing_observation f
            LEFT JOIN raw.file_manifest fm
            ON (f.source_id,f.source_vintage,f.retrieved_at,f.source_filename,f.checksum_sha256)
             =(fm.source_id,fm.data_vintage,fm.retrieved_at,fm.source_filename,fm.checksum_sha256)
            WHERE f.geo_id IN (SELECT unnest(?))
              AND f.variable_id IN (SELECT unnest(?))
              AND f.observation_date >= DATE '2015-01-01'
              AND f.observation_date <= ?
            ORDER BY f.geo_id,f.variable_id,f.observation_date
        """, [list(geographies)+["COUNTY_06037", "US", "METRO_31080"], list(ALIASES.values()), issue_date]).fetchdf()
    facts = facts[~(facts.geo_id.eq("COUNTY_06037") & facts.variable_id.isin(["zhvi", "zori_smoothed_sa"]))].copy()
    dates = pd.to_datetime(facts.observation_date)
    if not dates.dt.is_month_end.all() or not dates.eq(dates.dt.normalize()).all():
        raise ValueError("Canonical input dates must be calendar month ends")
    facts["month"] = dates.dt.to_period("M")
    if facts.duplicated(["geo_id", "variable_id", "month"]).any():
        raise ValueError("Duplicate canonical input or manifest join")
    populated = facts[facts.value.notna()]
    if populated.is_imputed.fillna(True).any() or populated.is_interpolated.fillna(True).any():
        raise ValueError("Filled or unclassified canonical input")
    if populated.archive_path.isna().any() or not populated.checksum_sha256.str.fullmatch(r"[0-9a-fA-F]{64}", na=False).all():
        raise ValueError("Missing checksummed canonical source provenance")
    lookup = {(geo, variable): pd.Series(group.value.to_numpy(float), index=pd.PeriodIndex(group.month, freq="M"))
              for (geo, variable), group in facts.groupby(["geo_id", "variable_id"])}
    calendar = pd.period_range("2015-01", pd.Timestamp(issue_date).to_period("M"), freq="M")
    panels, flat = {}, []
    compared = 0
    for geography in geographies:
        panel = pd.DataFrame(index=calendar)
        for alias, variable in ALIASES.items():
            source_geo = geography if alias in ("p", "r") else "US" if alias == "m" else "METRO_31080" if alias == "c" else "COUNTY_06037"
            panel[alias] = lookup.get((source_geo, variable), pd.Series(dtype=float))
        prior = saved[saved.geo_id.eq(geography)].set_index("month").loc[:, list(ALIASES)]
        prior.index = pd.PeriodIndex(prior.index, freq="M")
        if not prior.index.equals(panel.index):
            raise ValueError(f"Saved/live calendars differ for {geography}")
        if not np.isclose(prior.to_numpy(float), panel.to_numpy(float), rtol=1e-12, atol=1e-9, equal_nan=True).all():
            raise ValueError(f"Saved/live input values differ for {geography}; rerun frozen experiment before fallback")
        compared += panel.size
        panels[geography] = panel
        exported = panel.copy()
        exported.insert(0, "month", exported.index.astype(str))
        exported.insert(0, "geo_id", geography)
        exported.insert(0, "geo_level", "zip")
        flat.append(exported.reset_index(drop=True))
    return panels, pd.concat(flat, ignore_index=True), facts, compared


class CurrentEvaluator:
    """Memoize actual fits across horizon-specific validation choices."""
    def __init__(self, panels, configuration, *, issue_date=ISSUE_DATE, example_target="2027-03"):
        self.panels, self.configuration = panels, configuration
        self.issue_date = pd.Timestamp(issue_date)
        self.issue_month = self.issue_date.to_period("M")
        self.example_target = pd.Period(example_target, "M")
        if self.example_target <= self.issue_month:
            raise ValueError("Example forecast target must be after the issue month")
        self.cache = {}
        self.fit_count = 0

    def __call__(self, candidate):
        config = self.configuration[candidate.spec_id]
        variables = config["variables"] if candidate.estimator == "BVAR" else [candidate.outcome]
        panel = self.panels[candidate.geo_id]
        complete = panel[variables].notna().all(axis=1) & (panel.index.to_timestamp("M") <= self.issue_date)
        origin = complete[complete].index.max() if complete.any() else None
        key = (candidate.geo_id, candidate.spec_id if candidate.estimator == "BVAR" else candidate.estimator,
               tuple(variables), candidate.train_start, str(origin))
        if key in self.cache:
            return self.cache[key]
        result = dict(status="blocked_current_fit", reason="", origin=str(origin) if origin is not None else "",
                      radius=None, variables=variables, source_spec_id=candidate.spec_id)
        try:
            if origin is None:
                raise ValueError("no_common_endpoint")
            if origin > self.issue_month:
                raise ValueError("input_endpoint_after_issue_month")
            horizon = max(12, self.example_target.ordinal-origin.ordinal)
            self.fit_count += 1
            if candidate.estimator == "BVAR":
                fitted = fit(panel, variables, candidate.train_start, origin, lag=3, prior_lambda=.2, holdback=6, minimum_responses=36)
                radius = fitted.radius
                # BVAR health is not coupled to AR3 rank or AR3 forecast behavior.
                prediction = iterate(fitted.beta, fitted.values, fitted.lag, horizon)
                for column, variable in enumerate(variables):
                    if variable not in fitted.level_vars:
                        with np.errstate(over="raise", invalid="raise"):
                            prediction[:, column] = fitted.base[column]*np.exp(np.cumsum(prediction[:, column])/100)
                if not np.isfinite(prediction).all():
                    raise ValueError("nonfinite_current_BVAR_forecast")
                result["predictions"] = {variable: prediction[:, j] for j, variable in enumerate(variables)}
            else:
                prediction, radius = benchmark(panel, candidate.outcome, candidate.train_start, origin, candidate.estimator, horizon)
                if not np.isfinite(prediction).all():
                    raise ValueError("nonfinite_current_benchmark_forecast")
                result["predictions"] = {candidate.outcome: prediction}
            result["radius"] = float(radius)
            if not np.isfinite(radius) or radius >= 1:
                result.update(status="unstable_current_fit", reason=f"current_spectral_radius={radius}")
            else:
                result["status"] = "available_stable"
        except (ValueError, np.linalg.LinAlgError, FloatingPointError) as error:
            result["reason"] = str(error)
        self.cache[key] = result
        return result


def run(database: Path, source: Path, config_path: Path, output: Path, *, issue_date=ISSUE_DATE, example_target="2027-03"):
    issue_date = pd.Timestamp(issue_date).date().isoformat()
    issue_month = pd.Period(issue_date[:7], "M")
    target_period = pd.Period(example_target, "M")
    if target_period <= issue_month:
        raise ValueError("Example forecast target must be after the issue month")
    output.mkdir(parents=True, exist_ok=True)
    configuration = json.loads(config_path.read_text(encoding="utf-8"))
    if configuration["fixed_lag"] != 3 or configuration["prior_lambda"] != .2 or configuration["common_holdback"] != 6:
        raise ValueError("Original fixed model settings changed")
    config = {row["spec_id"]: row for row in configuration["specifications"] if row["family"] in FAMILIES}
    metrics = pd.read_csv(source/"matched_metrics.csv", dtype={"geo_id": str, "train_start": str})
    frozen = pd.read_csv(source/"selected_models.csv", dtype={"geo_id": str, "train_start": str}).fillna({"current_reason": ""})
    if frozen.duplicated(["geo_id", "outcome", "horizon"]).any():
        raise ValueError("Duplicate frozen selected cell")
    if not frozen.outcome.isin(["p", "r"]).all():
        raise ValueError("Native ZIP inventory and sales are outside this operational task")
    panels, flat, provenance, compared = load_live_panels(database, source, sorted(frozen.geo_id.unique()), issue_date=issue_date)
    rent_boundaries = rent_release_boundaries(provenance)
    evaluate = CurrentEvaluator(panels, config, issue_date=issue_date, example_target=str(target_period))
    flat.to_csv(output/"model_panel.csv", index=False)
    provenance.to_csv(output/"input_values_and_provenance.csv", index=False)
    selected_rows, forecasts, attempts, specs, jobs, references = [], [], [], {}, {}, []
    prior_current = pd.read_csv(source/"current_forecasts.csv", dtype={"geo_id": str})
    previous = {(r.geo_id, r.outcome, r.spec_id, r.origin_month, r.horizon, r.train_start): r.forecast
                for r in prior_current.itertuples(index=False)}
    reused = 0
    for original in frozen.itertuples(index=False):
        candidates = ranked_candidates(metrics, original, config)
        candidate, result, history = choose_available(candidates, evaluate)
        for attempt in history:
            attempts.append(dict(geo_id=original.geo_id, outcome=original.outcome, selection_horizon=original.horizon,
                                 train_start=original.train_start, **attempt))
        first = history[0]
        review_rent = crosses_rent_release(
            rent_boundaries, original, result["origin"] if candidate is not None else first["current_origin"]
        )
        entry = dict(geo_level="zip", geo_id=original.geo_id, outcome=original.outcome, selection_horizon=original.horizon,
                     original_spec_id=original.spec_id, original_source_spec_id=original.source_spec_id,
                     original_estimator=original.estimator, original_validation_rmse=original.rmse,
                     original_saved_current_status=original.current_status, original_saved_current_reason=original.current_reason,
                     original_current_status=first["current_status"], original_current_failure=first["current_reason"],
                     original_current_origin=first["current_origin"], original_current_radius=first["current_radius"],
                     train_start=original.train_start, validation_origins="|".join(VALIDATION), validation_n=5,
                     issue_date=issue_date, issue_month=str(issue_month), untouched_future_test=False,
                     stata_verified=False, production_approved=False, native_zip_inventory=False,
                     fallback_applied=candidate is not None and candidate.validation_rank > 1,
                     rent_join_review_flag=review_rent,
                     rent_join_note="Consecutive ZIP rent observations come from different releases." if review_rent else "",
                     operational_status="blocked_no_healthy_validation_candidate" if candidate is None else "available_stable_research_forecast")
        if candidate is None:
            entry.update(spec_id="", estimator="", fallback_rank=None, validation_rmse=None, current_failure="All eligible validation candidates failed current continuity or stability")
            selected_rows.append(entry)
            continue
        variables = result["variables"]
        spec_id = candidate.spec_id if candidate.estimator == "BVAR" else f"ZIP_{candidate.estimator}_{candidate.outcome}"
        origin = pd.Period(result["origin"], "M")
        entry.update(spec_id=spec_id, source_spec_id=candidate.spec_id, family=config[candidate.spec_id]["family"] if candidate.estimator == "BVAR" else candidate.estimator,
                     estimator=candidate.estimator, variables="|".join(variables), fallback_rank=candidate.validation_rank,
                     validation_rmse=candidate.rmse, validation_mae=candidate.mae,
                     validation_direction_accuracy=candidate.direction_accuracy,
                     validation_rmse_difference=candidate.rmse-original.rmse,
                     validation_rmse_increase_pct=100*(candidate.rmse/original.rmse-1) if original.rmse else None,
                     current_origin=str(origin), current_radius=result["radius"], current_failure="",
                     data_age_months=issue_month.ordinal-origin.ordinal,
                     level_months=origin.ordinal-pd.Period(original.train_start, "M").ordinal+1,
                     response_months=origin.ordinal-pd.Period(original.train_start, "M").ordinal-6,
                     march_2027_horizon=MARCH.ordinal-origin.ordinal, example_target=str(target_period), example_horizon=target_period.ordinal-origin.ordinal,
                     fallback_reason=first["current_reason"] if candidate.validation_rank > 1 else "Original validation choice remains currently estimable and stable",
                     shared_county_controls="|".join(v for v in variables if v in ("ci", "cs", "cn", "cu")),
                     retrospective_used_for_selection=False)
        selected_rows.append(entry)
        specs[spec_id] = dict(spec_id=spec_id, family=entry["family"], variables="|".join(variables), lags=3,
                              **{"lambda": .2}, window_months=0, model_type="AR" if candidate.estimator == "AR3" else candidate.estimator)
        wanted_horizons = sorted({original.horizon, target_period.ordinal-origin.ordinal})
        for horizon in wanted_horizons:
            value = float(result["predictions"][original.outcome][horizon-1])
            saved_key = (original.geo_id, original.outcome, spec_id, str(origin), horizon, original.train_start)
            forecast_source = "current_fit_from_reconciled_live_DuckDB"
            if saved_key in previous:
                if not np.isclose(value, previous[saved_key], rtol=1e-10, atol=1e-8):
                    raise ValueError(f"Previously saved current forecast does not match audited kernel: {saved_key}")
                value = float(previous[saved_key])
                reused += 1
                forecast_source = "reused_saved_current_forecast_verified_against_current_kernel"
            key = (original.geo_id, spec_id, str(origin), horizon, original.train_start, original.outcome)
            if key not in jobs:
                job_id = 800000+len(jobs)
                if job_id >= 900000:
                    raise ValueError("Operational job ID allocation exhausted")
                jobs[key] = dict(job_id=job_id, geo_level="zip", geo_id=original.geo_id, spec_id=spec_id,
                                 origin_month=str(origin), phase="operational", horizon=horizon,
                                 train_start=original.train_start, outcomes=original.outcome, issue_month=str(issue_month))
                references.append(dict(job_id=job_id, outcome=original.outcome, forecast=value))
            forecasts.append(dict(job_id=jobs[key]["job_id"], geo_level="zip", geo_id=original.geo_id,
                                  outcome=original.outcome, selection_horizon=original.horizon, spec_id=spec_id,
                                  estimator=candidate.estimator, fallback_rank=candidate.validation_rank,
                                  fallback_applied=candidate.validation_rank > 1, origin_month=str(origin), horizon=horizon,
                                  target_month=str(origin+horizon), forecast=value, train_start=original.train_start,
                                  level_months=entry["level_months"], response_months=entry["response_months"],
                                  issue_date=issue_date, data_age_months=entry["data_age_months"],
                                  target_status="future" if origin+horizon > issue_month else "elapsed_or_issue_month",
                                  target_purpose=target_period.strftime("%B %Y") if origin+horizon == target_period else "original selected horizon",
                                  radius=result["radius"], validation_rmse=candidate.rmse,
                                  rent_join_review_flag=entry["rent_join_review_flag"],
                                  forecast_source=forecast_source, information_status="Revised-history research forecast; operational fallback preserves original validation ranking; not an untouched test"))
    selected = pd.DataFrame(selected_rows)
    attempts_frame = pd.DataFrame(attempts)
    selected.to_csv(output/"operational_selected_models.csv", index=False)
    pd.DataFrame(forecasts).to_csv(output/"current_forecasts.csv", index=False, float_format="%.17g")
    pd.DataFrame(specs.values()).to_csv(output/"model_specifications.csv", index=False)
    pd.DataFrame(jobs.values()).to_csv(output/"forecast_jobs.csv", index=False)
    pd.DataFrame(references).to_csv(output/"python_reference_forecasts.csv", index=False, float_format="%.17g")
    attempts_frame.to_csv(output/"candidate_attempts.csv", index=False)
    attempts_frame[attempts_frame.current_status.ne("available_stable")].to_csv(output/"current_failures.csv", index=False)
    pd.read_csv(source/"variable_contract.csv").to_csv(output/"variable_contract.csv", index=False)
    available = selected.operational_status.eq("available_stable_research_forecast")
    summary = dict(issue_date=issue_date, selected_cells=len(selected), available_cells=int(available.sum()),
                   blocked_cells=int((~available).sum()), original_choices_retained=int((available & ~selected.fallback_applied).sum()),
                   fallback_cells=int(selected.fallback_applied.sum()), original_current_failure_counts=selected.original_current_status.value_counts().to_dict(),
                   operational_estimator_counts=selected.loc[available, "estimator"].value_counts().to_dict(),
                   original_choices_mutated=False, validation_only_ranking=True, retrospective_used_for_selection=False,
                   new_specifications_or_hyperparameter_tuning=False, input_cells_compared_with_live_DuckDB=compared,
                   live_reconciliation_differences=0, cached_evaluations=len(evaluate.cache), fitting_attempts=evaluate.fit_count,
                   unique_native_jobs=len(jobs), current_forecast_rows=len(forecasts), verified_saved_forecast_rows_reused=reused,
                   rent_join_flagged_selected_cells=int(selected.rent_join_review_flag.sum()),
                   rent_join_flagged_available_cells=int((selected.rent_join_review_flag & available).sum()),
                   current_date_not_forecast_origin=True, march_target=str(MARCH), example_target=str(target_period), untouched_future_test=False,
                   stata_verified=False, production_approved=False, database_mutated=False,
                   interpretation="Unavailable current model inputs do not negate earlier validation performance; fallback is a separate execution decision.",
                   limitations=["Validation has five origins per cell; later historical periods were already examined.",
                                "Univariate benchmarks use their own native target endpoint; BVAR uses its latest complete joint endpoint.",
                                "Internal gaps are never filled, skipped, or bypassed by restarting training.",
                                "ZIP rent flags identify consecutive observed training months from different releases. They do not change model selection or values.",
                                "Forecasts at the selected horizon may refer to an elapsed target month; target_status states this explicitly.",
                                "March forecasts use the same horizon-selected model beyond that horizon when necessary; no separate March ranking was conducted."])
    _json(output/"summary.json", summary)
    _json(output/"operational_policy.json", dict(issue_date=issue_date, original_selection_file=str(source/"selected_models.csv"),
          original_selection_sha256=_hash(source/"selected_models.csv"), validation_metrics_sha256=_hash(source/"matched_metrics.csv"),
          original_configuration_sha256=_hash(config_path), validation_origins=VALIDATION, lag=3, prior_lambda=.2,
          common_holdback=6, minimum_responses="max(36, regressors+12)", families=sorted(FAMILIES),
          ranking="Identical five validation origins and training start; own-model stable at all validation origins; RMSE, MAE, source specification ID, estimator",
          current_gate="Original start through latest common endpoint, all months observed, own model finite and spectral radius <1",
          benchmark_endpoint="Latest nonmissing native outcome month", current_date=issue_date,
          selection_status="Separate operational fallback; original research winners remain frozen", retrospective_scores_used=False))
    _json(output/"live_input_reconciliation.json", dict(database=str(database.resolve()), read_only=True, compared_cells=compared,
          differences=0, saved_model_panel=str(source/"model_panel.csv"), saved_model_panel_sha256=_hash(source/"model_panel.csv")))
    return summary
