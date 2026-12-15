"""Protect saved-score identity, comparable samples, and selection timing."""
import numpy as np
import pandas as pd
import pytest

from src.forecasting.model_scorecard import (
    RETROSPECTIVE, VALIDATION, add_stability_counts, annotate_candidates,
    postgap_accuracy, selected_accuracy,
)


def candidate(**changes):
    row = dict(geo_level="zip", geo_id="ZIP_90001", outcome="p", horizon=3,
               spec_id="M1_shared_county_price_only", family="M1", cohort="price_only",
               estimator="BVAR", phase="validation", variables="p|i", train_start="2015-01",
               n=5, origins="|".join(VALIDATION), rmse=10.0, mae=8.0, stable_all=True,
               stable_forecast_count=5, unstable_forecast_count=0,
               matched_AR3=True, matched_NAIVE=True)
    return {**row, **changes}


def test_only_complete_stable_primary_validation_evidence_can_rank():
    rows = [candidate(), candidate(spec_id="M2", rmse=1., stable_all=False),
            candidate(spec_id="M3", rmse=.5, n=4, origins="|".join(VALIDATION[:-1])),
            candidate(spec_id="M8", rmse=.01, phase="retrospective", n=10,
                      origins="|".join(RETROSPECTIVE)),
            candidate(spec_id="M1_price_rent", rmse=.1, cohort="price_rent")]
    result = annotate_candidates(pd.DataFrame(rows))
    assert result.loc[result.frozen_rmse_winner, "spec_id"].tolist() == ["M1_shared_county_price_only"]
    assert result.eligible_for_validation_selection.sum() == 1
    assert result.loc[result.phase.eq("retrospective"), "validation_rmse_rank"].isna().all()
    assert not result.used_for_new_selection.any()


def test_rmse_winner_and_minimum_mae_are_distinct():
    result = annotate_candidates(pd.DataFrame([
        candidate(), candidate(spec_id="M2", family="M2", rmse=11., mae=4.),
        candidate(estimator="NAIVE", rmse=9., mae=7.),
    ]))
    assert result.loc[result.frozen_rmse_winner, "estimator"].tolist() == ["NAIVE"]
    assert result.loc[result.best_validation_bvar, "spec_id"].tolist() == ["M1_shared_county_price_only"]
    assert result.loc[result.minimum_validation_mae, "spec_id"].tolist() == ["M2"]


def test_county_ties_prefer_simple_and_preserve_comparison_parent():
    rows = [candidate(geo_level="county", estimator=e) for e in ["BVAR", "AR3", "NAIVE"]]
    result = annotate_candidates(pd.DataFrame(rows))
    winner = result[result.frozen_rmse_winner].iloc[0]
    assert winner.estimator == "NAIVE"
    assert winner.actual_variables == "p"
    assert winner.cohort_variables == "p|i"
    assert winner.comparison_system_family == "M1"
    assert winner.model_family == "Not applicable: univariate benchmark"


def test_different_training_starts_cannot_enter_same_validation_ranking():
    rows = [candidate(), candidate(spec_id="M2", train_start="2016-01")]
    with pytest.raises(ValueError, match="incomparable training starts"):
        annotate_candidates(pd.DataFrame(rows))


def test_duplicate_score_identity_rejected():
    with pytest.raises(ValueError, match="Duplicate model metric identity"):
        annotate_candidates(pd.DataFrame([candidate(), candidate()]))


def test_saved_metrics_are_reconciled_with_origin_errors():
    scores = pd.DataFrame([candidate(n=2, origins="2020-12|2021-03", rmse=np.sqrt(2.5),
                                     mae=1.5, stable_all=False)])
    forecasts = pd.DataFrame([
        dict(candidate(), origin="2020-12", predicted=101., actual=100., stable=True),
        dict(candidate(), origin="2021-03", predicted=98., actual=100., stable=False),
    ])
    result = add_stability_counts(scores.drop(columns=["stable_forecast_count", "unstable_forecast_count"]), forecasts)
    assert result.stable_forecast_count.tolist() == [1]
    assert result.unstable_forecast_count.tolist() == [1]
    scores.loc[0, "mae"] = .01
    with pytest.raises(ValueError, match="does not reconcile"):
        add_stability_counts(scores.drop(columns=["stable_forecast_count", "unstable_forecast_count"]), forecasts)


def selected_fixture():
    rows = []
    for phase, origins in [("validation", VALIDATION), ("retrospective", RETROSPECTIVE)]:
        for estimator, rmse, mae in [("BVAR", 10., 8.), ("AR3", 9., 7.), ("NAIVE", 12., 6.)]:
            rows.append(candidate(phase=phase, n=len(origins), origins="|".join(origins),
                                  estimator=estimator, rmse=rmse, mae=mae,
                                  stable_forecast_count=len(origins)))
    candidates = annotate_candidates(pd.DataFrame(rows))
    choices = pd.DataFrame([dict(geo_level="zip", geo_id="ZIP_90001", outcome="p", selection_horizon=3,
        spec_id="ZIP_AR3_p", source_spec_id="M1_shared_county_price_only", estimator="AR3",
        validation_rmse=9., validation_mae=np.nan, train_start="2015-01", current_origin="2026-10",
        issue_date="2026-12-10", interpolation_used=False, rent_join_review_flag=False)])
    current = pd.DataFrame([dict(choices.iloc[0], horizon=3, origin_month="2026-10", level_months=142,
                                response_months=135, target_month="2027-01")])
    return choices, candidates, current


def test_zip_operational_alias_resolves_exact_saved_score_and_target_only_inputs():
    choices, candidates, current = selected_fixture()
    row = selected_accuracy(choices, candidates, current).iloc[0]
    assert row.selected_spec_id == "ZIP_AR3_p"
    assert row.comparison_parent_spec_id == "M1_shared_county_price_only"
    assert row.validation_mae == 7.
    assert row.retrospective_mae == 7.
    assert row.current_response_rows == 135
    assert row.actual_variables == "p" and row.cohort_variables == "p|i"
    assert row.best_bvar_validation_model_family == "M1"
    assert row.best_bvar_retrospective_mae == 8.
    assert not row.selected_also_minimum_validation_mae


def test_changed_current_training_endpoint_is_not_silently_reported():
    choices, candidates, current = selected_fixture()
    current.loc[0, "origin_month"] = "2026-09"
    with pytest.raises(ValueError, match="training contract disagree"):
        selected_accuracy(choices, candidates, current)


def gap_fixture():
    affected = pd.DataFrame([dict(geo_level="zip", geo_id="ZIP_90001", outcome="p", selection_horizon=3,
                                  spec_id="M8", estimator="BVAR")])
    forecasts = pd.DataFrame([
        dict(affected.iloc[0], variant=variant, origin="2025-11", target_month="2026-02", horizon=3,
             train_start="2015-01", predicted=prediction, actual=100., stable=True)
        for variant, prediction in [("interpolated_original", 102.), ("unimputed_fallback", 104.)]
    ])
    return affected, forecasts


def test_postgap_errors_use_only_identical_samples_and_never_reselect():
    affected, forecasts = gap_fixture()
    row = postgap_accuracy(forecasts, affected).iloc[0]
    assert row.paired_origins == 1
    assert row.original_rmse == row.original_mae == 2.
    assert row.fallback_rmse == row.fallback_mae == 4.
    assert row.rmse_gain_vs_fallback_pct == row.mae_gain_vs_fallback_pct == 50.
    assert not row.used_for_selection
    forecasts.loc[1, "train_start"] = "2016-01"
    row = postgap_accuracy(forecasts, affected).iloc[0]
    assert row.paired_origins == 0 and pd.isna(row.original_rmse)
    assert row.unpaired_original_rows == row.unpaired_fallback_rows == 1


def test_postgap_different_actuals_fail_instead_of_fabricating_comparability():
    affected, forecasts = gap_fixture()
    forecasts.loc[1, "actual"] = 101.
    with pytest.raises(ValueError, match="different actual outcomes"):
        postgap_accuracy(forecasts, affected)


@pytest.mark.parametrize("row,column,value", [
    (0, "predicted", np.inf), (1, "predicted", -np.inf),
    (0, "actual", np.inf), (1, "actual", -np.inf),
])
def test_postgap_nonfinite_pair_stays_visible_without_a_score(row, column, value):
    affected, forecasts = gap_fixture()
    forecasts.loc[row, column] = value
    result = postgap_accuracy(forecasts, affected).iloc[0]
    assert result.comparison_status == "no_realized_paired_outcome"
    assert result.paired_origins == 0
    assert result.unpaired_original_rows == result.unpaired_fallback_rows == 1
    assert pd.isna(result.original_rmse) and pd.isna(result.fallback_mae)


def test_pending_postgap_choice_remains_visible_without_scores():
    affected, forecasts = gap_fixture()
    affected.loc[0, "selection_horizon"] = 12
    row = postgap_accuracy(forecasts, affected).iloc[0]
    assert row.comparison_status == "no_realized_paired_outcome"
    assert row.paired_origins == 0 and pd.isna(row.original_mae)


def test_run_summaries_keep_every_input_and_output_in_the_same_run(tmp_path, monkeypatch):
    from c_modeling import c3_model_summaries as summaries

    destination = tmp_path / "output/forecasting/run_test"
    scorecard = destination / "scorecard"
    recent = destination / "recent"
    calls = []

    def accuracy(root, out, *, run_dir):
        calls.append(("accuracy", root, out, run_dir))
        out.mkdir(parents=True)
        return {"output_rows": {"selected_model_accuracy.csv": 1}}

    def freshness(root, out, *, run_dir):
        calls.append(("freshness", root, out, run_dir))
        return {"saved_run_matches_live_canonical_facts": True}

    def review(run, output):
        calls.append(("review", run, output))
        return {"cohort_rows": 1}

    monkeypatch.setattr(summaries.model_scorecard, "build", accuracy)
    monkeypatch.setattr(summaries.model_freshness, "build", freshness)
    monkeypatch.setattr(summaries.recent_evidence, "export_joint_review", review)
    summaries.run(tmp_path, destination)
    assert calls == [
        ("accuracy", tmp_path, scorecard, destination),
        ("freshness", tmp_path, scorecard, destination),
        ("review", recent, recent / "joint_review"),
    ]
    log = pd.read_csv(scorecard / "scorecard_transformation_log.csv")
    assert set(log.transformation_id) == {
        "saved_accuracy", "paired_postgap_accuracy", "completed_input_coverage", "source_release_calendar"}

    calls.clear()
    monkeypatch.setattr(summaries.model_scorecard, "build", lambda *a, **kw: {})
    monkeypatch.setattr(summaries.model_freshness, "build",
                        lambda *a, **kw: {"saved_run_matches_live_canonical_facts": False})
    with pytest.raises(ValueError, match="interpolation evidence"):
        summaries.run(tmp_path, destination)
    assert not calls
