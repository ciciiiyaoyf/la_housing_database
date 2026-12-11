"""Meaningful time-boundary, missingness and selection guards for new windows."""
import numpy as np
import pandas as pd
import pytest

from src.forecasting.recent_windows import (
    aggregate_scores, choose_current, rank_validation, training_start,
)


CONFIG = {"validation_origins": ["2022-01", "2022-04"], "assessment_origins": ["2024-12"]}


def forecasts():
    rows = []
    for spec, errors in [("M1", [2., -4.]), ("M2", [1., -2.])]:
        for origin, start, error in zip(CONFIG["validation_origins"], ["2017-02", "2017-05"], errors):
            rows.append(dict(geo_level="county", geo_id="COUNTY_06037", cohort="price_only",
                family=spec, spec_id=spec, window_id="rolling60", window_months=60,
                estimator="BVAR", outcome="p", horizon=3, phase="validation", origin=origin,
                train_start=start, train_end=origin, predicted=100.+error, actual=100.,
                stable=True, origin_value=90., variables="p|i"))
    return pd.DataFrame(rows)


def test_window_boundaries_and_recent_prefix_do_not_use_future():
    panel = pd.DataFrame({"p": np.arange(144.) + 1}, index=pd.period_range("2015-01", periods=144, freq="M"))
    assert str(training_start(panel, ["p"], "2026-10", {"months": 60})) == "2021-11"
    assert str(training_start(panel, ["p"], "2026-10", {"months": 48})) == "2022-11"
    assert str(training_start(panel, ["p"], "2026-10", {"months": None})) == "2015-01"
    panel.loc["2015-01":"2017-02", "p"] = np.nan
    assert str(training_start(panel, ["p"], "2022-01", {"months": 60})) == "2017-03"
    panel.loc["2020-06", "p"] = np.nan
    assert str(training_start(panel, ["p"], "2022-01", {"months": 60})) == "2017-03"
    with pytest.raises(ValueError, match="required_series_absent"):
        training_start(panel, ["missing"], "2022-01", {"months": 60})


def test_rolling_starts_do_not_split_error_cohort():
    scores = aggregate_scores(forecasts(), CONFIG)
    assert len(scores) == 2
    m1 = scores[scores.spec_id.eq("M1")].iloc[0]
    assert m1.n == 2 and m1.complete_origin_cohort
    assert m1.rmse == pytest.approx(np.sqrt(10.))
    assert m1.mae == 3.
    assert m1.level_months_min == m1.level_months_max == 60
    assert m1.train_start_min == "2017-02" and m1.train_start_max == "2017-05"


def test_missing_actual_or_unstable_fit_cannot_win():
    raw = forecasts()
    raw.loc[(raw.spec_id == "M2") & (raw.origin == "2022-01"), "actual"] = np.nan
    scores = aggregate_scores(raw, CONFIG)
    assert not scores.loc[scores.spec_id.eq("M2"), "complete_origin_cohort"].iloc[0]
    assert rank_validation(scores).spec_id.tolist() == ["M1"]
    raw = forecasts()
    raw.loc[(raw.spec_id == "M2") & (raw.origin == "2022-01"), "stable"] = False
    assert rank_validation(aggregate_scores(raw, CONFIG)).spec_id.tolist() == ["M1"]


def test_mismatched_actuals_duplicates_and_future_training_fail():
    raw = forecasts()
    bad = raw.copy(); bad.loc[2, "actual"] = 99.
    with pytest.raises(ValueError, match="actual target"):
        aggregate_scores(bad, CONFIG)
    with pytest.raises(ValueError, match="Duplicate candidate"):
        aggregate_scores(pd.concat([raw, raw.iloc[:1]], ignore_index=True), CONFIG)
    bad = raw.copy(); bad.loc[0, "train_end"] = "2022-02"
    with pytest.raises(ValueError, match="forecast origin"):
        aggregate_scores(bad, CONFIG)


def test_assessment_never_enters_ranking():
    scores = aggregate_scores(forecasts(), CONFIG)
    with pytest.raises(ValueError, match="validation scores only"):
        rank_validation(pd.concat([scores, scores.assign(phase="assessment", rmse=0.)]))
    assert rank_validation(scores).spec_id.tolist() == ["M2", "M1"]


def test_current_fallback_follows_validation_not_current_error():
    ranked = rank_validation(aggregate_scores(forecasts(), CONFIG))
    current = ranked[["geo_level", "geo_id", "cohort", "spec_id", "window_id", "estimator", "outcome", "horizon"]].copy()
    current["available"] = True
    current["stable"] = [False, True]
    current["predicted"] = [102., 101.]
    result = choose_current(ranked, current)
    assert result.spec_id.tolist() == ["M1"]
    assert result.validation_fallback_used.iloc[0]
    current["stable"] = False
    blocked = choose_current(ranked, current)
    assert not blocked.current_usable.iloc[0]
    assert blocked.current_selection_status.iloc[0] == "blocked_no_feasible_ranked_candidate"
