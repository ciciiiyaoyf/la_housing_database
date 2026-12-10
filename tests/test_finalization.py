"""Independent numerical/selection checks, not a substitute for native Stata."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.forecasting.final_core import benchmark, fit
from src.forecasting.final_zip import VALIDATION, choose


def synthetic_panel() -> pd.DataFrame:
    """Explicitly synthetic test data; never exported as project observations."""
    rng = np.random.default_rng(38419)
    count = 140
    innovations = rng.normal(0, 0.35, (count, 2))
    growth = np.zeros((count, 2))
    for index in range(2, count):
        growth[index] = 0.2 + growth[index - 1] * np.array([0.42, 0.25]) + growth[index - 2] * 0.08 + innovations[index]
    panel = pd.DataFrame(100 * np.exp(np.cumsum(growth, axis=0) / 100),
                         index=pd.period_range("2000-01", periods=count, freq="M"), columns=["p", "r"])
    panel["m"] = 4 + np.cumsum(rng.normal(0, 0.07, count))
    return panel


def test_bvar_posterior_matches_independent_whitened_augmented_least_squares() -> None:
    panel = synthetic_panel()
    variables = ["p", "m", "r"]
    lag, prior_lambda = 3, 0.2
    fitted = fit(panel, variables, panel.index[0], panel.index[-1], lag=lag, prior_lambda=prior_lambda)
    values = np.column_stack([100 * np.diff(np.log(panel.p)), panel.m.to_numpy()[1:], 100 * np.diff(np.log(panel.r))])
    rows = np.arange(6, len(values))
    x = np.column_stack([np.ones(len(rows))] + [values[rows - ell] for ell in range(1, lag + 1)])
    y = values[rows]
    ols = np.linalg.lstsq(x, y, rcond=None)[0]
    residual = y - x @ ols
    sigma = residual.T @ residual / (len(rows) - x.shape[1])
    scales = np.sqrt(np.diag(sigma))
    q, k = x.shape[1], len(variables)
    means = np.zeros((q, k))
    means[2, 1] = 1  # m is the second endogenous variable, first own lag.
    std = np.empty((q, k))
    std[0] = 10 * scales
    for ell in range(1, lag + 1):
        for predictor in range(k):
            for equation in range(k):
                std[1 + (ell - 1) * k + predictor, equation] = prior_lambda / ell * (1 if predictor == equation else .5 * scales[equation] / scales[predictor])
    # Independent augmented regression, rather than repeating the normal-equation
    # posterior solver: whiten equation-stacked likelihood then append priors.
    whitening = np.kron(np.linalg.inv(np.linalg.cholesky(sigma)), np.eye(len(rows)))
    likelihood_design = whitening @ np.kron(np.eye(k), x)
    prior_weight = np.diag(1 / std.ravel(order="F"))
    aug_x = np.vstack([likelihood_design, prior_weight])
    aug_y = np.concatenate([whitening @ y.ravel(order="F"), prior_weight @ means.ravel(order="F")])
    independent = np.linalg.lstsq(aug_x, aug_y, rcond=None)[0].reshape((q, k), order="F")
    np.testing.assert_allclose(fitted.beta, independent, rtol=1e-7, atol=1e-8)
    np.testing.assert_allclose(fitted.sigma, sigma, rtol=1e-10, atol=1e-12)
    assert fitted.n == len(panel) - 7


@pytest.mark.parametrize("outcome", ["p", "m"])
def test_standalone_ar3_point_path_matches_direct_ols_recursion(outcome: str) -> None:
    panel = synthetic_panel()
    actual, radius = benchmark(panel, outcome, panel.index[0], panel.index[-1], "AR3", horizon=15)
    raw = panel[outcome].to_numpy()
    values = raw[1:] if outcome == "m" else 100 * np.diff(np.log(raw))
    rows = np.arange(6, len(values))
    x = np.column_stack([np.ones(len(rows))] + [values[rows - lag] for lag in (1, 2, 3)])
    beta = np.linalg.lstsq(x, values[rows], rcond=None)[0]
    history = list(values)
    predicted = []
    for _ in range(15):
        value = beta[0] + sum(beta[lag] * history[-lag] for lag in (1, 2, 3))
        predicted.append(value)
        history.append(value)
    expected = np.asarray(predicted) if outcome == "m" else raw[-1] * np.exp(np.cumsum(predicted) / 100)
    np.testing.assert_allclose(actual, expected, rtol=1e-11, atol=1e-10)
    companion = np.array([beta[1:], [1, 0, 0], [0, 1, 0]])
    assert radius == pytest.approx(max(abs(np.linalg.eigvals(companion))))


def selection_rows() -> pd.DataFrame:
    common = dict(geo_id="ZIP_00123", outcome="p", horizon=3, phase="validation", n=5,
                  origins="|".join(VALIDATION), train_start="2015-01", stable_all=True)
    return pd.DataFrame([common | dict(spec_id="M1", estimator="BVAR", rmse=10, mae=8),
                         common | dict(spec_id="AR3_p", estimator="AR3", rmse=11, mae=7)])


def test_selection_rejects_retrospective_information() -> None:
    rows = selection_rows()
    rows.loc[1, "phase"] = "retrospective"
    rows.loc[1, "rmse"] = 0
    with pytest.raises(ValueError, match="validation only"):
        choose(rows)


def test_selection_excludes_unstable_and_incomplete_candidates() -> None:
    rows = selection_rows()
    rows.loc[0, "stable_all"] = False
    assert choose(rows).iloc[0].estimator == "AR3"
    rows.loc[0, "stable_all"] = True
    rows.loc[0, "origins"] = "2020-09|2020-12|2021-03|2021-06|2021-09"
    assert choose(rows).iloc[0].estimator == "AR3"


def test_selection_requires_identical_training_starts() -> None:
    rows = selection_rows()
    rows.loc[1, "train_start"] = "2016-01"
    with pytest.raises(ValueError, match="Unmatched training starts"):
        choose(rows)
