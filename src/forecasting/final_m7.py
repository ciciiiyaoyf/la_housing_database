"""One fixed, hindsight-only LA County M7 raw-mortgage-debt sensitivity.

Read live DuckDB only. This module neither refreshes inputs nor selects models.
The sole pair and the two origins are fixed before estimating any coefficients.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from src.forecasting.final_core import fit
from src.forecasting.payment_bvar import iterate


DEBT_VARIABLE = "acs_implied_first_mortgage_balance_raw_monthly_rt"
CUTOFF = "2026-08-17"
START = "2022-01"
ORIGINS = ("2025-07", "2025-10")
HORIZONS = (3, 6, 12)
SPECS = {"M7_baseline": ("p", "s", "m"), "M7_raw_debt": ("p", "s", "m", "debt")}
VARIABLES = {"p": "zhvi", "s": "homes_sold", "m": "mortgage_rate_30y_monthly_average", "debt": DEBT_VARIABLE}
LABEL = "Hindsight-only exploratory sensitivity; not a historical real-time backtest; excluded from final model selection"


def _month_index(frame: pd.DataFrame, column: str) -> pd.PeriodIndex:
    dates = pd.to_datetime(frame[column])
    if not dates.dt.is_month_end.all() or not dates.eq(dates.dt.normalize()).all():
        raise ValueError(f"Expected calendar month-end dates: {column}")
    return pd.PeriodIndex(dates, freq="M")


def load_inputs(database: Path):
    """Read and reconcile actual panel cells with canonical facts and lineage."""
    with duckdb.connect(str(database), read_only=True) as connection:
        panel = connection.execute("""
            SELECT date, zhvi AS p, homes_sold AS s,
                   mortgage_rate_30y_monthly_average AS m
            FROM analytics.county_monthly_panel WHERE county_fips='06037'
            ORDER BY date
        """).fetchdf()
        debt = connection.execute("""
            SELECT * FROM analytics.housing_finance_monthly_rt
            WHERE county_fips='06037' AND variable_id=?
              AND information_cutoff_date=CAST(? AS DATE) ORDER BY month
        """, [DEBT_VARIABLE, CUTOFF]).fetchdf()
        lineage = connection.execute("""
            SELECT * FROM metadata.housing_finance_monthly_rt_lineage
            WHERE county_fips='06037' AND variable_id=?
              AND information_cutoff_date=CAST(? AS DATE)
            ORDER BY month,input_role,source_id,source_filename
        """, [DEBT_VARIABLE, CUTOFF]).fetchdf()
        facts = connection.execute("""
            SELECT f.*, r.relative_path AS archive_path, r.download_url,
                   r.provider_release_date, r.provider_release_date_status
            FROM analytics.fact_housing_observation f
            LEFT JOIN raw.file_manifest r
            ON (f.source_id,f.source_vintage,f.retrieved_at,f.source_filename,f.checksum_sha256)
             = (r.source_id,r.data_vintage,r.retrieved_at,r.source_filename,r.checksum_sha256)
            WHERE (f.geo_id='COUNTY_06037' AND f.variable_id IN ('zhvi','homes_sold'))
               OR (f.geo_id='US' AND f.variable_id='mortgage_rate_30y_monthly_average')
            ORDER BY f.geo_id,f.variable_id,f.observation_date
        """).fetchdf()
        dictionary = connection.execute("""
            SELECT * FROM metadata.variable_dictionary
            WHERE variable_id IN (SELECT unnest(?)) ORDER BY variable_id
        """, [list(VARIABLES.values())]).fetchdf()
    if any(frame.empty for frame in (panel, debt, lineage, facts)):
        raise ValueError("Required live input or provenance is absent")
    panel.index = _month_index(panel, "date")
    panel = panel.drop(columns="date")
    debt.index = _month_index(debt, "month")
    if panel.index.duplicated().any() or debt.index.duplicated().any():
        raise ValueError("Duplicate county/month cells in model input")
    if facts.duplicated(["geo_id", "variable_id", "observation_date"]).any():
        raise ValueError("Ambiguous canonical fact or source manifest join")
    observed = facts[facts.value.notna()]
    if observed.archive_path.isna().any() or not observed.checksum_sha256.str.fullmatch(r"[0-9a-fA-F]{64}", na=False).all():
        raise ValueError("Observed core inputs lack a checksummed source manifest")
    for frame in (observed, debt):
        if frame.is_imputed.fillna(True).any() or frame.is_interpolated.fillna(True).any():
            raise ValueError("Imputed, interpolated or unclassified input is prohibited")
        for column in ("source_vintage", "retrieved_at", "source_filename", "checksum_sha256"):
            if frame[column].isna().any() or frame[column].astype(str).eq("").any():
                raise ValueError(f"Input provenance absent: {column}")
    # The RT construction is a scenario, not independently observed debt.
    if not debt.is_scenario.fillna(False).all() or not debt.is_modeled.fillna(False).all():
        raise ValueError("Debt construction classification changed; audit before rerunning")
    expected_roles = {"aggregate_payment_anchor", "raw_debt_level_anchor", "pmms_latest_eligible_rate_point", "pmms_reference_envelope_rate_point"}
    for month in debt.month:
        if set(lineage.loc[lineage.month.eq(month), "input_role"]) != expected_roles:
            raise ValueError(f"Missing or changed debt dependency lineage at {month}")
    if lineage[["source_vintage", "retrieved_at", "source_filename", "checksum_sha256"]].isna().any().any():
        raise ValueError("Debt dependency lineage metadata absent")
    facts["month"] = _month_index(facts, "observation_date")
    facts["alias"] = facts.variable_id.map({v: k for k, v in VARIABLES.items()})
    canonical = facts.pivot(index="month", columns="alias", values="value")
    for alias in ("p", "s", "m"):
        populated = panel[alias].dropna()
        reference = canonical[alias].reindex(populated.index)
        if reference.isna().any() or not np.allclose(populated, reference, rtol=1e-12, atol=1e-10):
            raise ValueError(f"County panel {alias} does not reconcile to canonical facts")
    panel = panel.join(debt.value.rename("debt"), how="outer").sort_index()
    panel = panel.reindex(pd.period_range(panel.index.min(), panel.index.max(), freq="M"))
    return panel, facts, debt.reset_index(drop=True), lineage, dictionary


def fixed_contract():
    specs = pd.DataFrame([dict(spec_id=spec, family="M7", variables="|".join(variables),
                              lags=3, **{"lambda": .2}, window_months=0, model_type="BVAR")
                          for spec, variables in SPECS.items()])
    jobs = []
    for origin in ORIGINS:
        for spec in SPECS:
            for horizon in HORIZONS:
                jobs.append(dict(job_id=900000+len(jobs), spec_id=spec, geo_level="county", geo_id="COUNTY_06037",
                                 train_start=START, origin_month=origin, phase="exploratory", horizon=horizon,
                                 outcomes="p|s"))
    variables = pd.DataFrame([dict(alias=alias, variable_id=variable, transformation="identity" if alias == "m" else "100*diff(log(value))",
                                  transformed_units="percentage points" if alias == "m" else "log percentage change",
                                  inverse="identity" if alias == "m" else "origin_value*exp(cumulative_predicted_change/100); no Jensen correction",
                                  source_table="analytics.housing_finance_monthly_rt" if alias == "debt" else "analytics.county_monthly_panel",
                                  source_geo_id="US" if alias == "m" else "COUNTY_06037",
                                  missing_policy="stop; no filling or interpolation", target=alias in ("p", "s"))
                              for alias, variable in VARIABLES.items()])
    return specs, pd.DataFrame(jobs), variables


def bvar_path(fitted, horizon=12):
    """Only the authorized BVAR is forecast; no additional estimators are fit."""
    prediction = iterate(fitted.beta, fitted.values, fitted.lag, horizon)
    for column, alias in enumerate(fitted.variables):
        if alias != "m":
            with np.errstate(over="raise", invalid="raise"):
                prediction[:, column] = fitted.base[column]*np.exp(np.cumsum(prediction[:, column])/100)
    if not np.isfinite(prediction).all():
        raise ValueError("Nonfinite recovered BVAR forecast")
    return prediction


def matched_metrics(forecasts: pd.DataFrame):
    """Score only origins where BOTH members of the fixed pair have actuals."""
    output = []
    comparison = []
    for outcome in ("p", "s"):
        for horizon in HORIZONS:
            selected = forecasts[forecasts.outcome.eq(outcome) & forecasts.horizon.eq(horizon)]
            matched = selected.groupby("origin_month").filter(
                lambda group: set(group.spec_id) == set(SPECS) and len(group) == 2 and group.actual.notna().all())
            statistics = {}
            for spec in SPECS:
                group = matched[matched.spec_id.eq(spec)]
                error = group.forecast-group.actual
                statistics[spec] = dict(spec_id=spec, outcome=outcome, horizon=horizon, n=len(group),
                                       origins="|".join(group.origin_month),
                                       rmse=float(np.sqrt(np.mean(error**2))) if len(group) else None,
                                       mae=float(np.mean(np.abs(error))) if len(group) else None,
                                       direction_accuracy=float(np.mean(np.sign(group.forecast-group.origin_value) == np.sign(group.actual-group.origin_value))) if len(group) else None,
                                       missing_reason=f"No {horizon}-month matched {outcome} actuals at either fixed origin" if not len(group) else "",
                                       information_status=LABEL)
                output.append(statistics[spec])
            base, added = statistics["M7_baseline"], statistics["M7_raw_debt"]
            comparison.append(dict(outcome=outcome, horizon=horizon, n=base["n"], origins=base["origins"],
                                   baseline_rmse=base["rmse"], debt_rmse=added["rmse"],
                                   rmse_improvement_pct=100*(1-added["rmse"]/base["rmse"]) if base["n"] and base["rmse"] else None,
                                   baseline_mae=base["mae"], debt_mae=added["mae"],
                                   baseline_direction_accuracy=base["direction_accuracy"], debt_direction_accuracy=added["direction_accuracy"],
                                   missing_reason=base["missing_reason"], information_status=LABEL))
    return pd.DataFrame(output), pd.DataFrame(comparison)


def _json(path: Path, value):
    path.write_text(json.dumps(value, indent=2, default=str, allow_nan=False)+"\n", encoding="utf-8")


def run(database: Path, output: Path, *, as_of: str = "2026-12-10"):
    panel, facts, debt, lineage, dictionary = load_inputs(database)
    output.mkdir(parents=True, exist_ok=True)
    specs, jobs, contract = fixed_contract()
    specs.to_csv(output/"specs.csv", index=False)
    jobs.to_csv(output/"jobs.csv", index=False)
    contract.to_csv(output/"variable_contract.csv", index=False)
    contract.assign(information_status=LABEL).to_csv(output/"transformation_log.csv", index=False)
    exported = panel.loc[START:].copy()
    exported.insert(0, "month", exported.index.astype(str))
    exported.insert(0, "geo_id", "COUNTY_06037")
    exported.insert(0, "geo_level", "county")
    exported.to_csv(output/"model_panel.csv", index=False)
    facts.to_csv(output/"core_input_provenance.csv", index=False)
    debt.to_csv(output/"debt_input_provenance.csv", index=False)
    lineage.to_csv(output/"debt_dependency_lineage.csv", index=False)
    dictionary.to_csv(output/"source_variable_dictionary.csv", index=False)
    coverage = []
    for alias in VARIABLES:
        good = panel[alias].dropna()
        missing = pd.period_range(good.index.min(), good.index.max(), freq="M").difference(good.index)
        coverage.append(dict(alias=alias, variable_id=VARIABLES[alias], first_nonmissing=str(good.index.min()),
                             latest_nonmissing=str(good.index.max()), nonmissing=len(good), distinct_values=good.nunique(),
                             internal_missing=len(missing), missing_months="|".join(map(str, missing))))
    pd.DataFrame(coverage).to_csv(output/"input_coverage.csv", index=False)
    as_of = pd.Timestamp(as_of).date().isoformat()
    config = dict(as_of=as_of, database=str(database.resolve()), data_access="Read-only live DuckDB; no archive/file observations read",
                  county_fips="06037", train_start=START, origins=ORIGINS, horizons=HORIZONS, models=SPECS,
                  lag=3, prior_lambda=.2, common_holdback=6, minimum_responses=36, extra_responses_over_regressors=12,
                  window="expanding", information_cutoff_date=CUTOFF, raw_debt_variable=DEBT_VARIABLE,
                  posterior="Independent-normal Minnesota posterior conditional on full OLS residual covariance",
                  selection_policy="Fixed single pair; no tuning; excluded from final model selection", information_status=LABEL)
    _json(output/"resolved_config.json", config)
    forecasts, diagnostics, coefficients, covariances = [], [], [], []
    for origin in ORIGINS:
        for spec, aliases in SPECS.items():
            variables = list(aliases)
            fitted = fit(panel, variables, START, origin, lag=3, prior_lambda=.2, holdback=6, minimum_responses=36)
            prediction = bvar_path(fitted, horizon=12)
            raw = fitted.raw
            diagnostic = dict(spec_id=spec, origin_month=origin, train_start=START, level_months=len(raw),
                              response_start=str(raw.index[7]), n_response=fitted.n, n_regressors=fitted.q,
                              lag=3, prior_lambda=.2, spectral_radius=fitted.radius, stable=fitted.radius < 1,
                              min_covariance_eigenvalue=float(np.linalg.eigvalsh(fitted.sigma).min()),
                              information_status=LABEL)
            diagnostics.append(diagnostic)
            regressors = ["constant"]+[f"L{lag}.{alias}" for lag in (1, 2, 3) for alias in aliases]
            current_jobs = jobs[jobs.spec_id.eq(spec) & jobs.origin_month.eq(origin)]
            for job in current_jobs.itertuples():
                for row in range(fitted.q):
                    for column, alias in enumerate(aliases):
                        coefficients.append(dict(job_id=job.job_id, spec_id=spec, origin_month=origin,
                                                 row=row+1, column=column+1, regressor=regressors[row], equation=alias,
                                                 coefficient=float(fitted.beta[row, column]), ols_coefficient=float(fitted.ols[row, column])))
                for row, row_alias in enumerate(aliases):
                    for column, alias in enumerate(aliases):
                        covariances.append(dict(job_id=job.job_id, spec_id=spec, origin_month=origin,
                                                row=row+1, column=column+1, row_equation=row_alias, column_equation=alias,
                                                covariance=float(fitted.sigma[row, column])))
                for outcome in ("p", "s"):
                    target = pd.Period(origin, "M")+job.horizon
                    actual = panel.at[target, outcome] if target in panel.index else np.nan
                    forecast = float(prediction[job.horizon-1, variables.index(outcome)])
                    origin_value = float(raw.iloc[-1][outcome])
                    forecasts.append(dict(job_id=job.job_id, spec_id=spec, geo_level="county", geo_id="COUNTY_06037",
                                          origin_month=origin, train_start=START, phase="exploratory", outcome=outcome,
                                          horizon=job.horizon, target_month=str(target), origin_value=origin_value,
                                          forecast=forecast, actual=actual, error=forecast-actual,
                                          direction_correct=bool(np.sign(forecast-origin_value) == np.sign(actual-origin_value)) if pd.notna(actual) else None,
                                          actual_available=bool(pd.notna(actual)),
                                          missing_reason="12-month sales target is beyond latest observed sales month" if pd.isna(actual) else "",
                                          information_status=LABEL))
    forecasts = pd.DataFrame(forecasts)
    diagnostics = pd.DataFrame(diagnostics)
    metrics, comparison = matched_metrics(forecasts)
    forecasts.to_csv(output/"forecasts.csv", index=False, float_format="%.17g")
    forecasts[["job_id", "outcome", "forecast"]].to_csv(output/"point_reference.csv", index=False, float_format="%.17g")
    pd.DataFrame(coefficients).to_csv(output/"coefficient_reference.csv", index=False, float_format="%.17g")
    pd.DataFrame(covariances).to_csv(output/"covariance_reference.csv", index=False, float_format="%.17g")
    diagnostics.to_csv(output/"fit_diagnostics.csv", index=False, float_format="%.17g")
    metrics.to_csv(output/"metrics.csv", index=False, float_format="%.17g")
    comparison.to_csv(output/"matched_comparison.csv", index=False, float_format="%.17g")
    complete = panel.loc[START:, list(VARIABLES)].dropna()
    common = panel.loc[START:str(complete.index.max()), list(VARIABLES)]
    if common.isna().any().any():
        raise ValueError("Common sample has an internal missing month")
    correlation = (100*np.log(common.debt).diff()).corr(common.m.diff())
    latest_actuals = {outcome: str(panel[outcome].dropna().index.max()) for outcome in ("p", "s")}
    missing_targets = {outcome: sorted(forecasts.loc[forecasts.outcome.eq(outcome) & ~forecasts.actual_available, "target_month"].unique())
                       for outcome in ("p", "s")}
    missing_notes = [f"{outcome} actuals unavailable for {', '.join(targets)}; latest observed month is {latest_actuals[outcome]}."
                     for outcome, targets in missing_targets.items() if targets]
    summary = dict(status="completed_single_exploratory_pair", as_of=as_of, successful_fits=len(diagnostics),
                   spec_count=2, forecast_rows=len(forecasts), scored_forecast_rows=int(forecasts.actual_available.sum()),
                   missing_actual_rows=int((~forecasts.actual_available).sum()), all_posteriors_stable=bool(diagnostics.stable.all()),
                   common_level_start=str(common.index.min()), common_level_end=str(common.index.max()),
                   common_level_months=len(common), common_debt_growth_rate_change_correlation=float(correlation),
                   final_selection_eligible=False, true_historical_realtime_backtest=False, new_financing_search=False,
                   latest_actual_months=latest_actuals, missing_actual_target_months=missing_targets,
                   data_refresh=False, database_mutated=False, information_status=LABEL,
                   limitations=[
                       "Only July and October 2025 origins; two errors per scored cell are too few to establish forecasting superiority.",
                       *missing_notes,
                       "Debt is a modeled benchmark-anchored PMMS scenario, not independently observed monthly mortgage debt.",
                       "The 2024 ACS5 anchor covers 2020-2024 and is reconstructed backward from a 2026 construction cutoff.",
                       "lookahead_safe refers to the stored August 17, 2026 construction cutoff, not to the 2025 forecast origins.",
                       "Core series also use current-vintage observations; there is no origin-specific vintage reconstruction.",
                       "Strong debt-growth/rate-change dependence limits interpretation as independent debt information.",
                       "No intervals, significance tests, M6, equity comparison, latest-origin M7 production forecast, or tuning performed."])
    _json(output/"run_summary.json", summary)
    _json(output/"artifact_manifest.json", dict(generated_at_utc=datetime.now(timezone.utc).isoformat(),
          files={path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(output.iterdir())
                 if path.is_file() and path.name != "artifact_manifest.json"}))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("database/housing.duckdb"))
    parser.add_argument("--output", type=Path, default=Path("output/forecasting/finalization_2026_12_10/m7"))
    parser.add_argument("--as-of", default="2026-12-10")
    args = parser.parse_args()
    print(json.dumps(run(args.database, args.output, as_of=args.as_of), indent=2))


if __name__ == "__main__":
    main()
