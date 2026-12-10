"""Focused M5 payment BVAR comparison, with read-only live DuckDB inputs.

Uses the Weeks 5-6 analytic independent-normal Minnesota posterior conditional
on a full, fixed OLS covariance. It does not import ignored research outputs.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import yaml

from src.features.derived import mortgage_payment


VARIABLES = {
    "p": "zhvi", "i": "active_inventory", "m": "mortgage_rate_30y_monthly_average",
    "sale_price": "median_sale_price", "pay20": "mortgage_payment_20pct_down",
    "pay10": "mortgage_payment_10pct_down",
}
PAYMENTS = {"pay20": 0.20, "pay10": 0.10}
FACT_ALIASES = ("p", "i", "m", "sale_price")


def check_variables(variables: list[str]) -> None:
    if len(set(variables)) != len(variables) or not set(variables) <= VARIABLES.keys():
        raise ValueError("Expected distinct documented variable aliases")
    if set(PAYMENTS) <= set(variables):
        raise ValueError("10% and 20% payments are proportional alternatives; never include both")


def load_payment_inputs(database: Path, county_fips: str = "06037"):
    """Return active values and their lineage without opening any raw source file."""
    if county_fips != "06037":
        raise ValueError("This initial payment comparison is explicitly LA County only")
    query = """
        SELECT f.*, m.relative_path AS archive_path, m.download_url,
               m.provider_release_date, m.provider_release_date_status
        FROM analytics.fact_housing_observation f
        LEFT JOIN raw.file_manifest m
        ON (f.source_id, f.source_vintage, f.retrieved_at, f.source_filename, f.checksum_sha256)
         = (m.source_id, m.data_vintage, m.retrieved_at, m.source_filename, m.checksum_sha256)
        WHERE (f.geo_id=? AND f.variable_id IN ('zhvi','active_inventory','median_sale_price'))
           OR (f.geo_id='US' AND f.variable_id='mortgage_rate_30y_monthly_average')
        ORDER BY f.geo_id, f.variable_id, f.observation_date
    """
    with duckdb.connect(str(database), read_only=True) as connection:
        facts = connection.execute(query, [f"COUNTY_{county_fips}"]).fetchdf()
        payments = connection.execute("""
            SELECT date, mortgage_payment_20pct_down AS pay20,
                   mortgage_payment_10pct_down AS pay10
            FROM analytics.county_monthly_panel WHERE county_fips=? ORDER BY date
        """, [county_fips]).fetchdf()
        dictionary = connection.execute("SELECT * FROM metadata.variable_dictionary WHERE variable_id IN (SELECT unnest(?))", [list(VARIABLES.values())]).fetchdf()
    if facts.empty or payments.empty:
        raise ValueError("Required observed inputs or payment panel absent in live DuckDB")
    if facts.duplicated(["geo_id", "variable_id", "observation_date"]).any():
        raise ValueError("Ambiguous observation or manifest join")
    observed = facts[facts.value.notna()]
    if observed.archive_path.isna().any() or not observed.checksum_sha256.str.fullmatch(r"[0-9a-fA-F]{64}", na=False).all():
        raise ValueError("Observed input is not linked to a checksummed source manifest")
    if observed.is_imputed.fillna(True).any() or observed.is_interpolated.fillna(True).any():
        raise ValueError("Filled or unclassified observed inputs are not permitted")
    dates = pd.to_datetime(facts.observation_date)
    if not dates.dt.is_month_end.all() or not dates.eq(dates.dt.normalize()).all():
        raise ValueError("Inputs must have calendar month-end observation dates")
    facts["month"] = dates.dt.to_period("M")
    reverse = {VARIABLES[a]: a for a in FACT_ALIASES}
    facts["alias"] = facts.variable_id.map(reverse)
    panel = facts.pivot(index="month", columns="alias", values="value")
    dates = pd.to_datetime(payments.pop("date"))
    if not dates.dt.is_month_end.all() or dates.duplicated().any():
        raise ValueError("Payment panel must have one row per calendar month end")
    payments.index = dates.dt.to_period("M")
    panel = panel.join(payments, how="outer").sort_index()
    panel = panel.reindex(pd.period_range(panel.index.min(), panel.index.max(), freq="M"))
    if not set(VARIABLES) <= set(panel):
        raise ValueError("A required variable has no live DuckDB history")
    # Verify construction against DB inputs; do not replace or fill stored values.
    for alias, down_share in PAYMENTS.items():
        expected = mortgage_payment(panel.sale_price, panel.m, down_share)
        populated = panel[alias].notna()
        if expected[populated].isna().any() or not np.allclose(panel.loc[populated, alias], expected[populated], rtol=1e-10, atol=1e-7):
            raise ValueError(f"Stored {alias} does not reconcile to its documented DB input construction")
    return panel, facts, dictionary


def prepare_training(panel: pd.DataFrame, variables: list[str], start, origin):
    check_variables(variables)
    start, origin = pd.Period(start, "M"), pd.Period(origin, "M")
    if not isinstance(panel.index, pd.PeriodIndex) or panel.index.freqstr != "M" or panel.index.duplicated().any():
        raise ValueError("Expected unique monthly PeriodIndex")
    if start > origin:
        raise ValueError("Training start is after origin")
    # Reindex before differencing, so absent calendar rows cannot be skipped.
    raw = panel.reindex(pd.period_range(start, origin, freq="M"))[variables]
    if len(raw) < 2 or not np.isfinite(raw.to_numpy(float)).all():
        raise ValueError("Missing or nonfinite training data; no interpolation permitted")
    transformed = raw.copy()
    for variable in variables:
        if variable != "m":
            if not raw[variable].gt(0).all():
                raise ValueError(f"Nonpositive input cannot be log-transformed: {variable}")
            transformed[variable] = 100 * np.log(raw[variable]).diff()
    return transformed.iloc[1:].to_numpy(float), raw.iloc[-1].to_numpy(float), raw


def design(values: np.ndarray, lag: int, holdback: int):
    if lag < 1 or holdback < lag or len(values) <= holdback:
        raise ValueError("Lag/holdback or training length is invalid")
    x = np.column_stack([np.ones(len(values)-holdback)] + [values[holdback-j:len(values)-j] for j in range(1, lag+1)])
    return x, values[holdback:]


def spectral_radius(beta, k, lag):
    companion = np.zeros((k*lag, k*lag))
    companion[:k] = np.concatenate([beta[1+j*k:1+(j+1)*k].T for j in range(lag)], axis=1)
    if lag > 1:
        companion[k:, :-k] = np.eye(k*(lag-1))
    return float(np.max(np.abs(np.linalg.eigvals(companion))))


@dataclass
class PaymentFit:
    beta: np.ndarray
    ols: np.ndarray
    sigma: np.ndarray
    values: np.ndarray
    base: np.ndarray
    variables: list[str]
    lag: int
    n_response: int
    n_regressors: int
    level_start: str
    response_start: str
    origin: str
    level_months: int
    radius: float


def fit_payment_bvar(panel, variables, start, origin, *, lag=3, prior_lambda=0.2, holdback=6, minimum_responses=36):
    if prior_lambda <= 0:
        raise ValueError("Prior lambda must be positive")
    values, base, raw = prepare_training(panel, variables, start, origin)
    x, y = design(values, lag, holdback)
    n, q = x.shape
    k = y.shape[1]
    if n < max(minimum_responses, q+12):
        raise ValueError(f"Insufficient responses n={n}, regressors={q}")
    ols, _, rank, _ = np.linalg.lstsq(x, y, rcond=None)
    if rank < q:
        raise ValueError("Rank-deficient OLS design")
    residual = y-x@ols
    sigma = residual.T@residual/(n-q)
    np.linalg.cholesky(sigma)
    scales = np.sqrt(np.diag(sigma))
    mean = np.zeros((q, k))
    sd = np.zeros((q, k))
    sd[0] = 10*scales
    for j, variable in enumerate(variables):
        if variable == "m":
            mean[1+j, j] = 1
    for ell in range(1, lag+1):
        for j in range(k):
            for i in range(k):
                sd[1+(ell-1)*k+j, i] = prior_lambda/ell if i == j else prior_lambda*0.5*scales[i]/scales[j]/ell
    invsigma = np.linalg.inv(sigma)
    precision_prior = 1/sd.reshape(-1, order="F")**2
    precision = np.kron(invsigma, x.T@x)+np.diag(precision_prior)
    information = precision_prior*mean.reshape(-1, order="F")+(x.T@y@invsigma).reshape(-1, order="F")
    chol = np.linalg.cholesky(precision)
    posterior = np.linalg.solve(chol.T, np.linalg.solve(chol, information))
    beta = posterior.reshape((q, k), order="F")
    if not np.isfinite(beta).all():
        raise ValueError("Nonfinite posterior coefficients")
    return PaymentFit(beta, ols, sigma, values, base, variables, lag, n, q,
                      str(raw.index[0]), str(raw.index[holdback+1]), str(raw.index[-1]),
                      len(raw), spectral_radius(beta, k, lag))


def iterate(beta, values, lag, steps):
    past = list(values[-lag:].copy())
    result = []
    for _ in range(steps):
        x = np.concatenate(([1.], *[past[-j] for j in range(1, lag+1)]))
        prediction = x@beta
        if not np.isfinite(prediction).all():
            raise ValueError("Nonfinite iterated prediction")
        result.append(prediction)
        past.append(prediction)
    return np.asarray(result)


def forecast_paths(fitted: PaymentFit, steps: int, holdback: int = 6):
    paths = {"BVAR": iterate(fitted.beta, fitted.values, fitted.lag, steps),
             "VAR": iterate(fitted.ols, fitted.values, fitted.lag, steps)}
    ar = []
    for j in range(len(fitted.variables)):
        x, y = design(fitted.values[:, j:j+1], 3, holdback)
        beta, _, rank, _ = np.linalg.lstsq(x, y, rcond=None)
        if rank < x.shape[1]:
            raise ValueError("Rank-deficient AR3 benchmark")
        ar.append(iterate(beta, fitted.values[:, j:j+1], 3, steps)[:, 0])
    paths["AR3"] = np.column_stack(ar)
    for name, path in paths.items():
        for j, variable in enumerate(fitted.variables):
            if variable != "m":
                path[:, j] = fitted.base[j]*np.exp(np.cumsum(path[:, j])/100)
        if not np.isfinite(path).all():
            raise ValueError(f"Nonfinite recovered {name} forecast")
    paths["NAIVE"] = np.tile(fitted.base, (steps, 1))
    return paths


def _json(path, value):
    path.write_text(json.dumps(value, indent=2, default=str), encoding="utf-8")


def run_payment_experiment(database: Path, config_path: Path, output: Path):
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    output.mkdir(parents=True, exist_ok=True)
    models = config["models"]
    for variables in models.values():
        check_variables(variables)
    if models[config["primary_model"]] != ["p", "i", "m", "pay20"]:
        raise ValueError("Primary M5 must use the authorized 20%-down payment substitution")
    panel, provenance, dictionary = load_payment_inputs(database, config["county_fips"])
    as_of = pd.Timestamp(config["as_of"])
    as_of_month = as_of.to_period("M")
    if any(s.dropna().index.max() > as_of_month for _, s in panel.items()):
        raise ValueError("A populated input month is later than the report as-of month")
    used_aliases = list(dict.fromkeys(a for variables in models.values() for a in variables))
    complete = panel[used_aliases].notna().all(axis=1)
    if not complete.any():
        raise ValueError("No common nonmissing month across comparison models")
    current_origin = complete[complete].index.max()
    # A common endpoint and fixed starting month isolate the input change.
    _json(output/"resolved_config.json", {**config, "database": str(database.resolve()),
          "data_access": "Read-only DuckDB; no raw/archive observation reads", "current_common_origin": str(current_origin)})
    provenance.to_csv(output/"input_provenance.csv", index=False)
    panel.to_csv(output/"model_panel.csv", index_label="month")
    coverage_rows = []
    for alias in used_aliases:
        good = panel[alias].dropna()
        missing = pd.period_range(good.index.min(), good.index.max(), freq="M").difference(good.index)
        coverage_rows.append(dict(alias=alias, variable_id=VARIABLES[alias], source_table="analytics.county_monthly_panel" if alias in PAYMENTS else "analytics.fact_housing_observation",
                                  source_geo_id="US" if alias == "m" else "COUNTY_06037", first_nonmissing=str(good.index.min()), latest_nonmissing=str(good.index.max()),
                                  nonmissing=len(good), distinct_values=good.nunique(), internal_missing=len(missing), missing_months="|".join(map(str, missing)),
                                  collection_note="Constructed; see median_sale_price and mortgage rate input provenance" if alias in PAYMENTS else "See exact recorded retrieval and source vintage in input_provenance.csv"))
    pd.DataFrame(coverage_rows).to_csv(output/"input_coverage.csv", index=False)
    dictionary["alias"] = dictionary.variable_id.map({v:k for k,v in VARIABLES.items()})
    dictionary["forecast_transformation"] = dictionary.alias.map(lambda a: "percentage-point level" if a == "m" else "100 * monthly natural-log difference")
    dictionary["forecast_role"] = dictionary.alias.map(lambda a: "target and jointly modeled input" if a in config["targets"] else "jointly modeled input")
    dictionary.to_csv(output/"variable_dictionary.csv", index=False)
    timestamp = datetime.now(timezone.utc).isoformat()
    pd.DataFrame([dict(alias=a, variable_id=VARIABLES[a], transformation="identity" if a == "m" else "100*diff(log(value))", training_only=True,
                       missing_policy="stop, never fill", transformed_units="percentage points" if a == "m" else "log percentage change",
                       inverse="identity" if a == "m" else "origin_value*exp(cumulative_predicted_change/100); no Jensen correction",
                       execution_timestamp=timestamp, information_status=config["information_set"]) for a in used_aliases]).to_csv(output/"transformation_log.csv", index=False)
    forecasts, illustrations, diagnostics, failures = [], [], [], []
    illustration_month = (pd.Period(config["illustrative_target_month"], "M")
                          if config.get("illustrative_target_month") else None)
    if illustration_month is not None and illustration_month <= current_origin:
        raise ValueError("Illustrative target month must be after the common current origin")
    phases = {"validation": config["validation_origins"], "previously_examined_retrospective": config["retrospective_origins"], "latest_complete_panel": [str(current_origin)]}
    for phase, origins in phases.items():
        for origin_text in origins:
            origin = pd.Period(origin_text, "M")
            for model_id, variables in models.items():
                try:
                    fit = fit_payment_bvar(panel, variables, config["train_start"], origin, lag=config["lag"], prior_lambda=config["prior_lambda"],
                                           holdback=config["common_holdback"], minimum_responses=config["minimum_responses"])
                    steps = max(config["horizons"])
                    if phase == "latest_complete_panel" and illustration_month is not None:
                        steps = max(steps, illustration_month.ordinal-origin.ordinal)
                    paths = forecast_paths(fit, steps, config["common_holdback"])
                    diag = dict(phase=phase, model_id=model_id, origin=str(origin), level_start=fit.level_start, level_end=fit.origin,
                                level_months=fit.level_months, response_start=fit.response_start, response_end=fit.origin, n_response=fit.n_response,
                                n_regressors=fit.n_regressors, lag=fit.lag, prior_lambda=config["prior_lambda"], radius=fit.radius, bvar_stable=fit.radius < 1,
                                origin_age_calendar_months=as_of_month.ordinal-origin.ordinal, as_of=config["as_of"])
                    diagnostics.append(diag)
                    for target in config["targets"]:
                        j = variables.index(target)
                        for horizon in config["horizons"]:
                            target_month = origin+horizon
                            actual = panel.at[target_month, target] if target_month in panel.index else np.nan
                            for estimator, path in paths.items():
                                predicted = float(path[horizon-1, j])
                                forecasts.append(dict(**diag, estimator=estimator, outcome=target, horizon=horizon, target_month=str(target_month),
                                                      actual=actual, predicted=predicted, error=predicted-actual,
                                                      forecast_label="Latest complete panel, not a forecast starting at report date" if phase == "latest_complete_panel" else config["information_set"]))
                        if phase == "latest_complete_panel" and illustration_month is not None:
                            lead = illustration_month.ordinal-origin.ordinal
                            for estimator, path in paths.items():
                                illustrations.append(dict(**diag, estimator=estimator, outcome=target,
                                    horizon=lead, target_month=str(illustration_month),
                                    origin_value=float(fit.base[j]), predicted=float(path[lead-1, j]),
                                    actual=np.nan, error=np.nan,
                                    forecast_label="Fixed-target-month illustration from the same current fitted specification; no target-specific tuning"))
                except (ValueError, np.linalg.LinAlgError) as exc:
                    failures.append(dict(phase=phase, model_id=model_id, origin=str(origin), reason=str(exc)))
    predictions = pd.DataFrame(forecasts)
    predictions.to_csv(output/"forecasts.csv", index=False)
    if illustration_month is not None:
        pd.DataFrame(illustrations).to_csv(output/"fixed_target_month_forecasts.csv", index=False)
    pd.DataFrame(diagnostics).to_csv(output/"fit_diagnostics.csv", index=False)
    pd.DataFrame(failures, columns=["phase", "model_id", "origin", "reason"]).to_csv(output/"failures.csv", index=False)
    if predictions.empty:
        raise ValueError("No model fit succeeded; inspect failures.csv")
    # Latest-origin forecasts are reported, not reused as a newly chosen test set.
    scored = predictions[predictions.actual.notna() & predictions.phase.ne("latest_complete_panel")]
    metrics = scored.groupby(["phase", "model_id", "estimator", "outcome", "horizon"]).agg(
        n=("error", "size"), origins=("origin", lambda s: "|".join(sorted(s))),
        rmse=("error", lambda s: np.sqrt(np.mean(s*s))), mae=("error", lambda s: np.mean(np.abs(s))),
        bvar_system_stable_all=("bvar_stable", "all")).reset_index()
    for label, base_model, estimator in (("rate_baseline", "rate_baseline", "BVAR"), ("underlying_price_control", "underlying_price_control", "BVAR"),
                                         ("AR3", config["primary_model"], "AR3"), ("NAIVE", config["primary_model"], "NAIVE")):
        baseline = metrics[metrics.model_id.eq(base_model) & metrics.estimator.eq(estimator)][["phase", "outcome", "horizon", "origins", "rmse"]].rename(columns={"rmse": "baseline_rmse"})
        metrics = metrics.merge(baseline, on=["phase", "outcome", "horizon", "origins"], how="left")
        metrics[f"rmse_improvement_vs_{label}_pct"] = 100*(1-metrics.rmse/metrics.baseline_rmse.replace(0, np.nan))
        metrics = metrics.drop(columns="baseline_rmse")
    metrics.to_csv(output/"metrics.csv", index=False)
    both = panel[["pay20", "pay10"]].dropna()
    growth = 100*np.log(panel[["pay20", "pay10"]]).diff()
    growth = growth.dropna()
    a = predictions[predictions.model_id.eq(config["primary_model"]) & predictions.estimator.eq("BVAR")]
    alternative = config.get("payment_alternative")
    if alternative and alternative not in models:
        raise ValueError("Configured payment alternative is absent from the estimated models")
    b = predictions[predictions.model_id.eq(alternative or "") & predictions.estimator.eq("BVAR")]
    joined = a.merge(b, on=["phase", "origin", "outcome", "horizon"], suffixes=("_20", "_10"))
    equivalence = dict(payment_ratio_expected=1.125, months_compared=len(both),
                       alternative_estimated=bool(alternative),
                       max_level_ratio_error=float(np.max(np.abs(both.pay10/both.pay20-1.125))),
                       max_log_growth_difference=float(np.max(np.abs(growth.pay10-growth.pay20))),
                       forecast_pairs=len(joined), max_target_forecast_difference=float(np.max(np.abs(joined.predicted_10-joined.predicted_20))) if len(joined) else None,
                       explanation="Fixed 10%-down payment is 1.125 times 20%-down under the same price, interest rate and term; constant scale cancels in log differences. These are alternatives, not independent predictors.")
    _json(output/"scenario_equivalence.json", equivalence)
    summary = dict(as_of=config["as_of"], primary_model=config["primary_model"], current_origin=str(current_origin),
                   current_target_months=[str(current_origin+h) for h in config["horizons"]], successful_fits=len(diagnostics), failed_fits=len(failures),
                   forecast_rows=len(predictions), models=list(models), inputs="Read-only live DuckDB only", source_refresh=False,
                   illustrative_target_month=str(illustration_month) if illustration_month is not None else None,
                   illustrative_target_lead=illustration_month.ordinal-current_origin.ordinal if illustration_month is not None else None,
                   illustrative_forecast_rows=len(illustrations), payment_alternative_estimated=bool(alternative),
                   current_level_start=config["train_start"], current_level_end=str(current_origin),
                   real_time_validated=False, selection_changed=False, forecast_intervals_computed=False,
                   limitations=[config["information_set"], config["selection_policy"], config["payment_definition"],
                                "Fixed-target illustrations, when requested, use the same current fits and are not a separately validated target-specific choice. Actual origins remain explicit. No new statistical significance or forecast-reliability claim."])
    _json(output/"run_summary.json", summary)
    _json(output/"input_contract.json", dict(source_query=query_description(), config_sha256=hashlib.sha256(config_path.read_bytes()).hexdigest(),
                                             payment_lineage="Both stored panel payments depend on same-month COUNTY_06037 median_sale_price and US mortgage_rate_30y_monthly_average. Use input_provenance.csv for their source vintage, retrieval, checksum and filename; no standalone payment retrieval is invented."))
    return summary


def query_description():
    return {"observed_inputs": "analytics.fact_housing_observation joined to raw.file_manifest on source_id, source_vintage/data_vintage, retrieved_at, source_filename, checksum_sha256",
            "constructed_payments": "analytics.county_monthly_panel, county_fips=06037, existing mortgage_payment_20pct_down and mortgage_payment_10pct_down",
            "geography": "Los Angeles County; national PMMS remains a shared US input"}
