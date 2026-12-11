"""Reusable fixed-covariance Minnesota BVAR kernel for tuning experiments.

Inputs are an already provenance-checked monthly panel. This module never loads
or fills observations. A prepared design is tied to one training window, lag,
rate transformation and calendar specification; its likelihood is reused across
prior settings. Frozen historical kernels remain unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .payment_bvar import design, spectral_radius


@dataclass
class PreparedDesign:
    variables: list[str]
    raw: pd.DataFrame
    values: np.ndarray
    x: np.ndarray
    y: np.ndarray
    ols: np.ndarray
    sigma: np.ndarray
    n: int
    q: int
    lag: int
    holdback: int
    rate_mode: str
    seasonal: bool
    level_vars: frozenset[str]
    likelihood_precision: np.ndarray
    likelihood_information: np.ndarray
    prior_sd_unit: np.ndarray


@dataclass
class TunedFit:
    beta: np.ndarray
    ols: np.ndarray
    sigma: np.ndarray
    values: np.ndarray
    base: np.ndarray
    variables: list[str]
    n: int
    q: int
    radius: float
    raw: pd.DataFrame
    lag: int
    holdback: int
    rate_mode: str
    seasonal: bool
    level_vars: frozenset[str]
    prior_lambda: float
    rate_prior_mean: float


def _calendar_dummies(months: pd.PeriodIndex) -> np.ndarray:
    """February–December indicators, with January as the omitted category."""
    return (months.month.to_numpy()[:, None] == np.arange(2, 13)).astype(float)


def prepare_design(
    panel, variables, start, origin, *, lag=3, holdback=6,
    minimum_responses=36, rate_mode="level", seasonal=False,
    level_vars=frozenset({"m", "u", "cu"}),
):
    """Construct one training-only likelihood; reject gaps and unidentified fits.

    ``rate_mode='difference'`` uses observed monthly percentage-point changes
    in ``m``. The first transformed row is discarded for every specification,
    so this mode neither changes the response sample nor needs a pre-window
    rate observation. Other non-level variables use 100*diff(log(value)).
    """
    if not isinstance(panel.index, pd.PeriodIndex) or panel.index.freqstr != "M":
        raise ValueError("model_panel_requires_monthly_PeriodIndex")
    if panel.index.duplicated().any():
        raise ValueError("duplicate_model_panel_month")
    variables = list(variables)
    if not variables or len(set(variables)) != len(variables):
        raise ValueError("variables_must_be_nonempty_and_unique")
    if isinstance(lag, bool) or lag not in (1, 3, 6) or lag > holdback:
        raise ValueError("invalid_lag_or_holdback")
    if rate_mode not in ("level", "difference"):
        raise ValueError("unknown_rate_mode")
    if rate_mode == "difference" and "m" not in variables:
        raise ValueError("rate_difference_requires_m")
    level_vars = frozenset(level_vars)
    if "m" in variables and "m" not in level_vars:
        raise ValueError("mortgage_rate_must_be_a_level_or_percentage_point_difference")
    start, origin = pd.Period(start, "M"), pd.Period(origin, "M")
    if start > origin:
        raise ValueError("forecast_origin_before_training_start")
    absent = [v for v in variables if v not in panel]
    if absent:
        raise ValueError("required_series_absent=" + "|".join(absent))
    raw = panel.reindex(pd.period_range(start, origin, freq="M"))[variables].copy()
    bad = raw.isna() | ~np.isfinite(raw)
    if bad.any().any():
        cells = [str(t) + ":" + v for v in variables for t in raw.index[bad[v]]]
        raise ValueError("missing_monthly_training_cells=" + "|".join(cells[:12]) + f";count={len(cells)}")
    k = len(variables)
    q = 1 + lag * k + (11 if seasonal else 0)
    n = len(raw) - 1 - holdback
    required = max(minimum_responses, q + 12)
    if n < required:
        raise ValueError(f"insufficient_responses={n};required={required}")
    constants = [v for v in variables if raw[v].nunique() <= 1]
    if constants:
        raise ValueError("constant_endogenous_input=" + "|".join(constants))
    transformed = raw.copy()
    for v in variables:
        if v == "m" and rate_mode == "difference":
            transformed[v] = raw[v].diff()
        elif v not in level_vars:
            if not raw[v].gt(0).all():
                raise ValueError("nonpositive_log_input=" + v)
            transformed[v] = 100 * np.log(raw[v]).diff()
    transformed = transformed.iloc[1:]
    values = transformed.to_numpy(float)
    if not np.isfinite(values).all():
        raise ValueError("nonfinite_transformed_training_input")
    x, y = design(values, lag, holdback)
    if seasonal:
        # Each deterministic regressor belongs to its response month, not the
        # month of the last lag. This also fixes the forecast calendar contract.
        x = np.column_stack([x, _calendar_dummies(transformed.index[holdback:])])
    ols, _, rank, _ = np.linalg.lstsq(x, y, rcond=None)
    if rank < q:
        raise ValueError("rank_deficient_OLS_design")
    residual = y - x @ ols
    sigma = residual.T @ residual / (n - q)
    np.linalg.cholesky(sigma)
    scales = np.sqrt(np.diag(sigma))
    sd = np.zeros((q, k))
    sd[0] = 10 * scales
    if seasonal:
        sd[1 + lag * k:] = 10 * scales
    for ell in range(1, lag + 1):
        for j in range(k):
            for i in range(k):
                sd[1 + (ell - 1) * k + j, i] = (
                    1 / ell if i == j else .5 * scales[i] / scales[j] / ell
                )
    invsigma = np.linalg.inv(sigma)
    return PreparedDesign(
        variables, raw, values, x, y, ols, sigma, n, q, lag, holdback,
        rate_mode, bool(seasonal), level_vars,
        np.kron(invsigma, x.T @ x),
        (x.T @ y @ invsigma).reshape(-1, order="F"), sd,
    )


def fit_prepared(prepared: PreparedDesign, *, prior_lambda=.2, rate_prior_mean=1.0):
    """Fit the posterior mean conditional on the prepared full OLS covariance.

    Lambda scales dynamic coefficients only. Intercept and monthly dummy prior
    standard deviations are always 10 times the outcome residual SD. Mortgage
    differences have own-first-lag prior mean zero; mortgage levels use the
    supplied rate mean, and other level variables retain a unit-root mean.
    """
    if not np.isfinite(prior_lambda) or prior_lambda <= 0:
        raise ValueError("prior_lambda_must_be_finite_and_positive")
    if not np.isfinite(rate_prior_mean) or not 0 <= rate_prior_mean <= 1:
        raise ValueError("rate_prior_mean_must_be_between_zero_and_one")
    k, q = len(prepared.variables), prepared.q
    dynamic_end = 1 + prepared.lag * k
    sd = prepared.prior_sd_unit.copy()
    scales = np.sqrt(np.diag(prepared.sigma))
    for ell in range(1, prepared.lag + 1):
        # Keep the frozen kernel's multiplication order: an algebraically
        # equivalent cached ratio changes rounding in poorly scaled systems.
        block = prior_lambda * .5 * scales[None, :] / scales[:, None] / ell
        np.fill_diagonal(block, prior_lambda / ell)
        sd[1 + (ell - 1) * k:1 + ell * k] = block
    mean = np.zeros((q, k))
    for j, variable in enumerate(prepared.variables):
        if variable in prepared.level_vars:
            mean[1 + j, j] = (
                (0. if prepared.rate_mode == "difference" else rate_prior_mean)
                if variable == "m" else 1.
            )
    prior_precision = 1 / sd.reshape(-1, order="F") ** 2
    precision = prepared.likelihood_precision.copy()
    precision.flat[::len(precision) + 1] += prior_precision
    information = prepared.likelihood_information + prior_precision * mean.reshape(-1, order="F")
    chol = np.linalg.cholesky(precision)
    beta = np.linalg.solve(chol.T, np.linalg.solve(chol, information)).reshape((q, k), order="F")
    if not np.isfinite(beta).all():
        raise ValueError("nonfinite_coefficients")
    radius = spectral_radius(beta[:dynamic_end], k, prepared.lag)
    return TunedFit(
        beta, prepared.ols, prepared.sigma, prepared.values,
        prepared.raw.iloc[-1].to_numpy(float), list(prepared.variables),
        prepared.n, q, radius, prepared.raw, prepared.lag, prepared.holdback,
        prepared.rate_mode, prepared.seasonal, prepared.level_vars,
        float(prior_lambda), 0. if prepared.rate_mode == "difference" else float(rate_prior_mean),
    )


def predict(fitted: TunedFit, horizon):
    """Recursively forecast and return all variables in their original units."""
    if isinstance(horizon, bool) or not isinstance(horizon, (int, np.integer)) or horizon < 1:
        raise ValueError("horizon_must_be_a_positive_integer")
    history = [row.copy() for row in fitted.values[-fitted.lag:]]
    future_dummies = (
        _calendar_dummies(pd.period_range(fitted.raw.index[-1] + 1, periods=horizon, freq="M"))
        if fitted.seasonal else None
    )
    result = []
    for step in range(1, horizon + 1):
        row = np.concatenate([np.ones(1)] + [history[-ell] for ell in range(1, fitted.lag + 1)])
        if fitted.seasonal:
            row = np.r_[row, future_dummies[step - 1]]
        with np.errstate(over="raise", invalid="raise"):
            value = row @ fitted.beta
        if not np.isfinite(value).all():
            raise ValueError("nonfinite_transformed_forecast")
        history.append(value)
        result.append(value)
    predicted = np.asarray(result)
    for j, variable in enumerate(fitted.variables):
        with np.errstate(over="raise", invalid="raise"):
            if variable == "m" and fitted.rate_mode == "difference":
                predicted[:, j] = fitted.base[j] + np.cumsum(predicted[:, j])
            elif variable not in fitted.level_vars:
                predicted[:, j] = fitted.base[j] * np.exp(np.cumsum(predicted[:, j]) / 100)
    if not np.isfinite(predicted).all():
        raise ValueError("nonfinite_level_forecast")
    return predicted
