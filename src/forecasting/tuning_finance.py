"""Live-DuckDB M5 tuning and explicitly unranked M6/M7 financing audits.

M5 parameters are chosen on the declared validation origins only. M7's modeled
debt is a hindsight construction with too few earlier origins for the same
protocol: its grid is a sensitivity, never an optimized forecasting winner.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .final_m7 import DEBT_VARIABLE, LABEL, load_inputs as load_debt_inputs
from .payment_bvar import VARIABLES as PAYMENT_VARIABLES, load_payment_inputs
from .recent_finance import M5_SPECS, M7_SPECS, M7_ORIGINS, audit_m6
from .recent_run import identity
from .recent_windows import training_start


DEFAULT_WINDOWS = [
    {"window_id": "full", "months": None, "floor": "2015-01"},
    {"window_id": "rolling60", "months": 60, "floor": "2015-01"},
    {"window_id": "rolling48", "months": 48, "floor": "2015-01"},
]
PARAMETERS = ["candidate_id", "window_id", "lag", "prior_lambda", "rate_mode", "rate_prior_mean", "seasonal"]
SCORE_KEYS = ["spec_id", "family", "outcome", "horizon", "phase"] + PARAMETERS


def dump(path, value):
    Path(path).write_text(json.dumps(value, indent=2, default=str, allow_nan=False)+"\n", encoding="utf-8")


def candidate_grid(config):
    """A fully declared grid, including the original lag-3/lambda-.2 baseline."""
    rows = []
    for window, lag, lam, mode, seasonal in itertools.product(
        config.get("windows", DEFAULT_WINDOWS), config.get("lags", [1, 3, 6]),
        config.get("prior_lambdas", [.05, .2, .5]), config.get("rate_modes", ["level", "difference"]),
        config.get("seasonal_options", [False, True]),
    ):
        centers = config.get("rate_prior_means", [1., .95]) if mode == "level" else [0.]
        for center in centers:
            candidate = dict(window_id=window["window_id"], lag=int(lag), prior_lambda=float(lam),
                             rate_mode=mode, rate_prior_mean=float(center), seasonal=bool(seasonal))
            name = f"{window['window_id']}_L{lag}_P{lam:g}_{mode}_R{center:g}_S{int(seasonal)}"
            rows.append(dict(candidate_id=name, **candidate))
    return rows


def score_forecasts(forecasts, expected_origins):
    """Incomplete origin cells remain visible and cannot become winners."""
    records = []
    if forecasts.empty:
        return pd.DataFrame(columns=SCORE_KEYS + ["n", "complete_origins", "stable_all", "rmse", "mae"])
    if not forecasts.stable.map(lambda x:isinstance(x, (bool, np.bool_))).all():
        raise ValueError("Stability flags must be explicit booleans")
    if not forecasts.stable.eq(forecasts.spectral_radius.lt(1)).all():
        raise ValueError("Stability flag disagrees with dynamic radius")
    if not forecasts.train_start.le(forecasts.origin).all():
        raise ValueError("Training begins after forecast origin")
    for row in forecasts[["origin", "horizon", "target_month"]].drop_duplicates().itertuples():
        if pd.Period(row.origin, "M")+row.horizon != pd.Period(row.target_month, "M"):
            raise ValueError("Target month disagrees with forecast horizon")
    actual_keys = ["phase", "origin", "outcome", "horizon"]
    if forecasts.groupby(actual_keys).actual.nunique().gt(1).any():
        raise ValueError("Candidate models disagree on target actuals")
    for keys, group in forecasts.groupby(SCORE_KEYS, sort=True, dropna=False):
        record = dict(zip(SCORE_KEYS, keys))
        if group.origin.duplicated().any():
            raise ValueError("Duplicate financing candidate/target/horizon/origin")
        good = group[np.isfinite(group.actual) & np.isfinite(group.predicted)].copy()
        expected = sorted(expected_origins[record["phase"]])
        errors = good.predicted-good.actual
        records.append(record | dict(
            n=len(good), expected_n=len(expected), origins="|".join(sorted(good.origin)),
            complete_origins=sorted(good.origin)==expected,
            stable_all=bool(len(good) and good.stable.all()),
            unstable_fits=int((~good.stable).sum()), max_radius=float(good.spectral_radius.max()) if len(good) else np.nan,
            rmse=float(np.sqrt(np.mean(errors**2))) if len(good) else np.nan,
            mae=float(np.mean(np.abs(errors))) if len(good) else np.nan,
            train_start_min=min(group.train_start), train_start_max=max(group.train_start),
            train_end_min=min(group.origin), train_end_max=max(group.origin),
            target_start=min(group.target_month), target_end=max(group.target_month),
        ))
    return pd.DataFrame(records)


def select_validation(scores):
    """Publish stable primary choices and a labeled finite-only sensitivity."""
    if not scores.phase.eq("validation").all():
        raise ValueError("M5 selection accepts validation scores only")
    complete = scores[scores.complete_origins & np.isfinite(scores.rmse) & np.isfinite(scores.mae)].copy()
    selected = []
    for policy, stable in [("strict_stable_primary", True), ("finite_only_sensitivity", False)]:
        use = complete[complete.stable_all] if stable else complete
        use = use.sort_values(["rmse", "mae", "lag", "seasonal", "candidate_id"], kind="stable")
        winners = use.groupby(["spec_id", "family", "outcome", "horizon"], sort=True).head(1).copy()
        winners["selection_policy"] = policy
        selected.append(winners)
    return pd.concat(selected, ignore_index=True)


def improvement_comparison(selected, validation_scores, assessment_scores):
    """Compare frozen primary choices with validation-window-tuned old settings.

    The original settings' best finite window is shown even when it failed the
    old stability gate. That eligibility difference remains an explicit column.
    """
    if not validation_scores.phase.eq("validation").all():
        raise ValueError("Baseline window selection accepts validation scores only")
    baseline = validation_scores[
        validation_scores.lag.eq(3) & validation_scores.prior_lambda.eq(.2)
        & validation_scores.rate_mode.eq("level") & validation_scores.rate_prior_mean.eq(1.)
        & ~validation_scores.seasonal & validation_scores.complete_origins
    ].sort_values(["rmse", "mae", "candidate_id"], kind="stable")
    keys = ["spec_id", "outcome", "horizon"]
    baseline = baseline.groupby(keys, sort=True).head(1)
    rows = []
    for chosen in selected[selected.selection_policy.eq("strict_stable_primary")].to_dict("records"):
        old = baseline
        for key in keys:
            old = old[old[key].eq(chosen[key])]
        record = {key: chosen[key] for key in keys+PARAMETERS if key in chosen}
        record.update(validation_rmse=chosen["rmse"], validation_mae=chosen["mae"],
            validation_start=chosen["train_start_min"], validation_last_origin=chosen["train_end_max"],
            baseline_policy="Best complete finite validation window; original lag3/lambda.2/rate-level1/no-seasonal; strict eligibility separately reported")
        if old.empty:
            record["comparison_status"] = "original_baseline_not_in_grid_or_incomplete"
            rows.append(record)
            continue
        old = old.iloc[0]
        record.update(baseline_candidate_id=old.candidate_id, baseline_validation_rmse=old.rmse,
            baseline_validation_mae=old.mae, baseline_validation_stable_all=bool(old.stable_all),
            validation_rmse_improvement_pct=100*(1-chosen["rmse"]/old.rmse) if old.rmse else np.nan,
            validation_mae_improvement_pct=100*(1-chosen["mae"]/old.mae) if old.mae else np.nan)
        for prefix, candidate_id in [("assessment", chosen["candidate_id"]), ("baseline_assessment", old.candidate_id)]:
            score = assessment_scores[assessment_scores.candidate_id.eq(candidate_id)]
            for key in keys:
                score = score[score[key].eq(chosen[key])]
            if len(score) != 1 or not score.iloc[0].complete_origins:
                record[prefix+"_status"] = "missing_or_incomplete"
                continue
            result = score.iloc[0]
            record.update({prefix+"_rmse": result.rmse, prefix+"_mae": result.mae,
                           prefix+"_stable_all": bool(result.stable_all), prefix+"_status": "complete"})
        for metric in ["rmse", "mae"]:
            current, previous = record.get("assessment_"+metric), record.get("baseline_assessment_"+metric)
            record["assessment_"+metric+"_improvement_pct"] = 100*(1-current/previous) if previous and current is not None else np.nan
        record["comparison_status"] = "validation_selected; later period previously examined"
        rows.append(record)
    return pd.DataFrame(rows)


def coverage_rows(panel, family):
    records = []
    for alias in panel:
        good = panel[alias].dropna()
        calendar = pd.period_range(good.index.min(), good.index.max(), freq="M") if len(good) else []
        missing = pd.Index(calendar).difference(good.index)
        records.append(dict(family=family, alias=alias, nonmissing=len(good), distinct_values=int(good.nunique()),
            first_nonmissing=str(good.index.min()) if len(good) else None,
            latest_nonmissing=str(good.index.max()) if len(good) else None,
            internal_missing=len(missing), missing_months="|".join(map(str, missing))))
    return records


def _completed_panel(panel, as_of):
    last = pd.Timestamp(as_of)
    keep = panel.index.to_timestamp("M") <= last
    return panel.loc[keep].copy()


def evaluate(panel, specs, candidates, config, phase, origins, outcomes, family,
             *, floor=None, requests=None):
    """Refit this live-loaded panel; reuse only origin-specific design algebra."""
    from .tuning_core import prepare_design, fit_prepared, predict
    forecasts, diagnostics, failures = [], [], []
    window_map = {w["window_id"]: dict(w) for w in config.get("windows", DEFAULT_WINDOWS)}
    if floor:
        window_map = {name: dict(w, floor=floor) for name, w in window_map.items()}
    for spec_id, variables in specs.items():
        for origin_string in origins:
            origin = pd.Period(origin_string, "M")
            prepared_cache, fitted_cache = {}, {}
            for candidate in candidates:
                key = (spec_id, candidate["candidate_id"])
                allowed = requests.get(key, set()) if requests is not None else None
                if requests is not None and not allowed:
                    continue
                window = window_map[candidate["window_id"]]
                record = dict(geo_level="county", geo_id="COUNTY_06037", family=family,
                    spec_id=spec_id, phase=phase, origin=str(origin), variables="|".join(variables),
                    **candidate)
                try:
                    start = training_start(panel, list(variables), origin, window)
                    record["train_start"] = str(start)
                    design_key = (str(start), candidate["lag"], candidate["rate_mode"], candidate["seasonal"])
                    if design_key not in prepared_cache:
                        try:
                            prepared_cache[design_key] = prepare_design(panel, list(variables), start, origin,
                                lag=candidate["lag"], holdback=config.get("common_holdback", 6),
                                minimum_responses=config.get("minimum_response_rows", 36),
                                rate_mode=candidate["rate_mode"], seasonal=candidate["seasonal"])
                        except (ValueError, np.linalg.LinAlgError, FloatingPointError) as exc:
                            prepared_cache[design_key] = exc
                    prepared = prepared_cache[design_key]
                    if isinstance(prepared, Exception):
                        raise prepared
                    fit_key = design_key + (candidate["prior_lambda"], candidate["rate_prior_mean"])
                    if fit_key not in fitted_cache:
                        fitted = fit_prepared(prepared, prior_lambda=candidate["prior_lambda"], rate_prior_mean=candidate["rate_prior_mean"])
                        fitted_cache[fit_key] = (fitted, predict(fitted, max(config["horizons"])))
                    fitted, prediction = fitted_cache[fit_key]
                    record.update(status="fitted", stable=bool(fitted.radius < 1),
                                  spectral_radius=float(fitted.radius), response_rows=int(fitted.n), regressors=int(fitted.q))
                    if phase == "current":
                        record["operational_status"] = "research_projection" if fitted.radius < 1 else "blocked_unstable_projection"
                    diagnostics.append(record.copy())
                    for outcome in outcomes:
                        for horizon in config["horizons"]:
                            if allowed is not None and (outcome, horizon) not in allowed:
                                continue
                            target = origin+horizon
                            actual = panel.at[target, outcome] if target in panel.index else np.nan
                            value = float(prediction[horizon-1, list(variables).index(outcome)])
                            forecasts.append(record | dict(outcome=outcome, horizon=int(horizon), target_month=str(target),
                                predicted=value, actual=float(actual) if pd.notna(actual) else np.nan,
                                origin_value=float(panel.at[origin, outcome])))
                except (ValueError, KeyError, np.linalg.LinAlgError, FloatingPointError) as exc:
                    failures.append(record | dict(status="failed", reason=str(exc)))
    return pd.DataFrame(forecasts), pd.DataFrame(diagnostics), pd.DataFrame(failures)


def _latest_complete(panel, variables):
    complete = panel[list(variables)].notna().all(axis=1)
    return str(complete[complete].index.max()) if complete.any() else None


def run(database, output, config):
    database, output = Path(database), Path(output)
    output.mkdir(parents=True, exist_ok=True)
    config = dict(config)
    config.setdefault("windows", DEFAULT_WINDOWS)
    config.setdefault("as_of", "2026-12-11")
    before = identity(database)
    config_path, identity_path = output/"resolved_config.json", output/"live_database_identity.json"
    if config_path.exists() and json.loads(config_path.read_text(encoding="utf-8")) != config:
        raise ValueError("Changed financing configuration requires a new output directory")
    if identity_path.exists() and json.loads(identity_path.read_text(encoding="utf-8")) != before:
        raise ValueError("Changed live database requires a new financing output directory")
    dump(config_path, config)
    dump(identity_path, before)
    panel5, facts5, dictionary5 = load_payment_inputs(database)
    panel7, facts7, debt7, lineage7, dictionary7 = load_debt_inputs(database)
    m6data, m6status = audit_m6(database)
    panel5, panel7 = _completed_panel(panel5, config["as_of"]), _completed_panel(panel7, config["as_of"])
    for name, frame in [("m5_fact_provenance", facts5), ("m5_source_dictionary", dictionary5),
                        ("m7_fact_provenance", facts7), ("m7_debt_provenance", debt7),
                        ("m7_debt_dependency_lineage", lineage7), ("m7_source_dictionary", dictionary7),
                        ("m6_input_provenance", m6data)]:
        frame.to_csv(output/(name+".csv"), index=False)
    for name, frame in [("m5", facts5), ("m7", facts7)]:
        frame[pd.to_datetime(frame.observation_date)>pd.Timestamp(config["as_of"])].to_csv(
            output/(name+"_unfinished_month_exclusions.csv"), index=False)
    for family, panel in [("m5", panel5), ("m7", panel7)]:
        panel.rename_axis("month").to_csv(output/(family+"_model_panel.csv"))
    pd.DataFrame(coverage_rows(panel5, "M5")+coverage_rows(panel7, "M7")).to_csv(output/"input_coverage.csv", index=False)
    dump(output/"m6_status.json", m6status)
    grid = candidate_grid(config)
    pd.DataFrame(grid).to_csv(output/"candidate_grid.csv", index=False)
    forecasts, diagnostics, failures = evaluate(panel5, M5_SPECS, grid, config, "validation",
        config["validation_origins"], ["p", "i"], "M5")
    expected = {"validation": config["validation_origins"], "assessment": config["assessment_origins"],
                "exploratory": list(M7_ORIGINS)}
    scores = score_forecasts(forecasts, expected)
    selected = select_validation(scores)
    scores.to_csv(output/"m5_validation_candidates.csv", index=False)
    selected.to_csv(output/"m5_selected.csv", index=False)
    # Freeze the winners before reading any assessment errors. Retain the old
    # fixed specification at each window as an explicit, nonselected contrast.
    baseline = [x for x in grid if x["lag"]==3 and x["prior_lambda"]==.2 and x["rate_mode"]=="level"
                and x["rate_prior_mean"]==1. and not x["seasonal"]]
    requests = {}
    for row in selected.itertuples():
        requests.setdefault((row.spec_id, row.candidate_id), set()).add((row.outcome, row.horizon))
    for spec_id in M5_SPECS:
        for candidate in baseline:
            requests.setdefault((spec_id, candidate["candidate_id"]), set()).update(itertools.product(["p", "i"], config["horizons"]))
    assessment = evaluate(panel5, M5_SPECS, grid, config, "assessment", config["assessment_origins"],
                          ["p", "i"], "M5", requests=requests)
    current_origin5 = _latest_complete(panel5, set().union(*map(set, M5_SPECS.values())))
    current = evaluate(panel5, M5_SPECS, grid, config, "current", [current_origin5], ["p", "i"], "M5", requests=requests)
    all5 = [forecasts, assessment[0], current[0]]
    all_diagnostics = [diagnostics, assessment[1], current[1]]
    all_failures = [failures, assessment[2], current[2]]
    assessment_scores = score_forecasts(assessment[0], expected)
    assessment_scores.to_csv(output/"m5_assessment_scores.csv", index=False)
    improvement_comparison(selected, scores, assessment_scores).to_csv(output/"m5_improvement_comparison.csv", index=False)
    # M7 is evaluated over the existing two-origin sensitivity. The same grid
    # is deliberately not ranked or called a validated tuning outcome.
    exploratory = evaluate(panel7, M7_SPECS, grid, config, "exploratory", list(M7_ORIGINS), ["p", "s"], "M7", floor="2022-01")
    current_origin7 = _latest_complete(panel7, ["p", "s", "m", "debt"])
    current7 = evaluate(panel7, M7_SPECS, grid, config, "current", [current_origin7], ["p", "s"], "M7", floor="2022-01")
    score_forecasts(exploratory[0], expected).to_csv(output/"m7_unranked_sensitivity_scores.csv", index=False)
    all_forecasts = pd.concat(all5+[exploratory[0], current7[0]], ignore_index=True)
    all_diagnostics = pd.concat(all_diagnostics+[exploratory[1], current7[1]], ignore_index=True)
    all_failures = pd.concat(all_failures+[exploratory[2], current7[2]], ignore_index=True)
    all_forecasts.to_csv(output/"forecasts.csv", index=False)
    all_diagnostics.to_csv(output/"fit_diagnostics.csv", index=False)
    all_failures.to_csv(output/"failures.csv", index=False)
    contracts = []
    aliases = {alias: variable for alias, variable in PAYMENT_VARIABLES.items() if alias!="pay10"} | {"s": "homes_sold", "debt": DEBT_VARIABLE}
    for mode in config.get("rate_modes", ["level", "difference"]):
        for alias, variable in aliases.items():
            transform = ("m[t]-m[t-1] percentage points" if mode=="difference" else "percentage-point level") if alias=="m" else "100*diff(log(value))"
            inverse = ("origin_rate+cumulative_prediction" if mode=="difference" else "identity") if alias=="m" else "origin_value*exp(cumulative_prediction/100)"
            contracts.append(dict(alias=alias, variable_id=variable, rate_mode=mode, transformation=transform,
                inverse=inverse, missing_policy="fail; no housing/debt filling", seasonal_terms="optional11calendar-month dummies; deterministic, excluded from dynamic roots"))
    contract = pd.DataFrame(contracts)
    contract.to_csv(output/"variable_contract.csv", index=False)
    contract.assign(executed_at=datetime.now(timezone.utc).isoformat()).to_csv(output/"transformation_log.csv", index=False)
    debt_good = panel7.debt.dropna()
    first_fit = debt_good.index.min()+config.get("common_holdback", 6)+config.get("minimum_response_rows", 36)
    latest12 = min(panel7.p.dropna().index.max(), panel7.s.dropna().index.max())-12
    dump(output/"m7_status.json", dict(status="sensitivity_only_not_validated_tuning", information_status=LABEL,
        debt_first=str(debt_good.index.min()), debt_last=str(debt_good.index.max()), nonmissing=len(debt_good),
        earliest_minimum_sample_origin=str(first_fit), latest_origin_with12month_actual=str(latest12),
        sensitivity_origins=list(M7_ORIGINS), current_origin=current_origin7,
        reason="Too few eligible early origins for the common8validation/4assessment protocol; fixed-cutoff modeled debt is hindsight, not observed historical debt",
        selected_candidate=None))
    after = identity(database)
    if before != after:
        raise ValueError("Live canonical facts changed during financing tuning")
    dump(output/"resolved_config.json", config)
    summary = dict(database=str(database.resolve()), source="Fresh live DuckDB; no saved panels or raw archive observations",
        before=before, after=after, canonical_facts_unchanged=True, m5_candidates=len(grid),
        m5_primary_choices=int(selected.selection_policy.eq("strict_stable_primary").sum()),
        m5_current_origin=current_origin5, m7_current_origin=current_origin7,
        m7_tuned_winner=False, m6=m6status, fitted=len(all_diagnostics), failures=len(all_failures),
        selection="M5 validation only; strict stable primary and finite-only sensitivity shown separately; later errors never rank choices",
        generated_at_utc=datetime.now(timezone.utc).isoformat())
    dump(output/"run_summary.json", summary)
    dump(output/"artifact_manifest.json", {p.name:hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(output.iterdir()) if p.is_file() and p.name!="artifact_manifest.json"})
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", default="database/housing.duckdb")
    parser.add_argument("--config", default="config/forecasting_tuning.json")
    parser.add_argument("--output", default="output/forecasting/bvar_tuning_2026_12_11/finance")
    args = parser.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    print(json.dumps(run(args.database, args.output, cfg), indent=2), flush=True)


if __name__ == "__main__":
    main()
