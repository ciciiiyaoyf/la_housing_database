"""Reporting contracts that prevent misleading forecast freshness claims."""
import hashlib
import json

import duckdb
import pandas as pd
import pytest

from src.forecasting.model_freshness import (
    build, completed_observations, joint_endpoint, retrieval_times, training_window,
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


def test_audit_uses_the_run_interpolation_and_finance_files(tmp_path):
    """A tiny isolated fixture has no published choices or previous experiment files."""
    run = tmp_path / "output/forecasting/run_test"
    current = run / "interpolation"
    fixed = run / "fixed"
    for path in [tmp_path / "database", tmp_path / "config", current / "inputs", fixed / "m5", fixed / "m7"]:
        path.mkdir(parents=True)
    (tmp_path / "config/source_release_calendar.json").write_text('{"client_as_of":"2026-12-10"}')
    with duckdb.connect(str(tmp_path / "database/housing.duckdb")) as con:
        con.execute("""
            CREATE SCHEMA analytics;
            CREATE SCHEMA raw;
            CREATE TABLE analytics.fact_housing_observation AS SELECT
              'COUNTY_06037' geo_id, 'zhvi' variable_id, 'monthly' final_frequency,
              DATE '2026-10-31' observation_date, 1 AS value, 'fixture' source_id,
              'test' source_vintage, '2026-11-01T12:00:00Z' retrieved_at,
              'test.csv' source_filename, 'test' checksum_sha256;
            CREATE TABLE raw.file_manifest (source_id VARCHAR, data_vintage VARCHAR, retrieved_at VARCHAR,
              source_filename VARCHAR, checksum_sha256 VARCHAR, provider_release_date DATE,
              provider_release_date_status VARCHAR, source_publication_date DATE,
              publication_date_status VARCHAR, source_last_updated DATE);
            CREATE TABLE analytics.county_monthly_panel AS SELECT '06037' county_fips,
              DATE '2026-10-31' AS date, 1 mortgage_payment_20pct_down, 2 mortgage_payment_10pct_down;
            CREATE TABLE analytics.housing_finance_monthly_rt AS SELECT
              '06037' county_fips, 'acs_implied_first_mortgage_balance_raw_monthly_rt' variable_id,
              'test' estimate_variant, DATE '2025-07-31' AS month, 1 AS value, 'fixture' source_id,
              'test' source_vintage, '2026-08-17T12:00:00Z' retrieved_at, 'test.csv' source_filename,
              'test' checksum_sha256, NULL source_period_start, NULL source_period_end,
              DATE '2026-08-17' information_cutoff_date, NULL release_date, NULL source_release_dates,
              NULL availability_date, NULL availability_date_basis, NULL monthly_method,
              NULL construction_method, False is_carried_forward, True is_scenario
        """)
        count, digest = con.execute(
            "SELECT count(*), bit_xor(hash(f)) FROM analytics.fact_housing_observation f"
        ).fetchone()
    (current / "canonical_preservation.json").write_text(json.dumps(
        {"after_fact_count": count, "after_fact_hash": digest}))
    choice = dict(geo_level="county", geo_id="COUNTY_06037", outcome="p", selection_horizon=3,
                  spec_id="county_M3_price_only", family="M3", estimator="BVAR", interpolation_used=True)
    pd.DataFrame([choice]).to_csv(current / "current_model_choices.csv", index=False)
    pd.DataFrame([dict(choice, train_start="2015-01", origin_month="2026-10")]).to_csv(
        current / "current_forecasts.csv", index=False)
    imputed = current / "inputs/interpolated_input_values.csv"
    imputed.write_text("geo_id,variable_id,month\nCOUNTY_06037,unemployment_rate,2025-10\n")
    (fixed / "m5/current_forecasts.csv").write_text(
        "model_id,level_start,origin,level_months,n_response\nM5_payment_20pct,2015-01,2026-10,142,135\n")
    (fixed / "m7/jobs.csv").write_text("train_start,origin_month\n2022-01,2025-07\n")

    out = run / "scorecard"
    manifest = build(tmp_path, out, run_dir=run)
    assert manifest["saved_run_matches_live_canonical_facts"]
    assert manifest["saved_current_inputs"]["inputs/interpolated_input_values.csv"] == hashlib.sha256(
        imputed.read_bytes()).hexdigest()
    inputs = pd.read_csv(out / "model_input_freshness.csv")
    assert inputs.imputed_training_cell_count.sum() == 1
    finance = pd.read_csv(out / "financing_data_freshness.csv")
    assert finance.loc[finance.family.eq("M5"), "saved_fit_origins"].dropna().tolist() == ["2026-10"]
    assert finance.loc[finance.family.eq("M7"), "saved_fit_origins"].tolist() == ["2025-07"]

    (current / "canonical_preservation.json").write_text(json.dumps(
        {"after_fact_count": count, "after_fact_hash": digest + 1}))
    assert not build(tmp_path, out, run_dir=run)["saved_run_matches_live_canonical_facts"]
