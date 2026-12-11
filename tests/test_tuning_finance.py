"""Selection and time-boundary checks for financing BVAR tuning."""
import json
import numpy as np
import pandas as pd
import pytest

from src.forecasting import tuning_finance as finance


def _forecast(candidate, origin, error, stable=True):
    return dict(spec_id="M5_payment_20pct", family="M5", outcome="p", horizon=3,
        phase="validation", candidate_id=candidate, window_id="full", lag=3,
        prior_lambda=.2, rate_mode="level", rate_prior_mean=1., seasonal=False,
        origin=origin, train_start="2015-01", target_month=str(pd.Period(origin, "M")+3),
        actual=100., predicted=100.+error, stable=stable, spectral_radius=.9 if stable else 1.02)


def test_stable_primary_and_finite_sensitivity_are_explicit_and_validation_only():
    origins = ["2022-01", "2022-04"]
    data = pd.DataFrame([_forecast(name, date, error, stable)
        for name, error, stable in [("stable", 10., True), ("unstable", 1., False)] for date in origins])
    scores = finance.score_forecasts(data, {"validation": origins})
    choices = finance.select_validation(scores).set_index("selection_policy")
    assert choices.at["strict_stable_primary", "candidate_id"] == "stable"
    assert choices.at["finite_only_sensitivity", "candidate_id"] == "unstable"
    with pytest.raises(ValueError, match="validation scores only"):
        finance.select_validation(scores.assign(phase="assessment"))


def test_missing_origins_cannot_win_and_duplicates_stop_scoring():
    origins = ["2022-01", "2022-04"]
    data = pd.DataFrame([_forecast("complete", o, 4.) for o in origins]
                        + [_forecast("incomplete", origins[0], 0.)])
    choices = finance.select_validation(finance.score_forecasts(data, {"validation": origins}))
    assert choices.candidate_id.eq("complete").all()
    with pytest.raises(ValueError, match="Duplicate financing"):
        finance.score_forecasts(pd.concat([data, data.iloc[[0]]]), {"validation": origins})


def test_finance_evaluation_caches_only_training_data_and_preserves_failures():
    rng = np.random.default_rng(177)
    months = pd.period_range("2015-01", "2025-01", freq="M")
    panel = pd.DataFrame({v: scale*np.exp(np.cumsum(rng.normal(.1, 1, len(months)))/100)
        for v, scale in [("p", 600000), ("i", 8000), ("pay20", 3000)]}, index=months)
    panel["m"] = 4.+np.cumsum(rng.normal(0, .05, len(months)))
    config = dict(windows=[dict(window_id="full", months=None, floor="2015-01")],
                  horizons=[3, 6, 12], common_holdback=6, minimum_response_rows=36)
    candidate = dict(candidate_id="fixture", window_id="full", lag=3, prior_lambda=.2,
                     rate_mode="difference", rate_prior_mean=0., seasonal=True)
    args = (finance.M5_SPECS, [candidate], config, "validation", ["2022-10"], ["p", "i"], "M5")
    a, _, failures = finance.evaluate(panel, *args)
    # The payment spec and rate control fit; missing sale-price control is kept.
    assert set(a.spec_id) == {"rate_baseline", "M5_payment_20pct"}
    assert set(failures.spec_id) == {"underlying_price_control"}
    changed = panel.copy()
    changed.loc["2022-11":] *= 3
    b, _, _ = finance.evaluate(changed, *args)
    np.testing.assert_array_equal(a.predicted, b.predicted)
    assert not np.array_equal(a.actual, b.actual)


def test_unfinished_month_is_excluded_before_coverage_or_fitting():
    panel = pd.DataFrame({"m": [6., 6.1]}, index=pd.period_range("2026-11", "2026-12", freq="M"))
    completed = finance._completed_panel(panel, "2026-12-11")
    assert list(map(str, completed.index)) == ["2026-11"]


@pytest.mark.parametrize("field,value,match", [
    ("stable", "True", "explicit booleans"),
    ("spectral_radius", 1.1, "disagrees with dynamic radius"),
    ("target_month", "2022-08", "Target month"),
    ("actual", 101., "disagree on target actuals"),
])
def test_structural_scoring_conflicts_stop_validation(field, value, match):
    data = pd.DataFrame([_forecast("first", "2022-01", 4.), _forecast("second", "2022-01", 1.)])
    if field == "stable":
        data[field] = data[field].astype(object)
    data.loc[1, field] = value
    with pytest.raises(ValueError, match=match):
        finance.score_forecasts(data, {"validation": ["2022-01"]})


def test_changed_config_reuse_stops_before_loading_or_overwriting(tmp_path, monkeypatch):
    out = tmp_path/"results"
    out.mkdir()
    original = {"as_of": "2026-12-10", "windows": finance.DEFAULT_WINDOWS}
    (out/"resolved_config.json").write_text(json.dumps(original))
    monkeypatch.setattr(finance, "identity", lambda database: {"rows": 1})
    monkeypatch.setattr(finance, "load_payment_inputs", lambda database: pytest.fail("must not load"))
    with pytest.raises(ValueError, match="new output directory"):
        finance.run(tmp_path/"unused.duckdb", out, dict(original, as_of="2026-12-11"))
    assert json.loads((out/"resolved_config.json").read_text()) == original


def test_baseline_window_is_frozen_before_comparing_later_errors():
    rows = [_forecast("old_full", "2022-01", 4.),
            _forecast("old_recent", "2022-01", 3.), _forecast("tuned", "2022-01", 2.)]
    rows[1]["window_id"] = "rolling60"
    rows[2]["prior_lambda"] = .5
    validation = finance.score_forecasts(pd.DataFrame(rows), {"validation": ["2022-01"]})
    chosen = finance.select_validation(validation)
    later = []
    for row, error in zip(rows, [1., 100., 10.]):
        later.append(row | dict(origin="2025-01", target_month="2025-04", phase="assessment", predicted=100.+error))
    assessment = finance.score_forecasts(pd.DataFrame(later), {"assessment": ["2025-01"]})
    comparison = finance.improvement_comparison(chosen, validation, assessment)
    assert comparison.iloc[0].baseline_candidate_id == "old_recent"
    assert comparison.iloc[0].baseline_assessment_rmse == 100.
    assert comparison.iloc[0].assessment_rmse == 10.
