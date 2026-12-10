"""Reporting contracts that prevent misleading forecast freshness claims."""
import pandas as pd
import pytest

from src.forecasting.model_freshness import (
    completed_observations, joint_endpoint, retrieval_times, training_window,
    _saved_fit_map, _provenance,
)


def test_unfinished_month_end_is_not_completed_information():
    data = pd.DataFrame({"observation_date": pd.to_datetime([
        "2026-10-31", "2026-11-30", "2026-12-31"]),
        "value": [7.328, 7.195, 7.21]})
    completed = completed_observations(data, "2026-12-10")
    assert completed.observation_date.max() == pd.Timestamp("2026-11-30")
    assert len(completed) == 2
    assert len(data) == 3  # source frame stays untouched


def test_non_month_end_labels_do_not_pass_as_monthly_coverage():
    data = pd.DataFrame({"observation_date": ["2026-12-03"], "value": [7.21]})
    with pytest.raises(ValueError, match="non-month-end"):
        completed_observations(data, "2026-12-10")


@pytest.mark.parametrize("series", [{"p": {"2026-10"}}, {"p": {"2026-10"}, "r": set()}])
def test_missing_required_variable_cannot_be_skipped_in_endpoint_minimum(series):
    assert joint_endpoint(series, ["p", "r"]) == (None, ["r"])


def test_joint_candidate_requires_simultaneously_observed_month():
    endpoint, missing = joint_endpoint({"p": {"2026-08", "2026-10"},
                                       "r": {"2026-08", "2026-09"}}, ["p", "r"])
    assert endpoint == "2026-08"  # minimum of the two maxima would be wrong
    assert missing == []


def test_benchmark_target_can_be_newer_than_parent_comparison_cohort():
    values = {"p": {"2026-10"}, "i": {"2026-10", "2026-11"}}
    assert joint_endpoint(values, ["i"])[0] == "2026-11"
    assert joint_endpoint(values, ["p", "i"])[0] == "2026-10"


def test_late_start_zip_keeps_its_actual_sample_length():
    result = training_window("2017-06", "2026-10", "113", "106")
    assert result == {"saved_training_start": "2017-06", "saved_training_end": "2026-10",
                      "saved_level_months": 113, "saved_response_rows": 106}
    with pytest.raises(ValueError, match="level count"):
        training_window("2017-06", "2026-10", "142", "135")


def test_utc_retrieval_date_is_not_mislabeled_as_local_date():
    result = retrieval_times("2026-12-10T05:59:53.189069+00:00")
    assert result["retrieved_at_utc"].startswith("2026-12-10T05:59")
    assert result["retrieved_at_local"].startswith("2026-12-09T21:59")
    assert result["retrieved_at_local"].endswith("-08:00")
    with pytest.raises(ValueError, match="timezone"):
        retrieval_times("2026-12-10 05:59:53")


def test_vintage_and_retrieval_do_not_fabricate_provider_release_date():
    result = _provenance(pd.Series({"source_vintage": "2026-12-10",
        "retrieved_at": "2026-12-10T05:59:53+00:00", "provider_last_updated": "nan"}))
    assert result["source_vintage"] == "2026-12-10"
    assert result["provider_last_updated"] is None
    assert result["verified_provider_release_date"] is None
    assert result["provider_release_date_verified"] is False


def test_saved_fit_ambiguity_is_an_error_not_first_row_selection():
    rows = pd.DataFrame([
        dict(geo_level="zip", geo_id="ZIP_91210", outcome="p", selection_horizon="3",
             train_start=start, origin_month="2026-10", spec_id="s", estimator="AR3",
             level_months="135", response_rows="128")
        for start in ["2015-08", "2015-01"]])
    with pytest.raises(ValueError, match="Ambiguous saved fit"):
        _saved_fit_map(rows)
