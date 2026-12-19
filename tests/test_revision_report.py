"""Refresh revision reporting across accepted snapshots, including legacy IRS history."""
import csv
import json

import duckdb
import pytest

from src.reporting.revisions import _period_checks, build_revision_report, show_revision_report


def _read(path):
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _db(path, rows, name, *, irs=False, panel=None):
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA analytics")
        con.execute("""CREATE TABLE analytics.fact_housing_observation(
            source_id VARCHAR, variable_id VARCHAR, geo_id VARCHAR,
            observation_date DATE, value DOUBLE, unit VARCHAR, source_filename VARCHAR,
            source_vintage VARCHAR, retrieved_at VARCHAR, checksum_sha256 VARCHAR)""")
        con.executemany("""INSERT INTO analytics.fact_housing_observation
            VALUES ('feed','level',?,?,?,'units',?,'vintage','retrieved','hash')""",
            [(*r, name) for r in rows])
        if panel is not None:
            con.execute("CREATE TABLE analytics.zip_monthly_panel(date DATE,postal_zip VARCHAR,zori DOUBLE)")
            con.executemany("INSERT INTO analytics.zip_monthly_panel VALUES ('2026-01-31',?,?)", panel)
        if irs:
            con.execute("""INSERT INTO analytics.fact_housing_observation
                SELECT 'irs_soi_county_migration','irs_soi_' || role || '_migration_returns',
                    'COUNTY_06037',DATE '2024-12-31',amount,'returns',file,'vintage','retrieved','hash'
                FROM (VALUES ('in',10,?),('out',8,'2024_outflow_x.csv'),
                        ('net',2,'2024_outflow_x.csv')) f(role,amount,file)""",
                        ["2024_inflow_x.csv" if irs == "new" else "2024_outflow_x.csv"])
            if irs == "new":
                con.execute("""CREATE TABLE analytics.irs_migration_lineage AS
                    SELECT 'irs_soi_county_migration' AS source_id, 'irs_soi_net_migration_returns' AS variable_id,
                    'COUNTY_06037' AS geo_id, DATE '2024-12-31' AS observation_date, role AS migration_direction,
                    '2024_' || role || '_x.csv' AS source_filename, role AS checksum_sha256, amount AS input_value
                    FROM (VALUES ('inflow',10),('outflow',8)) f(role,amount)""")


def test_changes_by_key_and_units_and_largest_revision(tmp_path):
    old, new = tmp_path / "old.db", tmp_path / "new.db"
    def data(seq):
        return [(geo, "2026-01-31", amount) for geo, amount in seq]
    _db(old, data([("001", 8), ("002", 20), ("003", None), ("004", 3), ("005", 6),
                   ("006", 18), ("007", None)]), "older.csv", panel=[("001", 8), ("002", 20)])
    _db(new, data([("001", 1), ("002", 23), ("003", 3), ("004", None), ("006", 18),
                   ("008", 9), ("009", None)]) + [("001", "2026-02-28", 4)],
        "newer.csv", panel=[("001", 1), ("008", 9)])
    result = build_revision_report(old, new, tmp_path)
    out = tmp_path / "revisions"
    assert result["observations"] == dict(
        revised=2, backfilled=1, newly_missing=1, removed=1, historical_addition=1,
        new_observation=1, added_blank=1, removed_blank=1, lineage_corrected=0,
        unit_changed=0, affected_variables=1)
    largest, = _read(out / "largest_revisions.csv")
    assert largest["geo_id"] == "001"
    assert float(largest["difference"]) == -7
    assert largest["previous_files"] == "older.csv"
    assert largest["current_files"] == "newer.csv"
    assert len(_read(out / "observations.csv")) == 9
    summary, = _read(out / "variables.csv")
    assert summary["previous_rows"] == "7" and summary["current_rows"] == "8"
    product, = _read(out / "products.csv")
    assert product["added_rows"] == product["removed_rows"] == product["changed_cells"] == "1"
    assert product["changed_numeric_columns"] == "zori"


def test_legacy_irs_two_inputs_attribution_only_and_repeat(tmp_path):
    one, two, three = [tmp_path / f"{i}.db" for i in range(3)]
    for db, shape in [(one, "legacy"), (two, "new"), (three, "new")]:
        _db(db, [("010", "2026-01-31", 4)], db.name, irs=shape)
    result = build_revision_report(one, two, tmp_path)
    assert result["observations"]["lineage_corrected"] == 2
    assert result["observations"]["revised"] == 0
    details = _read(tmp_path / "revisions/observations.csv")
    assert len(details) == 2
    net, = [d for d in details if d["variable_id"].startswith("irs_soi_net_")]
    assert net["current_files"] == "2024_inflow_x.csv|2024_outflow_x.csv"
    again = tmp_path / "repeat"
    again.mkdir()
    result = build_revision_report(two, three, again)
    assert result["changed_products"] == []
    assert sum(result["observations"].values()) == 0
    assert not _read(again / "revisions/observations.csv")


def test_ambiguous_baseline_cannot_become_a_revision(tmp_path):
    old, new = tmp_path / "old.db", tmp_path / "new.db"
    row = ("001", "2026-01-31", 1)
    _db(old, [row, row], "older.csv")
    _db(new, [row], "newer.csv")
    with pytest.raises(ValueError, match="Ambiguous observation key"):
        build_revision_report(old, new, tmp_path)


def test_report_only_shows_matching_committed_run(tmp_path, capsys):
    run = "refresh_independent_20261219T033456987654Z"
    dest = tmp_path / "output/refresh" / run
    dest.mkdir(parents=True)
    old, new = tmp_path / "old.db", tmp_path / "new.db"
    _db(old, [("001", "2026-01-31", 2)], "older.csv")
    _db(new, [("001", "2026-01-31", 7)], "newer.csv")
    report = build_revision_report(old, new, dest)
    receipt = dest / "publication.json"
    for published, expected in [(False, False), (True, True)]:
        receipt.write_text(json.dumps({"published": published, "revisions": report}), encoding="utf-8")
        show_revision_report(tmp_path, run)
        assert ("1 numeric changes" in capsys.readouterr().out) == expected
    show_revision_report(tmp_path, "../" + run)
    assert not capsys.readouterr().out


@pytest.mark.parametrize("bounded, expected", [(False, "all_published_pairs"), (True, "selected_pairs")])
def test_period_report_keeps_only_accepted_sources_and_correct_request_scope(tmp_path, bounded, expected):
    source = tmp_path / "output/coverage"
    source.mkdir(parents=True)
    (source / "irs_soi_migration_download.csv").write_text(
        "archive_period,migration_direction,download_status\n"
        "2023-2024,inflow,downloaded\n2023-2024,outflow,downloaded\n", encoding="utf-8")
    (source / "bps_revision_checks.csv").write_text(
        "source_id,archive_period,revision_check,download_status\n"
        "census_bps_county,2015-04,protected,reused\n"
        "census_bps_state,2015-04,quarterly,downloaded\n", encoding="utf-8")
    result = _period_checks(tmp_path, tmp_path, ["irs_soi_county_migration", "census_bps_county"], bounded)
    assert result == {"irs_soi_county_migration": {"downloaded": 2}, "census_bps_county": {"reused": 1}}
    assert [r["revision_check"] for r in _read(tmp_path / "period_checks.csv")] == ["protected", expected, expected]
