"""An absent raw archive is excusable only for verified, retained observations."""

from dataclasses import replace
from shutil import copyfile

import duckdb
import pandas as pd
import pytest

from src.cleaning.common import finalize
from src.common.config import load_config
from src.ingestion.refresh import REFRESH_STATUS_COLUMNS, _clean_path, _clean_signature, _signature_fields
from src.validation.retained_sources import check_raw_inventory


SID = "census_acs_5year_b05002"
RUN = "refresh_independent_20261201T120000000000Z"
ISSUES = "raw_snapshot_present|manifest_present|checksum_present|retrieval_timestamp_present"
REPORT = "metadata/source_refresh_status.csv"
FACT = "data/final/fact_housing_observation.parquet"


@pytest.fixture(scope="module")
def project():
    return load_config()


@pytest.fixture
def retained(tmp_path, project):
    config = replace(project, root=tmp_path)
    source = config.selected_sources(SID)[0]
    database = tmp_path / config.pipeline["database_path"]
    database.parent.mkdir(parents=True)
    (tmp_path / "metadata").mkdir()
    (tmp_path / FACT).parent.mkdir(parents=True)
    clean_path = _clean_path(tmp_path, SID)
    clean = finalize(pd.DataFrame([{
        "observation_date": "2024-12-31", "source_observation_date": "2024-12-31",
        "period_start": "2020-01-01", "period_end": "2024-12-31",
        "geo_id": "COUNTY_06037", "state_fips": "06", "county_fips": "06037",
        "variable_id": source.key_variables[0], "value": 42.0, "reported_value": 42.0,
        "unit": "persons", "native_frequency": source.native_frequency, "final_frequency": "annual",
        "provider": source.provider, "source_id": SID, "source_vintage": "2026-10-01",
        "retrieved_at": "2026-10-01T12:00:00+00:00", "source_filename": f"{SID}_test.json",
        "checksum_sha256": "a" * 64, "transformation_id": "acs_5year_api_summary_v1",
        "is_imputed": False, "is_interpolated": False, "is_seasonally_adjusted": False,
        "quality_flag": "2020-2024_5year_estimate",
    }]), clean_path)
    # Harmonized facts can store reported_value as a string even for numeric sources.
    clean.assign(reported_value=clean.reported_value.astype(str)).to_parquet(tmp_path / FACT, index=False)
    with duckdb.connect(str(database)) as con:
        for schema in ("metadata", "raw", "clean", "analytics"):
            con.execute(f"CREATE SCHEMA {schema}")
        con.execute("CREATE TABLE metadata.transformation_publication AS SELECT ? AS source_run_id", [RUN])
        con.execute(f"CREATE TABLE clean.{SID} AS SELECT * FROM read_parquet(?)", [str(clean_path)])
        con.execute("CREATE TABLE analytics.fact_housing_observation AS SELECT * FROM read_parquet(?)",
                    [str(tmp_path / FACT)])
        con.execute(f"""
            CREATE TABLE raw.file_manifest AS
            SELECT DISTINCT source_id, source_vintage AS data_vintage, retrieved_at, source_filename,
                   checksum_sha256, 'retained_from_accepted_database' AS ingestion_status
            FROM clean.{SID}
        """)
    signature = _clean_signature(tmp_path, SID)
    status = {
        "refresh_run_id": RUN, "source_id": SID, "refresh_status": "automatic_refresh_failed",
        "is_blocking": True, "action_required": "Census API key required.", "archive_verified": False,
        "clean_refresh_status": "failed_retained_previous",
        **_signature_fields("prior", signature), **_signature_fields("refreshed", signature),
    }
    pd.DataFrame([status], columns=REFRESH_STATUS_COLUMNS).to_csv(tmp_path / REPORT, index=False)
    failures = pd.DataFrame([{
        "source_id": SID, "active_status": "Active", "completeness_status": "FAIL", "issue": ISSUES,
    }])
    return config, failures


def assert_blocked(config, failures):
    errors, warnings = check_raw_inventory(config, failures)
    assert errors.source_id.tolist() == failures.source_id.tolist()
    assert warnings.empty


def test_verified_retention_warns_without_claiming_raw_files_exist(retained):
    config, failures = retained
    errors, warnings = check_raw_inventory(config, failures)
    assert errors.empty
    assert warnings.source_id.tolist() == [SID]
    assert not (config.root / "metadata/raw_file_manifest.csv").exists()


@pytest.mark.parametrize("sql", [
    "DELETE FROM raw.file_manifest",
    "INSERT INTO raw.file_manifest SELECT * FROM raw.file_manifest",
    "UPDATE raw.file_manifest SET checksum_sha256 = repeat('b', 64)",
    "UPDATE raw.file_manifest SET data_vintage = '2025-10-01'",
    "UPDATE raw.file_manifest SET ingestion_status = 'downloaded'",
    "UPDATE metadata.transformation_publication SET source_run_id = 'different_run'",
    f"UPDATE clean.{SID} SET value = 43",
    "UPDATE analytics.fact_housing_observation SET value = 43",
])
def test_missing_or_mismatched_database_evidence_blocks(retained, sql):
    config, failures = retained
    with duckdb.connect(str(config.root / config.pipeline["database_path"])) as con:
        con.execute(sql)
    assert_blocked(config, failures)


@pytest.mark.parametrize("path", [f"data/clean/{SID}.parquet", FACT])
def test_changed_disk_value_with_same_dates_and_counts_blocks(retained, path):
    config, failures = retained
    frame = pd.read_parquet(config.root / path)
    frame["value"] += 1
    frame.to_parquet(config.root / path, index=False)
    assert_blocked(config, failures)


@pytest.mark.parametrize("change", [
    {"refresh_run_id": "fake_run"},
    {"clean_refresh_status": "accepted_data_unavailable"},
    {"clean_refresh_status": "verified_no_endpoint_regression"},
    {"refreshed_clean_path": "data/clean/other.parquet"},
    {"refreshed_clean_row_count": "2"},
    {"refreshed_clean_latest_observation": "2025-12-31T00:00:00"},
    {"latest_raw_path": "data/raw/census_acs/missing.json"},
])
def test_unverified_or_conflicting_source_status_blocks(retained, change):
    config, failures = retained
    report = config.root / REPORT
    status = pd.read_csv(report, dtype=str, keep_default_na=False)
    status.assign(**change).to_csv(report, index=False)
    assert_blocked(config, failures)


def test_missing_refresh_report_blocks(retained):
    config, failures = retained
    (config.root / REPORT).unlink()
    assert_blocked(config, failures)


def test_source_with_unrelated_structural_failure_still_blocks(retained):
    config, failures = retained
    assert_blocked(config, failures.assign(issue=ISSUES + "|registry_present"))


def test_unapproved_source_does_not_inherit_another_sources_exemption(retained):
    config, failures = retained
    failures = pd.concat([failures, failures.assign(source_id="redfin_zip_monthly")], ignore_index=True)
    errors, warnings = check_raw_inventory(config, failures)
    assert errors.source_id.tolist() == ["redfin_zip_monthly"]
    assert warnings.source_id.tolist() == [SID]


def test_unapproved_source_with_complete_evidence_still_blocks(retained):
    config, failures = retained
    pipeline = {**config.pipeline, "retained_observation_sources": ["cdc_wonder_natality_county"]}
    assert_blocked(replace(config, pipeline=pipeline), failures)


def test_during_refresh_compare_candidate_to_accepted_database(retained, monkeypatch):
    config, failures = retained
    live = config.root / config.pipeline["database_path"]
    candidate = copyfile(live, config.root / "candidate.duckdb")
    pipeline = {**config.pipeline, "database_path": str(candidate), "_accepted_database_path": str(live)}
    config = replace(config, pipeline=pipeline)
    monkeypatch.setattr("src.validation.retained_sources.current_run_id", lambda root: RUN)
    errors, warnings = check_raw_inventory(config, failures)
    assert errors.empty
    assert warnings.source_id.tolist() == [SID]

    # The candidate still agrees with both Parquets, but differs from accepted data.
    with duckdb.connect(str(live)) as con:
        con.execute(f"UPDATE clean.{SID} SET value = 99")
        con.execute("UPDATE analytics.fact_housing_observation SET value = 99")
    assert_blocked(config, failures)


def test_integrated_finance_qa_and_revalidation_keep_general_source_evidence(retained, monkeypatch):
    config, failures = retained
    live = config.root / config.pipeline["database_path"]
    candidate = copyfile(live, config.root / "candidate.duckdb")
    working = replace(config, pipeline={
        **config.pipeline, "database_path": str(candidate), "_accepted_database_path": str(live),
    })
    monkeypatch.setattr("src.validation.retained_sources.current_run_id", lambda root: "integrated_refresh_001")
    errors, warnings = check_raw_inventory(working, failures)
    assert errors.empty and warnings.source_id.tolist() == [SID]
    with duckdb.connect(str(live)) as con:
        con.execute("UPDATE metadata.transformation_publication SET source_run_id = 'other_source_attempt'")
    assert_blocked(working, failures)
    monkeypatch.setattr("src.validation.retained_sources.current_run_id", lambda root: None)
    errors, warnings = check_raw_inventory(working, failures)
    assert errors.empty and warnings.source_id.tolist() == [SID]
