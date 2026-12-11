"""Guard the time boundaries and comparable errors of the tuning contest."""
import numpy as np
import pandas as pd
import pytest

from src.forecasting.tuning_selection import score_forecasts, select_validation


CONFIG = {"validation_origins": ["2022-01", "2022-04"], "assessment_origins": ["2024-12"]}


def forecasts():
    rows = []
    for candidate, errors in [("a", [2., -4.]), ("b", [1., -2.])]:
        for origin, error, start in zip(CONFIG["validation_origins"], errors, ["2017-02", "2017-05"]):
            rows.append(dict(geo_level="county", geo_id="COUNTY_06037", spec_id="county_M2_price_only",
                candidate_id=candidate, outcome="p", horizon=3, phase="validation", family="M2",
                cohort="price_only", window_id="rolling60", lag=3, prior_lambda=.2, rate_mode="level",
                rate_prior_mean=1., seasonal=False, estimator="BVAR", origin=origin, train_start=start,
                train_end=origin, target_month=str(pd.Period(origin, "M")+3), predicted=100.+error,
                actual=100., stable=True, spectral_radius=.95, q=10, response_rows=53))
    return pd.DataFrame(rows)


def test_scoring_preserves_matched_origins_rolling_dates_and_exact_errors():
    scores = score_forecasts(forecasts(), CONFIG)
    a = scores[scores.candidate_id.eq("a")].iloc[0]
    assert a.n == 2 and a.complete and a.stable_all
    assert a.rmse == pytest.approx(np.sqrt(10)) and a.mae == 3.
    assert a.train_start_min == "2017-02" and a.train_start_max == "2017-05"
    assert a.origins == "2022-01|2022-04"
    assert a.response_rows_min == a.response_rows_max == 53
    assert select_validation(scores, CONFIG).candidate_id.tolist() == ["b"]


def test_missing_actual_and_missing_origin_cannot_win():
    raw = forecasts()
    raw.loc[raw.candidate_id.eq("b") & raw.origin.eq("2022-01"), "actual"] = np.nan
    scores = score_forecasts(raw, CONFIG)
    b = scores[scores.candidate_id.eq("b")].iloc[0]
    assert not b.complete and b.n == 1
    assert select_validation(scores, CONFIG).candidate_id.tolist() == ["a"]
    raw = forecasts().drop(index=2)
    assert select_validation(score_forecasts(raw, CONFIG), CONFIG).candidate_id.tolist() == ["a"]


def test_primary_stability_and_explicit_finite_only_sensitivity_are_separate():
    raw = forecasts()
    raw.loc[raw.candidate_id.eq("b") & raw.origin.eq("2022-01"), ["stable", "spectral_radius"]] = [False, 1.02]
    scores = score_forecasts(raw, CONFIG)
    primary = select_validation(scores, CONFIG)
    sensitivity = select_validation(scores, CONFIG, require_stable=False)
    assert primary.candidate_id.tolist() == ["a"]
    assert sensitivity.candidate_id.tolist() == ["b"]
    assert sensitivity.selection_policy.iloc[0] == "finite_only_sensitivity"
    assert not sensitivity.assessment_used_for_selection.any()


def test_benchmarks_do_not_replace_bvar_primary():
    raw = forecasts()
    benchmark = raw[raw.candidate_id.eq("a")].assign(candidate_id="ar", spec_id="AR3_p", family="AR3",
        estimator="AR3", predicted=100., q=4)
    scores = score_forecasts(pd.concat([raw, benchmark], ignore_index=True), CONFIG)
    assert select_validation(scores, CONFIG).candidate_id.tolist() == ["b"]
    assert select_validation(scores, CONFIG, only_bvar=False).candidate_id.tolist() == ["ar"]


def test_assessment_and_current_values_cannot_rank_validation_choice():
    raw = forecasts()
    later = raw.iloc[:1].assign(phase="assessment", origin="2024-12", train_end="2024-12",
        target_month="2025-03", predicted=100.)
    current = later.assign(phase="current", predicted=1e9, actual=np.nan)
    scores = score_forecasts(pd.concat([raw, later, current], ignore_index=True), CONFIG)
    with pytest.raises(ValueError, match="validation scores only"):
        select_validation(scores, CONFIG)
    selected = select_validation(scores[scores.phase.eq("validation")], CONFIG)
    assert selected.candidate_id.tolist() == ["b"]
    altered = scores[scores.phase.eq("validation")].assign(assessment_rmse=[0., 1e9], current_usable=[True, False])
    assert select_validation(altered, CONFIG).candidate_id.tolist() == ["b"]


def test_structural_mismatches_and_future_training_raise():
    raw = forecasts()
    with pytest.raises(ValueError, match="Duplicate tuning candidate"):
        score_forecasts(pd.concat([raw, raw.iloc[:1]], ignore_index=True), CONFIG)
    bad = raw.copy(); bad.loc[2, "actual"] = 99.
    with pytest.raises(ValueError, match="observed target"):
        score_forecasts(bad, CONFIG)
    bad = raw.copy(); bad.loc[0, "train_end"] = "2022-02"
    with pytest.raises(ValueError, match="forecast origin"):
        score_forecasts(bad, CONFIG)
    bad = raw.copy(); bad.loc[0, "target_month"] = "2022-05"
    with pytest.raises(ValueError, match="Target month"):
        score_forecasts(bad, CONFIG)
    bad = raw.copy(); bad.loc[0, "spectral_radius"] = 1.02
    with pytest.raises(ValueError, match="Stable flag"):
        score_forecasts(bad, CONFIG)


def test_settings_cannot_change_within_one_configuration():
    raw = forecasts(); raw.loc[0, "prior_lambda"] = .05
    with pytest.raises(ValueError, match="changes prior_lambda"):
        score_forecasts(raw, CONFIG)


def test_score_claims_are_checked_against_schedule_and_unique_identity():
    scores = score_forecasts(forecasts(), CONFIG)
    with pytest.raises(ValueError, match="Duplicate tuning score"):
        select_validation(pd.concat([scores, scores.iloc[:1]], ignore_index=True), CONFIG)
    bad = scores.copy(); bad.loc[0, "origins"] = "2022-01|2022-07"
    with pytest.raises(ValueError, match="configured validation origins"):
        select_validation(bad, CONFIG)
    bad = scores.copy(); bad.loc[0, "max_radius"] = 1.03
    with pytest.raises(ValueError, match="Stable score"):
        select_validation(bad, CONFIG)


def test_family_choices_and_exact_ties_are_deterministic():
    raw = forecasts()
    other = raw[raw.candidate_id.eq("b")].assign(family="M3", spec_id="county_M3_price_only", candidate_id="c", q=7, lag=2)
    scores = score_forecasts(pd.concat([raw, other], ignore_index=True), CONFIG)
    assert select_validation(scores, CONFIG).candidate_id.tolist() == ["c"]
    assert set(select_validation(scores, CONFIG, per_family=True).candidate_id) == {"b", "c"}
    tied = scores[scores.candidate_id.eq("b")]
    copies = pd.concat([tied, tied.assign(candidate_id="a")], ignore_index=True)
    assert select_validation(copies.sample(frac=1, random_state=7), CONFIG).candidate_id.tolist() == ["a"]


def test_same_hyperparameter_id_can_be_compared_in_distinct_family_specs():
    raw = forecasts()
    other = raw[raw.candidate_id.eq("b")].assign(family="M3", spec_id="county_M3_price_only", q=7)
    scores = score_forecasts(pd.concat([raw, other], ignore_index=True), CONFIG)
    assert len(scores) == 3
    assert select_validation(scores, CONFIG).family.tolist() == ["M3"]


def test_finite_only_does_not_admit_an_unmeasurable_dynamic_system():
    scores = score_forecasts(forecasts(), CONFIG)
    scores.loc[scores.candidate_id.eq("b"), ["stable_all", "max_radius"]] = [False, np.nan]
    assert select_validation(scores, CONFIG, require_stable=False).candidate_id.tolist() == ["a"]


def test_refit_identity_and_baseline_metadata_survive_scoring():
    raw = forecasts().assign(variables="p|i|m", baseline=True, window_months=60)
    scores = score_forecasts(raw, CONFIG)
    assert scores.variables.eq("p|i|m").all()
    assert scores.baseline.all() and scores.window_months.eq(60).all()
