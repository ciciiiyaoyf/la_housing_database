"""Check tuning transformations, posterior algebra, and forecast calendars."""
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from src.forecasting.final_core import fit as frozen_fit
from src.forecasting.recent_run import bvar_predictions
from src.forecasting.tuning_core import fit_prepared, predict, prepare_design


def panel(seed=431, months=150):
    rng = np.random.default_rng(seed)
    e = rng.normal(size=(months, 4))
    return pd.DataFrame({
        "p": 300000 * np.exp(np.cumsum(.002 + .008 * e[:, 0])),
        "i": 9000 * np.exp(np.cumsum(.001 + .03 * e[:, 1])),
        "m": 5 + .5 * np.sin(np.arange(months) / 10) + .09 * e[:, 2],
        "u": 5.5 + .4 * np.cos(np.arange(months) / 12) + .15 * e[:, 3],
    }, index=pd.period_range("2010-01", periods=months, freq="M"))


@pytest.mark.parametrize("lag", [1, 3, 6])
@pytest.mark.parametrize("lam", [.05, .2, .5])
def test_unseasonal_level_fit_reproduces_frozen_kernel(lag, lam):
    data = panel()
    variables = ["p", "i", "m", "u"]
    old = frozen_fit(data, variables, "2011-01", "2021-06", lag=lag, prior_lambda=lam)
    prepared = prepare_design(data, variables, "2011-01", "2021-06", lag=lag)
    new = fit_prepared(prepared, prior_lambda=lam)
    np.testing.assert_allclose(new.beta, old.beta, rtol=2e-11, atol=2e-11)
    np.testing.assert_allclose(new.sigma, old.sigma, rtol=1e-13, atol=1e-13)
    assert new.radius == pytest.approx(old.radius, rel=2e-11, abs=2e-11)
    np.testing.assert_allclose(predict(new, 12), bvar_predictions(old, 12), rtol=2e-11)


def test_rate_difference_preserves_response_months_and_uses_no_outside_anchor():
    data = panel()
    start, origin = pd.Period("2011-01", "M"), pd.Period("2020-12", "M")
    level = prepare_design(data, ["p", "i", "m"], start, origin)
    changed = prepare_design(data, ["p", "i", "m"], start, origin, rate_mode="difference")
    assert changed.n == level.n
    np.testing.assert_allclose(changed.values[:, 2], data.loc[start:origin, "m"].diff().iloc[1:])
    assert changed.raw.index.equals(level.raw.index)
    corrupted = data.copy()
    corrupted.loc[corrupted.index < start, :] = np.nan
    corrupted.loc[corrupted.index > origin, :] = 9e9
    repeat = prepare_design(corrupted, ["p", "i", "m"], start, origin, rate_mode="difference")
    np.testing.assert_array_equal(repeat.x, changed.x)
    np.testing.assert_array_equal(repeat.y, changed.y)
    np.testing.assert_array_equal(fit_prepared(repeat).beta, fit_prepared(changed).beta)


def test_rate_difference_forecast_is_reintegrated_in_percentage_points():
    data = panel()
    fitted = fit_prepared(prepare_design(data, ["p", "m"], "2011-01", "2020-12", rate_mode="difference"))
    beta = np.zeros_like(fitted.beta)
    beta[0] = [1., .25]
    controlled = replace(fitted, beta=beta)
    forecast = predict(controlled, 3)
    np.testing.assert_allclose(forecast[:, 0], fitted.base[0] * np.exp(np.arange(1, 4) / 100))
    np.testing.assert_allclose(forecast[:, 1], fitted.base[1] + .25 * np.arange(1, 4))
    assert fitted.rate_prior_mean == 0


def test_seasonal_dummies_follow_response_and_forecast_calendar():
    data = panel()
    prepared = prepare_design(data, ["p", "m"], "2011-01", "2020-12", seasonal=True)
    response_months = prepared.raw.index[1 + prepared.holdback:]
    expected = (response_months.month.to_numpy()[:, None] == np.arange(2, 13)).astype(float)
    np.testing.assert_array_equal(prepared.x[:, -11:], expected)
    fitted = fit_prepared(prepared)
    beta = np.zeros_like(fitted.beta)
    # February adds 2%, December adds 12%, while January is the reference.
    beta[-11:, 0] = np.arange(2, 13)
    controlled = replace(fitted, beta=beta)
    forecast = predict(controlled, 14)
    expected_growth = np.array([0., *np.arange(2, 13), 0., 2.])
    np.testing.assert_allclose(forecast[:, 0], fitted.base[0] * np.exp(np.cumsum(expected_growth) / 100))
    np.testing.assert_array_equal(forecast[:, 1], np.zeros(14))


def test_dynamic_radius_excludes_seasonal_coefficients():
    data = panel()
    prepared = prepare_design(data, ["p", "m"], "2011-01", "2020-12", seasonal=True)
    fitted = fit_prepared(prepared)
    k = len(fitted.variables)
    companion = np.zeros((k * fitted.lag, k * fitted.lag))
    companion[:k] = fitted.beta[1:1 + k * fitted.lag].T
    companion[k:, :-k] = np.eye(k * (fitted.lag - 1))
    assert fitted.radius == pytest.approx(max(abs(np.linalg.eigvals(companion))))


def test_conditional_posterior_satisfies_normal_equations():
    prepared = prepare_design(panel(), ["p", "m"], "2011-01", "2020-12", seasonal=True)
    fitted = fit_prepared(prepared, prior_lambda=.1, rate_prior_mean=.95)
    sd = prepared.prior_sd_unit.copy()
    sd[1:1 + 2 * prepared.lag] *= .1
    precision = 1 / sd.reshape(-1, order="F") ** 2
    mean = np.zeros_like(fitted.beta)
    mean[2, 1] = .95
    b = fitted.beta.reshape(-1, order="F")
    left = prepared.likelihood_precision @ b + precision * b
    right = prepared.likelihood_information + precision * mean.reshape(-1, order="F")
    np.testing.assert_allclose(left, right, rtol=1e-11, atol=1e-8)


@pytest.mark.parametrize("position", [0, 14, 119])
def test_rate_differencing_does_not_hide_missing_observations(position):
    data = panel().loc["2011-01":"2020-12"].copy()
    data.iloc[position, data.columns.get_loc("m")] = np.nan
    with pytest.raises(ValueError, match="missing_monthly_training_cells"):
        prepare_design(data, ["p", "m"], "2011-01", "2020-12", rate_mode="difference")


def test_seasonal_regressors_count_toward_minimum_sample():
    data = panel()
    # 48 monthly levels produce 41 responses; q=30 requires at least42.
    with pytest.raises(ValueError, match="insufficient_responses=41;required=42"):
        prepare_design(data, ["p", "i", "m"], "2017-01", "2020-12", lag=6, seasonal=True)


@pytest.mark.parametrize("setting", [dict(prior_lambda=0), dict(prior_lambda=np.nan), dict(rate_prior_mean=1.1)])
def test_invalid_prior_parameters_are_rejected(setting):
    prepared = prepare_design(panel(), ["p", "m"], "2011-01", "2020-12")
    with pytest.raises(ValueError):
        fit_prepared(prepared, **setting)


def test_prepared_design_is_unchanged_by_prior_grid():
    prepared = prepare_design(panel(), ["p", "m"], "2011-01", "2020-12")
    before_precision = prepared.likelihood_precision.copy()
    before_sd = prepared.prior_sd_unit.copy()
    first = fit_prepared(prepared, prior_lambda=.2)
    fit_prepared(prepared, prior_lambda=.05, rate_prior_mean=.95)
    again = fit_prepared(prepared, prior_lambda=.2)
    np.testing.assert_array_equal(first.beta, again.beta)
    np.testing.assert_array_equal(prepared.likelihood_precision, before_precision)
    np.testing.assert_array_equal(prepared.prior_sd_unit, before_sd)


def test_unidentified_endogenous_system_is_rejected():
    data = panel()
    data["u"] = 2 * data["m"] + 1
    with pytest.raises(ValueError, match="rank_deficient_OLS_design"):
        prepare_design(data, ["p", "m", "u"], "2011-01", "2020-12")


def test_duplicate_months_and_nonpositive_housing_cannot_enter_training():
    data = panel()
    duplicate = pd.concat([data, data.iloc[[20]]])
    with pytest.raises(ValueError, match="duplicate_model_panel_month"):
        prepare_design(duplicate, ["p", "m"], "2011-01", "2020-12")
    data.loc["2016-02", "p"] = 0
    with pytest.raises(ValueError, match="nonpositive_log_input=p"):
        prepare_design(data, ["p", "m"], "2011-01", "2020-12")


def test_overflowing_forecast_is_rejected_instead_of_clipped():
    fitted = fit_prepared(prepare_design(panel(), ["p", "m"], "2011-01", "2020-12"))
    beta = np.zeros_like(fitted.beta)
    beta[0, 0] = 100000
    with pytest.raises(FloatingPointError):
        predict(replace(fitted, beta=beta), 3)
