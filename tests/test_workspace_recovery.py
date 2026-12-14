"""Synthetic recovery fixtures; never provider observations or native model results."""
from pathlib import Path
from types import SimpleNamespace
import hashlib
import os

import duckdb
import pandas as pd
import pytest

from scripts import repair_workspace as recovery


def test_public_repairs_defer_only_known_missing_inputs():
    config = recovery.load_config()
    public = [
        "data/clean/ca_hdis_system_performance.parquet", "data/clean/lahsa_pit_coc_2026.parquet",
        "data/interim/ca_hdis_system_performance_native.parquet",
        "data/interim/ca_hdis_system_performance_dictionary.parquet",
        "data/interim/redfin_zip_monthly_observations.parquet",
        *(p for p in recovery.supporting_inputs(config) if "hsh_quarterly_reports" in p),
    ]
    assert len(public) == 11
    public.append("data/clean/redfin_zip_monthly_la_county.parquet")
    missing = [dict(severity="error", path=p, status="missing_supporting_input") for p in public]
    blocked = [
        dict(severity="error", path=public[0], status="existing_differs_from_database"),
        dict(severity="error", path="data/clean/geography.parquet", status="missing_not_recoverable"),
        dict(severity="error", path="output/refresh", status="pending_or_invalid_checkpoint"),
        dict(severity="error", path="data/restricted/hud_usps/active/a.parquet", status="missing_supporting_input"),
    ]
    assert recovery.refresh_blockers(config, {"issues": missing + blocked}) == blocked


@pytest.mark.parametrize("status,post_error,expected", [(0, 0, 0), (2, 0, 2), (2, 1, 1), (1, 0, 1)])
def test_refresh_always_rechecks_published_workspace(monkeypatch, status, post_error, expected):
    calls = []

    def inventory(config, **options):
        calls.append(options)
        return dict(issues=[], validation={"complete": True}, error_count=post_error if options.get("validate") else 0)

    monkeypatch.setattr(recovery, "run", inventory)
    monkeypatch.setattr("src.system_refresh.main", lambda args: status)
    assert recovery.update_workspace(recovery.load_config()) == expected
    assert calls == [{"apply": True}] + ([] if status == 1 else [{"validate": True}])


def test_online_repair_requires_explicit_apply():
    with pytest.raises(SystemExit) as exc:
        recovery.main(["--refresh-available"])
    assert exc.value.code == 2


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    mapping = {
        "data/final/fact_housing_observation.parquet": "analytics.fact_housing_observation",
        "data/final/county_monthly_panel.parquet": "analytics.county_monthly_panel",
        "data/clean/geography.parquet": "metadata.geography",
    }
    (tmp_path / "database").mkdir()
    db = tmp_path / "database/housing.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE SCHEMA analytics; CREATE SCHEMA metadata")
        for table in mapping.values():
            con.execute(f"CREATE TABLE {table} AS SELECT 'ZIP_00123' AS geo_id, 2.5 AS value, NULL::VARCHAR AS source_null")
    monkeypatch.setattr(recovery, "products", lambda _: mapping)
    monkeypatch.setattr(recovery, "supporting_inputs", lambda _: [])
    cfg = SimpleNamespace(root=tmp_path, pipeline={"database_path": "database/housing.duckdb"}, selected_sources=lambda: [])
    return cfg, db, mapping


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_inventory_lists_every_missing_product_without_repair(workspace):
    cfg, db, mapping = workspace
    original = digest(db)
    report = recovery.run(cfg)
    assert {r["path"] for r in report["issues"]} == set(mapping)
    assert all(r["status"] == "missing_recoverable" for r in report["products"])
    assert not any((cfg.root / p).exists() for p in mapping)
    assert digest(db) == original


def test_batch_recovery_preserves_values_nulls_identifiers_and_database(workspace):
    cfg, db, mapping = workspace
    original = digest(db)
    report = recovery.run(cfg, apply=True)
    assert report["restored_files"] == 3 and report["error_count"] == 0
    assert digest(db) == original
    hashes = {p: digest(cfg.root / p) for p in mapping}
    for p in mapping:
        frame = pd.read_parquet(cfg.root / p)
        assert frame.geo_id.tolist() == ["ZIP_00123"]
        assert frame.source_null.isna().all()
    repeated = recovery.run(cfg, apply=True)
    assert repeated["restored_files"] == 0 and repeated["error_count"] == 0
    assert hashes == {p: digest(cfg.root / p) for p in mapping}


def test_missing_or_empty_stored_tables_report_together(workspace):
    cfg, db, mapping = workspace
    with duckdb.connect(str(db)) as con:
        con.execute("DELETE FROM analytics.fact_housing_observation")
        con.execute("DROP TABLE analytics.county_monthly_panel")
        con.execute("CREATE VIEW analytics.county_monthly_panel AS SELECT 1 AS value")
    report = recovery.run(cfg, apply=True, validate=True)
    assert {r["status"] for r in report["issues"]} == {"missing_empty_source", "missing_not_recoverable"}
    assert report["restored_files"] == 1
    assert report["validation"]["status"] == "blocked_by_input_errors"
    assert not (cfg.root / "data/final/fact_housing_observation.parquet").exists()


def test_missing_database_is_never_created(workspace):
    cfg, db, _ = workspace
    cfg.pipeline["database_path"] = "database/missing.duckdb"
    report = recovery.run(cfg, apply=True)
    assert any(r["status"] == "database_missing" for r in report["issues"])
    assert not (cfg.root / cfg.pipeline["database_path"]).exists()


def test_matching_empty_fact_cannot_claim_healthy_workspace(workspace):
    cfg, db, mapping = workspace
    target = cfg.root / "data/final/fact_housing_observation.parquet"
    target.parent.mkdir(parents=True)
    with duckdb.connect(str(db)) as con:
        con.execute("DELETE FROM analytics.fact_housing_observation")
        con.execute("COPY analytics.fact_housing_observation TO ? (FORMAT PARQUET)", [str(target)])
    report = recovery.run(cfg, apply=True, validate=True)
    assert any(r["status"] == "existing_empty_source" for r in report["issues"])
    assert report["validation"]["status"] == "blocked_by_input_errors"


@pytest.mark.parametrize("corrupt", [False, True])
def test_existing_conflict_preserved_and_other_repairs_blocked(workspace, corrupt):
    cfg, db, mapping = workspace
    target = cfg.root / "data/final/county_monthly_panel.parquet"
    target.parent.mkdir(parents=True)
    if corrupt:
        target.write_bytes(b"invalid parquet retained for review")
    else:
        pd.DataFrame({"different": [42]}).to_parquet(target)
    original = digest(target)
    report = recovery.run(cfg, apply=True)
    assert report["restored_files"] == 0 and report["error_count"] > 0
    assert digest(target) == original
    assert not (cfg.root / "data/clean/geography.parquet").exists()


def test_failed_roundtrip_never_publishes(workspace, monkeypatch):
    cfg, db, mapping = workspace
    with duckdb.connect(str(db), read_only=True) as con:
        table = "analytics.fact_housing_observation"
        expected = recovery.signature(con, recovery.quoted(table))
        original = recovery.signature
        monkeypatch.setattr(recovery, "signature", lambda c, s, p=None: {**original(c, s, p), "rows": -1})
        with pytest.raises(ValueError, match="fingerprints differ"):
            recovery.restore(con, cfg.root, next(iter(mapping)), table, expected)
    assert not (cfg.root / next(iter(mapping))).exists()
    assert not list((cfg.root / "data/final").glob("*.tmp"))


def test_destination_created_during_export_is_not_overwritten(workspace, monkeypatch):
    cfg, db, mapping = workspace
    link = os.link
    def racing_link(source, destination):
        Path(destination).write_bytes(b"another writer's file")
        return link(source, destination)
    monkeypatch.setattr(recovery.os, "link", racing_link)
    with duckdb.connect(str(db), read_only=True) as con:
        table = "analytics.fact_housing_observation"
        expected = recovery.signature(con, recovery.quoted(table))
        with pytest.raises(FileExistsError):
            recovery.restore(con, cfg.root, next(iter(mapping)), table, expected)
    assert (cfg.root / next(iter(mapping))).read_bytes() == b"another writer's file"


def test_pending_checkpoint_is_reported_without_bypassing_recovery(workspace, monkeypatch):
    cfg, db, mapping = workspace
    def pending(*_):
        raise RuntimeError("pending source run must be reviewed")
    monkeypatch.setattr(recovery, "assert_no_pending_source_checkpoints", pending)
    report = recovery.run(cfg, apply=True)
    assert report["restored_files"] == 0
    assert len(report["issues"]) == 4
    assert report["issues"][0]["status"] == "pending_or_invalid_checkpoint"


def test_all_absent_manifest_references_are_reported(workspace):
    cfg, _, _ = workspace
    (cfg.root / "metadata").mkdir()
    pd.DataFrame({"relative_path": ["data/raw/a.csv", "data/raw/b.csv"], "checksum_sha256": ["a", "b"]}).to_csv(cfg.root / "metadata/raw_file_manifest.csv", index=False)
    report = recovery.run(cfg, apply=True)
    assert {r["path"] for r in report["issues"]} == {"data/raw/a.csv", "data/raw/b.csv"}
    assert not (cfg.root / "data/raw").exists()


def test_validation_collects_errors_and_warnings_with_nonzero_status(workspace, monkeypatch):
    cfg, _, _ = workspace
    import src.validation
    checks = pd.DataFrame([dict(check_id="bad_a", severity="error", failure_count=2, detail="a"),
                           dict(check_id="bad_b", severity="error", failure_count=3, detail="b"),
                           dict(check_id="review", severity="warning", failure_count=4, detail="c")])
    monkeypatch.setattr(src.validation, "run_qa", lambda *a, **k: checks)
    report = recovery.run(cfg, apply=True, validate=True)
    assert report["error_count"] == 2
    assert report["validation"]["error_checks"] == 2
    assert report["validation"]["warning_checks"] == 1
    assert set(pd.read_csv(cfg.root / "output/qa/workspace_recovery_issues.csv").path) == {"bad_a", "bad_b", "review"}


def test_runtime_validation_failure_cannot_claim_completion(workspace, monkeypatch):
    cfg, _, _ = workspace
    import src.validation
    def fail(*a, **k):
        raise KeyError("missing required field")
    monkeypatch.setattr(src.validation, "run_qa", fail)
    report = recovery.run(cfg, apply=True, validate=True)
    assert not report["validation"]["complete"]
    assert report["error_count"] == 1
    assert (Path(report["report_directory"]) / "validation_traceback.txt").is_file()


def test_restore_rejects_raw_and_path_escape_targets(workspace):
    cfg, db, _ = workspace
    with duckdb.connect(str(db), read_only=True) as con:
        for path in ["data/raw/archive.parquet", "../escaped.parquet"]:
            with pytest.raises(ValueError):
                recovery.restore(con, cfg.root, path, "analytics.fact_housing_observation", {})
