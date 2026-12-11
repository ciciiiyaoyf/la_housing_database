"""Refit the financing families from live DuckDB for the recent-window study.

M5 is a matched LA County research comparison. M7 remains a separate, explicitly
hindsight-only modeled-debt sensitivity. M6 must pass a live coverage audit and
is never assigned a fictional fitted score. No database or raw input is changed.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from .final_core import benchmark, fit
from .final_m7 import CUTOFF, DEBT_VARIABLE, LABEL, load_inputs as load_debt_inputs
from .payment_bvar import VARIABLES as PAYMENT_VARIABLES, iterate, load_payment_inputs
from .recent_windows import training_start


M5_SPECS = {
    "rate_baseline": ("p", "i", "m"),
    "underlying_price_control": ("p", "i", "m", "sale_price"),
    "M5_payment_20pct": ("p", "i", "m", "pay20"),
}
M7_SPECS = {"M7_baseline": ("p", "s", "m"), "M7_raw_debt": ("p", "s", "m", "debt")}
M7_ORIGINS = ("2025-07", "2025-10")
M6_VARIABLE = "hmda_median_downpayment_rate_monthly_rt"
DEFAULT_WINDOWS = (
    {"window_id": "full", "months": None, "floor": "2015-01"},
    {"window_id": "rolling60", "months": 60, "floor": "2015-01"},
    {"window_id": "rolling48", "months": 48, "floor": "2015-01"},
)
DEFAULT_VALIDATION = tuple(f"{year}-{month}" for year in (2022, 2023) for month in ("01", "04", "07", "10"))
DEFAULT_ASSESSMENT = ("2024-12", "2025-03", "2025-06", "2025-09")


def _json(path, value):
    path.write_text(json.dumps(value, indent=2, default=str, allow_nan=False) + "\n", encoding="utf-8")


def _write_panel(panel, path):
    exported = panel.copy()
    exported.insert(0, "month", panel.index.astype(str))
    exported.insert(0, "geo_id", "COUNTY_06037")
    exported.to_csv(path, index=False, float_format="%.17g")


def _bvar_path(fitted, horizon):
    prediction = iterate(fitted.beta, fitted.values, fitted.lag, horizon)
    for j, alias in enumerate(fitted.variables):
        if alias not in fitted.level_vars:
            with np.errstate(over="raise", invalid="raise"):
                prediction[:, j] = fitted.base[j] * np.exp(np.cumsum(prediction[:, j]) / 100)
    if not np.isfinite(prediction).all():
        raise ValueError("nonfinite_recovered_forecast")
    return prediction


def audit_m6(database: Path):
    """Read the actual constructed input, retaining its provider provenance."""
    with duckdb.connect(str(database), read_only=True) as connection:
        observations = connection.execute("""
            SELECT * FROM analytics.housing_finance_monthly_rt
            WHERE county_fips='06037' AND variable_id=?
              AND information_cutoff_date=CAST(? AS DATE) ORDER BY month
        """, [M6_VARIABLE, CUTOFF]).fetchdf()
    if observations.empty:
        raise ValueError("M6 live input table has no rows; audit absence before declaring an exclusion")
    good = observations.loc[observations.value.notna()]
    reasons = []
    if len(good) < 43:
        reasons.append(f"Only {len(good)} nonmissing levels; at least 43 consecutive levels are needed for 36 responses")
    if good.value.nunique() <= 1:
        reasons.append("The monthly entries repeat a constant annual benchmark; no varying endogenous input")
    if not reasons:
        raise ValueError("M6 live coverage has changed and may now be estimable; review its model contract before fitting")
    return observations, dict(
        family="M6", status="not_estimated", stored_rows=len(observations),
        nonmissing_rows=len(good), distinct_values=int(good.value.nunique()),
        first_nonmissing=str(good.month.min()) if len(good) else None,
        last_nonmissing=str(good.month.max()) if len(good) else None,
        value=float(good.value.iloc[0]) if good.value.nunique() == 1 else None,
        rmse=None, mae=None, reasons=reasons, database_read_only=True,
        information_cutoff_date=CUTOFF,
    )


def _coverage(panel, family):
    rows = []
    for alias in panel:
        good = panel[alias].dropna()
        absent = pd.period_range(good.index.min(), good.index.max(), freq="M").difference(good.index)
        rows.append(dict(family=family, alias=alias, first_nonmissing=str(good.index.min()),
                         latest_nonmissing=str(good.index.max()), nonmissing=len(good),
                         distinct_values=int(good.nunique()), internal_missing=len(absent),
                         missing_months="|".join(map(str, absent))))
    return rows


def _fit_system(panel, spec_id, variables, family, window, phase, origin, outcomes,
                horizons, provenance_hash, forecasts, diagnostics, failures, *, exploratory=False):
    """One fit per origin/window; every benchmark uses its own stability test."""
    start = str(training_start(panel, list(variables), origin, window))
    common = dict(geo_level="county", geo_id="COUNTY_06037", cohort="price_sales" if exploratory else "price_only",
                  family=family, spec_id=spec_id, window_id=window["window_id"], window_months=window["months"],
                  train_start=start, train_end=str(origin), origin_month=str(origin), origin=str(origin), phase=phase,
                  level_months=len(pd.period_range(start, origin, freq="M")),
                  variables="|".join(variables), input_provenance_sha256=provenance_hash,
                  information_status=LABEL if exploratory else "Revised live DuckDB history; previously examined retrospective assessment",
                  selection_eligible=False, comparison_scope="separate_M7_hindsight" if exploratory else "separate_M5_matched_research")
    try:
        fitted = fit(panel, list(variables), start, origin, lag=3, prior_lambda=.2, holdback=6, minimum_responses=36)
        prediction = _bvar_path(fitted, max(horizons))
        diagnostics.append(dict(**common, estimator="BVAR",
                                response_rows=fitted.n, regressors=fitted.q, radius=fitted.radius,
                                stable=bool(fitted.radius < 1), min_covariance_eigenvalue=float(np.linalg.eigvalsh(fitted.sigma).min())))
        for outcome in outcomes:
            _append_forecasts(panel, common, outcome, "BVAR", prediction[:, list(variables).index(outcome)],
                              fitted.radius, horizons, forecasts)
    except (ValueError, FloatingPointError, np.linalg.LinAlgError) as error:
        failures.append(dict(**common, estimator="BVAR", outcome="|".join(outcomes), reason=str(error)))
    # Benchmark feasibility and stability never inherit the BVAR system's result.
    for outcome in outcomes:
        for estimator in ("AR3", "NAIVE"):
            try:
                prediction, radius = benchmark(panel, outcome, start, origin, estimator, max(horizons))
                if not np.isfinite(prediction).all():
                    raise ValueError("nonfinite_benchmark_forecast")
                diagnostics.append(dict(**common, estimator=estimator, outcome=outcome,
                                        response_rows=len(pd.period_range(start, origin, freq="M"))-7,
                                        regressors=4 if estimator == "AR3" else 0, radius=radius,
                                        stable=bool(radius < 1), min_covariance_eigenvalue=None))
                _append_forecasts(panel, common, outcome, estimator, prediction, radius, horizons, forecasts)
            except (ValueError, FloatingPointError, np.linalg.LinAlgError) as error:
                failures.append(dict(**common, estimator=estimator, outcome=outcome, reason=str(error)))


def _append_forecasts(panel, common, outcome, estimator, prediction, radius, horizons, rows):
    origin = pd.Period(common["origin_month"], "M")
    base = float(panel.at[origin, outcome])
    for horizon in horizons:
        target = origin + horizon
        actual = panel.at[target, outcome] if target in panel.index else np.nan
        predicted = float(prediction[horizon-1])
        available = bool(pd.notna(actual) and np.isfinite(actual))
        rows.append(dict(**common, estimator=estimator, outcome=outcome, horizon=int(horizon),
                         target_month=str(target), origin_value=base, forecast=predicted, predicted=predicted,
                         actual=float(actual) if available else np.nan,
                         error=predicted-float(actual) if available else np.nan,
                         actual_available=available, stable=bool(radius < 1), radius=radius,
                         missing_reason="" if available else "Target observation not available in current DuckDB"))


def summarize_scores(forecasts, config):
    """Keep each phase separate and require the predeclared origin set."""
    keys = ["geo_level", "geo_id", "cohort", "family", "spec_id", "window_id", "estimator", "outcome", "horizon", "phase"]
    output = []
    expected = {"validation": set(config["validation_origins"]), "assessment": set(config["assessment_origins"]),
                "exploratory": set(M7_ORIGINS)}
    for key, group in forecasts.groupby(keys, dropna=False, sort=True):
        row = dict(zip(keys, key))
        if row["phase"] == "current":
            continue
        good = group.loc[group.actual_available & np.isfinite(group.error)]
        if good.origin_month.duplicated().any():
            raise ValueError("Duplicate forecast origins in a financing score cell")
        error = good.error.to_numpy(float)
        complete = set(good.origin_month) == expected[row["phase"]]
        output.append(dict(**row, n=len(good), expected_origins=len(expected[row["phase"]]),
                           origins="|".join(good.origin_month), complete_origin_cohort=complete,
                           rmse=float(np.sqrt(np.mean(error**2))) if len(error) else np.nan,
                           mae=float(np.mean(np.abs(error))) if len(error) else np.nan,
                           stable_all=bool(len(good) and good.stable.all()), stable_count=int(good.stable.sum()),
                           unstable_count=int((~good.stable).sum()),
                           train_start_min=min(group.train_start), train_start_max=max(group.train_start),
                           train_end_min=min(group.train_end), train_end_max=max(group.train_end),
                           target_start=min(group.target_month), target_end=max(group.target_month),
                           eligible_for_selection=False, information_status=group.information_status.iloc[0]))
    return pd.DataFrame(output)


def run(database: Path, output: Path, config: dict):
    """Write new financing evidence without reading any old score or raw file."""
    database, output = Path(database), Path(output)
    output.mkdir(parents=True, exist_ok=True)
    cfg = dict(config)
    cfg.setdefault("as_of", "2026-12-10")
    cfg.setdefault("windows", list(DEFAULT_WINDOWS))
    cfg.setdefault("horizons", [3, 6, 12])
    cfg.setdefault("validation_origins", list(DEFAULT_VALIDATION))
    cfg.setdefault("assessment_origins", list(DEFAULT_ASSESSMENT))
    for key, required in (("lag", 3), ("prior_lambda", .2), ("common_holdback", 6), ("minimum_response_rows", 36)):
        if key in cfg and cfg[key] != required:
            raise ValueError(f"The predeclared financing model keeps {key}={required}; only training windows vary")
    horizons = list(cfg["horizons"])
    if horizons != [3, 6, 12]:
        raise ValueError("This financing comparison requires the predeclared 3/6/12 month horizons")
    before = database.stat()
    panel5, facts5, dictionary5 = load_payment_inputs(database)
    panel7, facts7, debt7, lineage7, dictionary7 = load_debt_inputs(database)
    m6data, m6 = audit_m6(database)
    input_paths = []
    for name, frame in (("m5_fact_provenance", facts5), ("m5_source_dictionary", dictionary5),
                        ("m7_fact_provenance", facts7), ("m7_debt_provenance", debt7),
                        ("m7_debt_dependency_lineage", lineage7), ("m7_source_dictionary", dictionary7),
                        ("m6_input_provenance", m6data)):
        path = output/(name+".csv")
        frame.to_csv(path, index=False)
        input_paths.append(path)
    _write_panel(panel5, output/"m5_model_panel.csv")
    _write_panel(panel7, output/"m7_model_panel.csv")
    input_paths += [output/"m5_model_panel.csv", output/"m7_model_panel.csv"]
    provenance = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in input_paths}
    provenance_hash = hashlib.sha256(json.dumps(provenance, sort_keys=True).encode()).hexdigest()
    forecasts, diagnostics, failures = [], [], []
    for phase, origins in (("validation", cfg["validation_origins"]), ("assessment", cfg["assessment_origins"]), ("current", ["2026-10"])):
        for origin in origins:
            for window in cfg["windows"]:
                for spec, variables in M5_SPECS.items():
                    family = "M5" if spec == "M5_payment_20pct" else "M5_control"
                    _fit_system(panel5, spec, variables, family, window, phase, origin, ("p", "i"),
                                horizons, provenance_hash, forecasts, diagnostics, failures)
    for phase, origins in (("exploratory", M7_ORIGINS), ("current", ["2026-08"])):
        for origin in origins:
            for original_window in cfg["windows"]:
                window = dict(original_window, floor="2022-01")
                for spec, variables in M7_SPECS.items():
                    _fit_system(panel7, spec, variables, "M7", window, phase, origin, ("p", "s"),
                                horizons, provenance_hash, forecasts, diagnostics, failures, exploratory=True)
    forecasts = pd.DataFrame(forecasts)
    diagnostics = pd.DataFrame(diagnostics)
    scores = summarize_scores(forecasts, cfg)
    forecasts.to_csv(output/"forecasts.csv", index=False, float_format="%.17g")
    diagnostics.to_csv(output/"fit_diagnostics.csv", index=False, float_format="%.17g")
    scores.to_csv(output/"scores.csv", index=False, float_format="%.17g")
    pd.DataFrame(failures, columns=list(failures[0]) if failures else ["family", "spec_id", "window_id", "phase", "origin_month", "estimator", "outcome", "reason"]).to_csv(output/"failures.csv", index=False)
    pd.DataFrame(_coverage(panel5, "M5")+_coverage(panel7, "M7")).to_csv(output/"input_coverage.csv", index=False)
    contract = []
    for family, aliases in (("M5", {a for v in M5_SPECS.values() for a in v}), ("M7", {a for v in M7_SPECS.values() for a in v})):
        for alias in sorted(aliases):
            variable = PAYMENT_VARIABLES.get(alias, {"s": "homes_sold", "debt": DEBT_VARIABLE}.get(alias))
            contract.append(dict(family=family, alias=alias, variable_id=variable,
                                 transformation="identity" if alias == "m" else "100*diff(log(value))",
                                 inverse="identity" if alias == "m" else "origin_value*exp(cumulative_prediction/100); no Jensen correction",
                                 missing_policy="fail; never fill housing or debt cells",
                                 information_status=LABEL if family == "M7" else "Current-vintage retrospective assessment"))
    pd.DataFrame(contract).to_csv(output/"transformation_log.csv", index=False)
    _json(output/"m6_status.json", m6)
    cfg.update(database=str(database.resolve()), database_read_only=True, source_provenance_hash=provenance_hash,
               lag=3, prior_lambda=.2, common_holdback=6, minimum_responses=36,
               m7_origins=list(M7_ORIGINS), m7_floor="2022-01", m7_current_origin="2026-08",
               m5_current_origin="2026-10", database_inputs=provenance,
               family_scope="M5 separate matched research; M7 hindsight sensitivity; M6 not estimated")
    _json(output/"resolved_config.json", cfg)
    after = database.stat()
    unchanged = before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns
    if not unchanged:
        raise ValueError("Live database file changed during financing evaluation; restart against a consistent database")
    summary = dict(as_of=cfg["as_of"], database=str(database.resolve()), database_read_only=True,
                   database_file_unchanged=unchanged, successful_fits=len(diagnostics),
                   successful_bvar_fits=int(diagnostics.estimator.eq("BVAR").sum()),
                   forecast_rows=len(forecasts), scored_forecast_rows=int(forecasts.actual_available.sum()),
                   score_rows=len(scores), failures=len(failures), m6=m6,
                   m7_note="Historical full/60/48-month windows coincide because the modeled-debt history only begins January 2022. The current 48-month fit differs; any available current-origin actual is a single hindsight assessment, not a new historical validation sample.",
                   m7_current_actuals=forecasts.loc[forecasts.family.eq("M7") & forecasts.phase.eq("current"),
                                                   ["outcome", "horizon", "target_month", "actual_available"]].drop_duplicates().to_dict("records"),
                   selection_policy="Exploratory diagnostics only; no change to the prior published winner map",
                   generated_at_utc=datetime.now(timezone.utc).isoformat())
    _json(output/"run_summary.json", summary)
    _json(output/"artifact_manifest.json", {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(output.iterdir()) if p.is_file() and p.name != "artifact_manifest.json"})
    return summary
