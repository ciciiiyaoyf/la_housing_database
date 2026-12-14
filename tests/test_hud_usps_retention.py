"""A public refresh can preserve accepted HUD detail inside the candidate only."""
from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from src.cleaning.hud_usps import VARIABLE_SPECS
from src.common.config import ProjectConfig, SourceConfig
from src.database.build import (
    HUD_USPS_RESTRICTED_CLEAN_TABLES,
    HUD_USPS_SOURCE_ID,
    _register_clean_parquet_tables,
    _reset_schemas_preserving_transformation_audit,
    build_database,
    retained_hud_usps_tables,
)


DETAILS = {
    "hud_usps_ca_county_quarterly": ("county_fips", "06037", "COUNTY_06037"),
    "hud_usps_la_tract_2020_quarterly": ("tract_geoid", "06037000001", "TRACT_06037000001"),
    "hud_usps_la_postal_zip_county_part_quarterly": ("zip_code", "90001", "ZIPCOUNTYPART_06037_90001"),
}


@pytest.fixture
def project(tmp_path):
    source = SourceConfig(HUD_USPS_SOURCE_ID, "test", "test", "", "", "quarterly", (), "json")
    config = ProjectConfig(tmp_path, "", (source,), {"database_path": "candidate.duckdb"}, (), (), "")
    clean = tmp_path / "data" / "clean" / f"{HUD_USPS_SOURCE_ID}.parquet"
    clean.parent.mkdir(parents=True)
    with duckdb.connect(str(tmp_path / "candidate.duckdb")) as con:
        con.execute("CREATE SCHEMA clean")
        con.execute("CREATE TABLE clean.obsolete AS SELECT 1 AS id")
        con.execute(f"""
            CREATE TABLE clean.{HUD_USPS_SOURCE_ID} (
                geo_id VARCHAR, observation_date DATE, variable_id VARCHAR, value DOUBLE,
                source_vintage VARCHAR, source_filename VARCHAR, checksum_sha256 VARCHAR,
                retrieved_at VARCHAR, source_id VARCHAR
            )
        """)
        measures = {column: i if i else None for i, column in enumerate(VARIABLE_SPECS)}
        fields = ", ".join(f'?::DOUBLE AS "{name}"' for name in measures)
        for table, (key, code, geo_id) in DETAILS.items():
            con.execute(f"""
                CREATE TABLE clean.{table} AS
                SELECT ? AS {key}, DATE '2026-03-31' AS quarter_end,
                       'test' AS source_vintage, 'test.json' AS source_filename,
                       'hash' AS source_checksum_sha256, 'time' AS source_retrieved_at,
                       {fields}
            """, [code, *measures.values()])
            con.executemany(f"""
                INSERT INTO clean.{HUD_USPS_SOURCE_ID} VALUES
                (?, DATE '2026-03-31', ?, ?, 'test', 'test.json', 'hash', 'time', ?)
            """, [(geo_id, VARIABLE_SPECS[col][0], value, HUD_USPS_SOURCE_ID)
                  for col, value in measures.items()])
        con.execute(f"COPY (SELECT * FROM clean.{HUD_USPS_SOURCE_ID} ORDER BY geo_id DESC) "
                    "TO ? (FORMAT PARQUET)", [str(clean)])
    return config, clean


def test_retention_keeps_detail_local_and_drops_stale_clean_tables(project):
    config, clean = project
    database = config.root / "candidate.duckdb"
    with duckdb.connect(str(database)) as con:
        expected = {t: con.execute(f"SELECT * FROM clean.{t}").fetchall() for t in DETAILS}
        names = retained_hud_usps_tables(con, config)
        assert set(names) == set(DETAILS)
        schema = (Path(__file__).parents[1] / "sql/create_schema.sql").read_text()
        _reset_schemas_preserving_transformation_audit(con, schema, retained_clean_tables=names)
        _register_clean_parquet_tables(con, [(HUD_USPS_SOURCE_ID, clean)])
    with duckdb.connect(str(database), read_only=True) as con:
        assert expected == {t: con.execute(f"SELECT * FROM clean.{t}").fetchall() for t in DETAILS}
        assert retained_hud_usps_tables(con, config) == names
        assert not con.execute("SELECT 1 FROM duckdb_tables() WHERE table_name='obsolete'").fetchone()
    assert not (config.root / "data/restricted").exists()


@pytest.mark.parametrize("detail", [True, False])
def test_inventory_distinguishes_retained_and_unavailable_detail(project, monkeypatch, detail):
    from scripts import repair_workspace as recovery

    config, clean = project
    if not detail:
        with duckdb.connect(str(config.root / "candidate.duckdb")) as con:
            for table in DETAILS:
                con.execute(f"DROP TABLE clean.{table}")
    monkeypatch.setattr(recovery, "products", lambda _: {
        clean.relative_to(config.root).as_posix(): f"clean.{HUD_USPS_SOURCE_ID}"})
    paths = [recovery.HUD_DIRECTORY + name for name in HUD_USPS_RESTRICTED_CLEAN_TABLES.values()]
    monkeypatch.setattr(recovery, "supporting_inputs", lambda _: paths)
    report = recovery.run(config, apply=True)
    assert report["error_count"] == 0 and len(report["issues"]) == 3
    expected = "retained_in_database" if detail else "detail_unavailable"
    assert all(row["status"] == expected and row["severity"] == "warning" for row in report["issues"])
    assert not (config.root / "data/restricted").exists()


@pytest.mark.parametrize(("sql", "error"), [
    ("DROP TABLE clean.hud_usps_ca_county_quarterly", "requires all three"),
    ("DROP TABLE clean.hud_usps_ncwm_quarterly", "requires all three"),
    ("DELETE FROM clean.hud_usps_la_tract_2020_quarterly", "empty"),
    ("UPDATE clean.hud_usps_ca_county_quarterly SET source_vintage = 'different'", "do not match"),
    ("UPDATE clean.hud_usps_la_postal_zip_county_part_quarterly SET total_residential_addresses=0",
     "do not match"),
    ("UPDATE clean.hud_usps_ncwm_quarterly SET retrieved_at='changed'", "Parquet differs"),
])
def test_failed_preflight_precedes_schema_reset(project, sql, error):
    config, _ = project
    database = config.root / "candidate.duckdb"
    with duckdb.connect(str(database)) as con:
        con.execute(sql)
    with pytest.raises(ValueError, match=error):
        build_database(config)
    with duckdb.connect(str(database)) as con:
        assert con.execute("SELECT id FROM clean.obsolete").fetchone() == (1,)


def test_only_complete_file_set_can_replace_or_supersede_retention(project):
    config, clean = project
    folder = config.root / "data/restricted/hud_usps/active"
    folder.mkdir(parents=True)
    with duckdb.connect(str(config.root / "candidate.duckdb")) as con:
        clean.unlink()
        with pytest.raises(FileNotFoundError, match="clean observations"):
            retained_hud_usps_tables(con, config)
        con.execute(f"COPY clean.{HUD_USPS_SOURCE_ID} TO ? (FORMAT PARQUET)", [str(clean)])
        paths = [folder / f for f in HUD_USPS_RESTRICTED_CLEAN_TABLES.values()]
        paths[0].touch()
        with pytest.raises(FileNotFoundError, match="incomplete"):
            retained_hud_usps_tables(con, config)
        for path in paths[1:]:
            path.touch()
        assert retained_hud_usps_tables(con, config) == ()
