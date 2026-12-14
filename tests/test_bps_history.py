"""Verified retention is limited to pinned content already in the accepted database."""

import hashlib
from types import SimpleNamespace
from dataclasses import replace

import duckdb
import pandas as pd
import pytest
import requests

from src.cleaning.bps_history import county_month_observations_sha256, load_accepted_county_month
from src.cleaning.common import OBSERVATION_COLUMNS
from src.common.config import load_config
from src.common.io import ensure_directories, source_archive_paths, latest_manifest_rows
from src.common.refresh_summary import source_issue_lines
from src.ingestion import bps_archive
from src.refresh_sources import refresh_sources_independently


PERIOD = "2015-04"
SOURCE = "census_bps_county"


@pytest.fixture
def accepted(tmp_path):
    rows = []
    for variable, count in (("permits_1_unit", 5), ("permits_2_to_4_units", 4),
                            ("permits_5_plus_units", 15), ("permits_total", 24)):
        rows.append(dict(
            observation_date=pd.Timestamp("2015-04-30"), source_observation_date=pd.Timestamp("2015-04-01"),
            period_start=pd.Timestamp("2015-04-01"), period_end=pd.Timestamp("2015-04-30"),
            geo_id="COUNTY_06037", state_fips="06", county_fips="06037",
            variable_id=variable, value=count, reported_value=count, unit="units",
            provider="U.S. Census Bureau", native_frequency="monthly", final_frequency="monthly",
            source_id=SOURCE, source_vintage="2020-01-01", retrieved_at="2020-01-01T01:00:00Z",
            source_filename="county_201504.txt", checksum_sha256="a" * 64, provider_last_updated=None,
            transformation_id="test_transform", is_imputed=False, is_interpolated=False,
            is_seasonally_adjusted=False, quality_flag="bps_pre_2022_sample_tally",
        ))
    original = pd.DataFrame(rows, columns=OBSERVATION_COLUMNS)
    original["provider_last_updated"] = original["provider_last_updated"].astype("string")
    pin = dict(checksum_sha256="a" * 64, observations_sha256=county_month_observations_sha256(original))
    db = tmp_path / "test.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE SCHEMA clean; CREATE SCHEMA analytics; CREATE SCHEMA raw")
        con.execute("CREATE TABLE clean.census_bps_county AS SELECT * FROM original")
        con.execute("""
            CREATE TABLE analytics.fact_housing_observation AS
            SELECT * REPLACE (value::DOUBLE AS value, reported_value::DOUBLE::VARCHAR AS reported_value)
            FROM original ORDER BY variable_id DESC
        """)
        con.execute("""
            CREATE TABLE raw.file_manifest AS SELECT DISTINCT source_id, source_vintage AS data_vintage,
                retrieved_at, source_filename, checksum_sha256, '2015-04' archive_period,
                'retained_from_accepted_database' ingestion_status FROM original
        """)
    config = SimpleNamespace(root=tmp_path, pipeline=dict(
        database_path=db.name, census_bps=dict(retained_county_months={PERIOD: pin})
    ))
    return config, db, original, pin


def test_retention_preserves_clean_rows_and_database(accepted):
    config, db, original, _ = accepted
    with duckdb.connect(str(db)) as con:
        con.execute("INSERT INTO raw.file_manifest SELECT * REPLACE ('other.txt' AS source_filename) "
                    "FROM raw.file_manifest")
    before = hashlib.sha256(db.read_bytes()).digest()
    frame = load_accepted_county_month(config, PERIOD)
    pd.testing.assert_frame_equal(frame, original, check_dtype=False, check_exact=True)
    assert before == hashlib.sha256(db.read_bytes()).digest()
    assert not (config.root / "data").exists()


@pytest.mark.parametrize("mutation", [
    "DELETE FROM clean.census_bps_county WHERE variable_id='permits_total'",
    "INSERT INTO analytics.fact_housing_observation SELECT * FROM analytics.fact_housing_observation LIMIT 1",
    "UPDATE analytics.fact_housing_observation SET reported_value='5.000000000000000001'",
    "UPDATE analytics.fact_housing_observation SET is_imputed=true",
    "UPDATE clean.census_bps_county SET unit='other'",
    "UPDATE clean.census_bps_county SET county_fips='06001'",
    "UPDATE clean.census_bps_county SET retrieved_at='2021-01-01T00:00:00Z'",
    "UPDATE clean.census_bps_county SET period_start='2015-03-01'",
    "UPDATE clean.census_bps_county SET value=value+1; "
    "UPDATE analytics.fact_housing_observation SET value=value+1",
    "UPDATE raw.file_manifest SET data_vintage='2017-01-01'",
    "UPDATE raw.file_manifest SET checksum_sha256=repeat('b',64)",
    "UPDATE raw.file_manifest SET archive_period='2015-05'",
    "UPDATE raw.file_manifest SET ingestion_status='rejected_response'",
    "INSERT INTO raw.file_manifest SELECT * FROM raw.file_manifest",
    "DROP TABLE raw.file_manifest",
    "ALTER TABLE clean.census_bps_county DROP COLUMN quality_flag",
])
def test_missing_changed_or_ambiguous_evidence_is_rejected(accepted, mutation):
    config, db, *_ = accepted
    with duckdb.connect(str(db)) as con:
        con.execute(mutation)
    with pytest.raises(ValueError):
        load_accepted_county_month(config, PERIOD)


def test_missing_database_and_unapproved_period_cannot_create_a_database(accepted):
    config, _, _, pin = accepted
    with pytest.raises(ValueError, match="not configured"):
        load_accepted_county_month(config, "2015-05")
    pin["checksum_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="mismatch"):
        load_accepted_county_month(config, PERIOD)
    config.pipeline["database_path"] = "absent.duckdb"
    with pytest.raises(ValueError, match="missing"):
        load_accepted_county_month(config, PERIOD)
    assert not (config.root / "absent.duckdb").exists()


@pytest.mark.parametrize("case", ["verified", "missing_identity", "bad_may", "filtered"])
def test_rejected_month_in_refresh(accepted, monkeypatch, case):
    fixture, db, original, _ = accepted
    default = load_config()
    cfg = replace(default, root=fixture.root, sources=default.selected_sources(SOURCE),
                  pipeline={**fixture.pipeline, "download_chunk_bytes": 128})
    cfg.pipeline["census_bps"].update(archive_start_date="2015-04-01", download_workers=1)
    ensure_directories(cfg.root)
    path = cfg.root / "data/clean/census_bps_county.parquet"
    original.to_parquet(path, index=False)
    before = path.read_bytes()
    if case == "missing_identity":
        with duckdb.connect(str(db)) as con:
            con.execute("DELETE FROM raw.file_manifest")

    def get(url, **kwargs):
        response = requests.Response()
        response._content_consumed = True
        response.status_code = 200
        if url.endswith("co1504c.txt"):
            response._content = b"<html><title>Request Rejected</title></html>"
        else:
            assert url.endswith("co1505c.txt")
            month = "201504" if case == "bad_may" else "201505"
            row = [month, "06", "037", "4", "9", "Los Angeles"] + ["1"] * 24
            response._content = ("Survey,FIPS\nDate,State\n" + ",".join(row) + "\n").encode()
        return response

    monkeypatch.setattr(bps_archive, "_latest_published_period", lambda _: pd.Period("2015-05"))
    monkeypatch.setattr(bps_archive._session(), "get", get)
    session = bps_archive._session()
    monkeypatch.setattr(bps_archive, "_session", lambda: session)
    summary = refresh_sources_independently(cfg, source_filter=SOURCE if case == "filtered" else None)
    assert summary.action_ids == (SOURCE,)
    downloads = pd.read_csv(cfg.root / "output/coverage/bps_archive_download.csv")
    assert downloads.download_status.tolist() == ["rejected_response", "downloaded"]
    assert "Request Rejected" in downloads.detail.iloc[0]
    if case != "verified":
        assert summary.failed_ids == (SOURCE,)
        assert path.read_bytes() == before
        return
    assert not summary.failed_ids
    assert summary.report.clean_refresh_status.item() == "partial_update_retained_history"
    line, = source_issue_lines(summary.report, report_only=True)
    assert "Partial update" in line and "2015-04" in line and "2015-05-31" in line
    result = pd.read_parquet(path)
    assert len(result) == 8
    assert set(result.loc[result.observation_date.dt.month == 4, "source_filename"]) == {"county_201504.txt"}
    report = pd.read_csv(cfg.root / "output/coverage/bps_archive_period_report.csv")
    assert report.load_status.tolist() == ["retained_from_accepted_database", "loaded"]
    log = pd.read_csv(cfg.root / "metadata/transformation_log.csv")
    retained = log.loc[log.transformation_id.eq("bps_county_retain_verified_history_v1")]
    assert retained.checksum_sha256.item() == "a" * 64 and retained.output_rows.item() == 4


def test_rejection_does_not_supersede_verified_archive(tmp_path):
    ensure_directories(tmp_path)
    rows = []
    for day, status in [(1, "downloaded"), (2, "rejected_response")]:
        path = tmp_path / f"file{day}.txt"
        path.write_bytes(b"Survey,FIPS\nDate,State\n" if day == 1 else b"<html>Rejected</html>")
        rows.append(dict(source_id=SOURCE, relative_path=path.name, archive_period=PERIOD,
                         download_url="https://www2.census.gov/econ/bps/County/co1504c.txt",
                         retrieved_at=f"2026-01-0{day}", checksum_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                         ingestion_status=status))
    pd.DataFrame(rows).to_csv(tmp_path / "metadata/raw_file_manifest.csv", index=False)
    assert latest_manifest_rows(tmp_path).relative_path.item() == "file1.txt"
    assert source_archive_paths(tmp_path, SOURCE)[0][0].name == "file1.txt"
    assert bps_archive._existing_archive_files(SimpleNamespace(root=tmp_path), SOURCE).relative_path.item() == "file1.txt"
