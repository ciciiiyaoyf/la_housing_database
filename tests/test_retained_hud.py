"""Exercise HUD retention with the tracked inventory and in-memory provenance only."""
from pathlib import Path
import shutil

import duckdb
import pandas as pd
import pytest

from src.cleaning.hud_usps import HUD_USPS_VARIABLE_IDS
from src.common.config import ProjectConfig, SourceConfig
from src.database.build import HUD_USPS_SOURCE_ID
from src.validation.retained_hud import verify_retained_hud


@pytest.fixture
def retained(tmp_path):
    source = SourceConfig(HUD_USPS_SOURCE_ID, "test", "test", "", "", "quarterly", (), "json")
    config = ProjectConfig(tmp_path, "", (source,), {}, (), (), "")
    manifest = Path("metadata/hud_usps_source_manifest.csv")
    (tmp_path / "metadata").mkdir()
    shutil.copyfile(Path(__file__).resolve().parents[1] / manifest, tmp_path / manifest)
    inventory = pd.read_csv(tmp_path / manifest, dtype=str)
    with duckdb.connect(":memory:") as con:
        con.execute("CREATE SCHEMA clean")
        con.register("inventory", inventory)
        con.execute(f"""
            CREATE TABLE clean.{HUD_USPS_SOURCE_ID} AS
            SELECT last_day(strptime(left(archive_period,4) || '-' ||
                       (right(archive_period,1)::INT * 3)::VARCHAR, '%Y-%m')) AS observation_date,
                   source_id, provider_vintage AS source_vintage, retrieved_at, source_filename,
                   checksum_sha256, unnest(?) AS variable_id
            FROM inventory WHERE artifact_role = 'ncwm_standardized_2020'
        """, [list(HUD_USPS_VARIABLE_IDS)])
        clean = tmp_path / f"data/clean/{HUD_USPS_SOURCE_ID}.parquet"
        clean.parent.mkdir(parents=True)
        con.execute(f"COPY clean.{HUD_USPS_SOURCE_ID} TO ? (FORMAT PARQUET)", [str(clean)])
        yield con, config, inventory


def test_all_native_vintages_without_archives_or_detail(retained):
    con, config, _ = retained
    verify_retained_hud(con, config)
    assert not (config.root / "data/restricted").exists()


@pytest.mark.parametrize("change", [
    "DELETE FROM {} WHERE source_vintage='2026Q1'",
    "DELETE FROM {} WHERE variable_id='usps_residential_no_stat_rate'",
    "UPDATE {} SET source_vintage='2026-08-03' WHERE source_vintage='2026Q1'",
    "UPDATE {} SET observation_date=DATE '2026-03-30' WHERE source_vintage='2026Q1'",
    "UPDATE {} SET checksum_sha256=repeat('0',64) WHERE source_vintage='2026Q1'",
    "UPDATE {} SET retrieved_at=NULL WHERE source_vintage='2026Q1'",
    "UPDATE {} SET source_filename='wrong' WHERE source_vintage='2026Q1'",
    "UPDATE {} SET source_id='wrong' WHERE source_vintage='2026Q1'",
])
def test_missing_or_mismatched_native_evidence_fails(retained, change):
    con, config, _ = retained
    con.execute(change.format(f"clean.{HUD_USPS_SOURCE_ID}"))
    with pytest.raises(ValueError, match="official inventory"):
        verify_retained_hud(con, config)


def test_missing_crosswalk_inventory_fails(retained):
    con, config, inventory = retained
    inventory.loc[inventory.artifact_role.ne("tract_zip_crosswalk")].to_csv(
        config.root / "metadata/hud_usps_source_manifest.csv", index=False)
    with pytest.raises(ValueError, match="source inventory"):
        verify_retained_hud(con, config)


def test_incomplete_or_corrupt_local_archive_fails(retained):
    con, config, inventory = retained
    # Keep deliberately invalid archive fixtures below Windows' path limit.
    inventory["source_filename"] = [f"{index}.test" for index in inventory.index]
    inventory["relative_path"] = "data/restricted/hud_usps/raw/" + inventory.source_filename
    inventory.to_csv(config.root / "metadata/hud_usps_source_manifest.csv", index=False)
    paths = [config.root / name for name in inventory.relative_path]
    paths[0].parent.mkdir(parents=True)
    paths[0].touch()
    with pytest.raises(ValueError, match="Incomplete local"):
        verify_retained_hud(con, config)
    for path in paths[1:]:
        path.touch()
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_retained_hud(con, config)


def test_partial_stored_detail_fails(retained):
    con, config, _ = retained
    con.execute("CREATE TABLE clean.hud_usps_ca_county_quarterly AS SELECT 1")
    with pytest.raises(ValueError, match="all three"):
        verify_retained_hud(con, config)
