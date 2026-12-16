"""Verify a fixed CDC edition from accepted database tables without a local export."""

from dataclasses import replace

import duckdb
import pandas as pd
import pytest

from src.cleaning.common import finalize
from src.common.config import load_config
from src.ingestion.discover import discover_sources
from src.refresh_sources import AcceptedSourceUnavailable, refresh_sources_independently
from src.system_refresh import _show_source_report
from src.validation.local_editions import GROUP, HUD, REASONS, use_local, verify_local_edition


SID = "cdc_wonder_ucd_2018_2024_county"
CLEAN = f"clean.{SID}"
FACT = "analytics.fact_housing_observation"
INVALID = (ValueError, OSError, duckdb.Error)


@pytest.fixture(scope="module")
def project():
    return load_config()


@pytest.fixture
def edition(tmp_path, project):
    config = replace(project, root=tmp_path)
    source, = config.selected_sources(SID)
    database = tmp_path / config.pipeline["database_path"]
    database.parent.mkdir(parents=True)
    path = tmp_path / f"data/clean/{SID}.parquet"
    frame = finalize(pd.DataFrame([{
        "observation_date": f"{year}-12-31", "source_observation_date": f"{year}-12-31",
        "period_start": f"{year}-01-01", "period_end": f"{year}-12-31",
        "geo_id": "COUNTY_06037", "state_fips": "06", "county_fips": "06037",
        "variable_id": "cdc_wonder_deaths_annual", "value": year, "reported_value": year,
        "unit": "deaths", "provider": source.provider, "source_id": SID,
        "native_frequency": "annual", "final_frequency": "annual",
        "source_vintage": "2024", "retrieved_at": "2026-07-10T22:09:39+00:00",
        "source_filename": f"{SID}_test.csv", "checksum_sha256": "a" * 64,
        "provider_last_updated": "2024", "transformation_id": "cdc_wonder_ucd_year_county_v1",
        "is_imputed": False, "is_interpolated": False, "is_seasonally_adjusted": False,
        "quality_flag": "annual_county_deaths",
    } for year in range(2018, 2025)]), path)
    with duckdb.connect(str(database)) as con:
        for schema in ("raw", "clean", "analytics"):
            con.execute(f"CREATE SCHEMA {schema}")
        con.execute(f"CREATE TABLE {CLEAN} AS SELECT * FROM read_parquet(?)", [str(path)])
        # The combined fact can store reported values as text.
        con.execute(f"""CREATE TABLE {FACT} AS
            SELECT * REPLACE (reported_value::VARCHAR AS reported_value) FROM {CLEAN}""")
        con.execute(f"""CREATE TABLE raw.file_manifest AS
            SELECT DISTINCT source_id, source_vintage AS data_vintage, retrieved_at,
                source_filename, checksum_sha256, 'retained_from_accepted_database' AS ingestion_status
            FROM {CLEAN}""")
    return config, source, database, path, frame


def test_verified_local_edition_keeps_files_unchanged(edition):
    config, source, _, path, _ = edition
    before = path.read_bytes()
    verify_local_edition(config, source)
    assert path.read_bytes() == before
    assert not (config.root / "data/raw").exists()
    assert not (config.root / "metadata/raw_file_manifest.csv").exists()


def test_missing_clean_restored_only_when_requested(edition):
    config, source, _, path, expected = edition
    path.unlink()
    with pytest.raises(FileNotFoundError):
        verify_local_edition(config, source)
    assert not path.exists()
    verify_local_edition(config, source, restore_missing=True)
    pd.testing.assert_frame_equal(pd.read_parquet(path), expected, check_dtype=False)
    assert not (config.root / "data/raw").exists()


@pytest.mark.parametrize("change", [
    f"UPDATE {CLEAN} SET value = value + 1",
    f"UPDATE {FACT} SET value = value + 1",
    f"UPDATE {FACT} SET reported_value = 'unavailable'",
    f"UPDATE {FACT} SET source_filename = 'different.csv'",
    "DELETE FROM raw.file_manifest",
    "INSERT INTO raw.file_manifest SELECT * FROM raw.file_manifest",
    "UPDATE raw.file_manifest SET checksum_sha256 = repeat('b', 64)",
    "UPDATE raw.file_manifest SET data_vintage = '2023'",
])
def test_inconsistent_database_never_restores_missing_clean(edition, change):
    config, source, database, path, _ = edition
    path.unlink()
    with duckdb.connect(str(database)) as con:
        con.execute(change)
    with pytest.raises(INVALID):
        verify_local_edition(config, source, restore_missing=True)
    assert not path.exists()


def test_restore_does_not_overwrite_a_conflicting_clean_file(edition):
    config, source, _, path, frame = edition
    frame.assign(value=frame.value + 1).to_parquet(path, index=False)
    before = path.read_bytes()
    with pytest.raises(INVALID):
        verify_local_edition(config, source, restore_missing=True)
    assert path.read_bytes() == before


def test_hud_inventory_required_before_publishing_a_restored_file(edition):
    config, _, database, _, _ = edition
    source, = config.selected_sources(HUD)
    with duckdb.connect(str(database)) as con:
        con.execute(f"CREATE TABLE clean.{HUD} AS SELECT * REPLACE (? AS source_id) FROM {CLEAN}", [HUD])
        con.execute(f"UPDATE {FACT} SET source_id=?", [HUD])
    with pytest.raises(ValueError, match="HUD-USPS retained evidence"):
        verify_local_edition(config, source, restore_missing=True)
    assert not list((config.root / "data/clean").glob(f"*{HUD}*"))


@pytest.mark.parametrize("change", [
    "DELETE FROM {table} WHERE year(observation_date) = 2021",
    "UPDATE {table} SET geo_id='COUNTY_06059', county_fips='06059'",
    "UPDATE {table} SET variable_id='cdc_wonder_live_births_annual'",
    "UPDATE {table} SET value=NULL WHERE year(observation_date) = 2021",
])
def test_matching_copies_must_still_cover_the_configured_edition(edition, change):
    config, source, database, path, _ = edition
    with duckdb.connect(str(database)) as con:
        for table in (CLEAN, FACT):
            con.execute(change.format(table=table))
        con.execute(f"COPY {CLEAN} TO ? (FORMAT PARQUET)", [str(path)])
    with pytest.raises(INVALID):
        verify_local_edition(config, source)


def _only(config, *sources):
    return replace(config, sources=sources, pipeline={
        **config.pipeline, "source_groups": {GROUP: [s.source_id for s in sources]},
    })


def test_regular_refresh_needs_no_credentials_for_the_five_editions(project, monkeypatch):
    monkeypatch.delenv("HUDUSER_API_TOKEN", raising=False)
    selected = project.selected_sources(GROUP)
    assert len(selected) == 5
    assert {s.source_id for s in project.selected_sources() if use_local(project, s.source_id, None)} == set(REASONS)
    assert not any(use_local(project, s.source_id, s.source_id) for s in selected)
    monkeypatch.setenv("HUDUSER_API_TOKEN", "test-only")
    assert not use_local(project, HUD, None)
    assert use_local(project, HUD, GROUP)


@pytest.mark.parametrize("select", [None, GROUP])
def test_no_network_or_manual_action_when_stored_edition_matches(edition, monkeypatch, capsys, select):
    config, source, _, path, _ = edition
    config = _only(config, source)
    (config.root / "metadata").mkdir()
    path.unlink()
    def unexpected(*args, **kwargs):
        pytest.fail("No network or acquisition is allowed for stored editions")
    monkeypatch.setattr("src.ingestion.discover.requests.head", unexpected)
    monkeypatch.setattr("src.refresh_sources.refresh_latest_sources", unexpected)
    assert discover_sources(config, source_filter=select).discovery_status.tolist() == ["local_edition"]
    summary = refresh_sources_independently(config, source_filter=select)
    assert summary.local_ids == (SID,)
    assert not summary.action_ids and not summary.failed_ids and not summary.accepted_ids
    assert path.is_file()
    row = summary.report.iloc[0]
    assert not row.archive_verified and not row.is_blocking and "Restored" in row.clean_refresh_detail
    assert row.clean_refresh_status == "verified_local_edition"
    assert _show_source_report(config.root) == 0
    out = capsys.readouterr().out
    assert "local editions verified" in out and "No newer provider releases checked" in out
    assert f"{SID} through 2024-12-31" in out and "1 of 1 verified" not in out


def test_bad_export_blocks_instead_of_being_reported_as_current(edition):
    config, source, _, _, frame = edition
    archive = config.root / "data/raw" / source.raw_subdir / frame.source_filename.iloc[0]
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"corruption")
    with pytest.raises(AcceptedSourceUnavailable, match=SID):
        refresh_sources_independently(_only(config, source))
    row = pd.read_csv(config.root / "metadata/source_refresh_status.csv").iloc[0]
    assert row.refresh_status == "local_verification_failed"
    assert row.is_blocking and "checksum" in row.action_required


def test_filtered_rebuild_records_unselected_acs_without_a_provider_claim(edition, capsys):
    config, source, _, _, _ = edition
    acs, = config.selected_sources("census_acs_5year_b05002")
    config = replace(_only(config, source), sources=(source, acs))
    pd.DataFrame({"observation_date": [pd.Timestamp("2024-12-31")]}).to_parquet(
        config.root / f"data/clean/{acs.source_id}.parquet", index=False,
    )
    result = refresh_sources_independently(config, source_filter=GROUP)
    assert result.report.set_index("source_id").at[acs.source_id, "clean_refresh_status"] == "retained_outside_selection"
    assert _show_source_report(config.root) == 0
    out = capsys.readouterr().out
    assert "unselected ACS tables retained" in out and "ACS five-year tables:" not in out
