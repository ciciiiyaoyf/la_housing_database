"""Audit-only bootstrap must preserve observations and genuine legacy evidence."""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager

import duckdb
import pandas as pd
import pytest

from scripts import repair_transformation_audit as repairer


def legacy_row(method: str, executed: str = "2026-12-10T18:37:13+00:00") -> dict:
    return {
        "transformation_id": method, "source_id": "census_bps_county",
        "input_file": "data/clean/census_bps_county.parquet",
        "output_file": "data/final/county_monthly_panel.parquet",
        "input_rows_or_shape": "2", "output_rows": "1",
        "description": "Explicit synthetic fixture method",
        "code_module": "src.harmonization.build", "source_vintage": "2026-12-10",
        "executed_at": executed, "source_filename": "synthetic.csv",
        "checksum_sha256": "synthetic_fixture_checksum", "retrieved_at": "2026-12-10T18:00:00+00:00",
    }


@pytest.fixture
def accepted_project(tmp_path, monkeypatch):
    (tmp_path / "metadata").mkdir()
    (tmp_path / "database").mkdir()
    source_run = "refresh_fixture"
    source_dir = tmp_path / "output/refresh" / source_run
    source_dir.mkdir(parents=True)
    publication = {"run_id": source_run, "published": True, "status": "succeeded",
                   "qa_error_checks": 0, "qa_warning_checks": 0,
                   "finished_at": "2026-12-10T18:40:00+00:00"}
    (source_dir / "publication.json").write_text(json.dumps(publication))
    pd.DataFrame([{"refresh_run_id": source_run, "source_id": "census_bps_county",
                   "clean_refresh_status": "verified_no_endpoint_regression"}]).to_csv(
        tmp_path / "metadata/source_refresh_status.csv", index=False)
    current = [legacy_row(name) for name in sorted(repairer.PROXY_METHODS)]
    pd.DataFrame(current).to_csv(tmp_path / "metadata/transformation_log.csv", index=False)
    old = legacy_row(sorted(repairer.PROXY_METHODS)[0], "2026-07-02T04:00:00+00:00")
    raw = pd.DataFrame([old]).to_csv(index=False).encode()
    revision = "a" * 40
    receipt = [{"git_revision": revision, "rows": 1, "csv_sha256": hashlib.sha256(raw).hexdigest()}]
    monkeypatch.setattr(repairer, "collect_git_history", lambda root: ([old], receipt, {revision: raw}))
    with duckdb.connect(str(tmp_path / "database/housing.duckdb")) as con:
        con.execute("CREATE SCHEMA analytics")
        con.execute("CREATE TABLE analytics.fact_housing_observation AS SELECT 'synthetic' AS geo_id, 10.0 AS value")
        con.execute("CREATE TABLE analytics.county_monthly_panel AS SELECT 1 AS new_apartments_completed_proxy_central, 2 AS multifamily_under_construction_proxy_central")
    return tmp_path, current, old


def test_dry_run_is_read_only_and_does_not_promote_historical_events(accepted_project):
    root, _, _ = accepted_project
    original = (root / "metadata/transformation_log.csv").read_bytes()
    result = repairer.repair(root)
    assert result["mode"] == "read_only_plan"
    assert result["prior_current_rows"] == 2 and result["distinct_recovered_git_records"] == 1
    assert (root / "metadata/transformation_log.csv").read_bytes() == original
    assert not (root / "metadata/transformation_history.csv").exists()
    assert not list((root / "output/refresh").glob("audit_repair_*"))


def test_apply_preserves_data_and_current_records_and_recovers_unknown_history(accepted_project):
    root, current, old = accepted_project
    before = repairer.canonical_identity(root / "database/housing.duckdb")
    result = repairer.repair(root, apply=True)
    assert result["published"] and result["status"] == "succeeded"
    assert result["canonical_after"] == before
    assert result["mirror_verification"]["matches_accepted_database"]
    present = pd.read_csv(root / "metadata/transformation_log.csv", dtype=str, keep_default_na=False)
    assert len(present) == len(current)
    assert set(present.executed_at) == {current[0]["executed_at"]}
    with duckdb.connect(str(root / "database/housing.duckdb"), read_only=True) as con:
        history = con.execute("SELECT * FROM metadata.transformation_history").df()
        assert len(history) == 3
        assert history.event_status.eq("legacy_import_unverified").all()
        assert history.run_id.eq("").all()
        assert old["executed_at"] in set(history.executed_at)
        assert con.execute("SELECT source_run_id FROM metadata.transformation_publication").fetchone()[0] == "refresh_fixture"
    directory = root / "output/refresh" / result["repair_run_id"]
    assert (directory / "inputs/transformation_log.csv").is_file()
    assert (directory / "git_history" / ("a" * 40 + ".csv")).is_file()


@pytest.mark.parametrize("field,value", [("published", False), ("qa_error_checks", 1), ("status", "building")])
def test_unaccepted_source_publication_cannot_authorize_bootstrap(accepted_project, field, value):
    root, _, _ = accepted_project
    path = root / "output/refresh/refresh_fixture/publication.json"
    record = json.loads(path.read_text()); record[field] = value
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="verified zero-error"):
        repairer.repair(root, apply=True)
    assert not list((root / "output/refresh").glob("audit_repair_*"))


def test_missing_current_proxy_records_require_real_build_not_historical_substitution(accepted_project):
    root, current, _ = accepted_project
    pd.DataFrame(current[:1]).to_csv(root / "metadata/transformation_log.csv", index=False)
    with pytest.raises(ValueError, match="finish the dependent validated build"):
        repairer.repair(root, apply=True)


def test_embedding_failure_preserves_live_database_and_current_csv(accepted_project, monkeypatch):
    root, _, _ = accepted_project
    live = root / "database/housing.duckdb"
    before = hashlib.sha256(live.read_bytes()).hexdigest()
    audit = (root / "metadata/transformation_log.csv").read_bytes()
    def fail(*args, **kwargs):
        raise ValueError("intentional audit mismatch")
    monkeypatch.setattr(repairer, "embed_audit", fail)
    with pytest.raises(ValueError, match="audit mismatch"):
        repairer.repair(root, apply=True)
    assert hashlib.sha256(live.read_bytes()).hexdigest() == before
    assert (root / "metadata/transformation_log.csv").read_bytes() == audit
    reports = list((root / "output/refresh").glob("audit_repair_*/repair_report.json"))
    assert json.loads(reports[0].read_text())["status"] == "failed_not_published"


def test_committed_database_survives_mirror_failure_and_can_recover(accepted_project, monkeypatch):
    root, _, _ = accepted_project
    real_restore = repairer.restore_audit_mirrors
    def fail(*args, **kwargs):
        raise repairer.AuditMirrorPublicationError("intentional mirror interruption")
    monkeypatch.setattr(repairer, "restore_audit_mirrors", fail)
    with pytest.raises(repairer.AuditMirrorPublicationError):
        repairer.repair(root, apply=True)
    reports = list((root / "output/refresh").glob("audit_repair_*/repair_report.json"))
    record = json.loads(reports[0].read_text())
    assert record["published"] and record["status"] == "database_committed_mirror_recovery_required"
    live = root / "database/housing.duckdb"
    assert not repairer.verify_audit_mirrors(root, live)["matches_accepted_database"]
    real_restore(root, live)
    assert repairer.verify_audit_mirrors(root, live)["matches_accepted_database"]


def test_concurrent_accepted_log_change_blocks_candidate_publication(accepted_project, monkeypatch):
    root, _, _ = accepted_project
    original_embed = repairer.embed_audit
    live_bytes = (root / "database/housing.duckdb").read_bytes()
    def changed(*args, **kwargs):
        result = original_embed(*args, **kwargs)
        with (root / "metadata/transformation_log.csv").open("a") as stream:
            stream.write("\n")
        return result
    monkeypatch.setattr(repairer, "embed_audit", changed)
    with pytest.raises(ValueError, match="changed concurrently"):
        repairer.repair(root, apply=True)
    assert (root / "database/housing.duckdb").read_bytes() == live_bytes


def test_git_recovery_deduplicates_original_payloads_without_inventing_dates(tmp_path, monkeypatch):
    row = legacy_row("historical_method")
    raw = pd.DataFrame([row]).to_csv(index=False).encode()
    revisions = ["a" * 40, "b" * 40]
    def git(args, **kwargs):
        return "\n".join(revisions) + "\n" if "log" in args else raw
    monkeypatch.setattr(repairer.subprocess, "check_output", git)
    rows, receipts, archives = repairer.collect_git_history(tmp_path)
    assert rows == [row]
    assert len(receipts) == len(archives) == 2
    assert all(r["original_payload_sha256"] == receipts[0]["original_payload_sha256"] for r in receipts)
    assert "run_id" not in rows[0] and "event_status" not in rows[0]


def test_unsafe_refresh_identifier_is_rejected_before_path_access(accepted_project):
    root, _, _ = accepted_project
    pd.DataFrame([{"refresh_run_id": "../../outside"}]).to_csv(root / "metadata/source_refresh_status.csv", index=False)
    with pytest.raises(ValueError, match="Unsafe refresh"):
        repairer.repair(root)


def test_latest_original_pointer_selected_without_promoting_newer_recovered_history(accepted_project, monkeypatch):
    root, current, _ = accepted_project
    older = legacy_row(current[0]["transformation_id"], "2026-06-01T00:00:00+00:00")
    pd.DataFrame(current + [older]).to_csv(root / "metadata/transformation_log.csv", index=False)
    recovered = legacy_row(current[0]["transformation_id"], "2026-12-11T00:00:00+00:00")
    raw = pd.DataFrame([recovered]).to_csv(index=False).encode()
    monkeypatch.setattr(repairer, "collect_git_history", lambda root: ([recovered], [], {"a"*40: raw}))
    result = repairer.repair(root, apply=True)
    selected = pd.read_csv(root / "metadata/transformation_log.csv", dtype=str)
    assert len(selected) == 2
    assert set(selected.executed_at) == {current[0]["executed_at"]}
    historical = pd.read_csv(root / "metadata/transformation_history.csv", dtype=str)
    assert len(historical) == 4
    assert older["executed_at"] in set(historical.executed_at)
    assert recovered["executed_at"] in set(historical.executed_at)
    assert result["prior_current_rows"] == 3


def test_ambiguous_legacy_timestamp_remains_visible_without_inventing_a_date(accepted_project):
    root, current, _ = accepted_project
    unknown = legacy_row(current[0]["transformation_id"], "unknown")
    pd.DataFrame(current + [unknown]).to_csv(root / "metadata/transformation_log.csv", index=False)
    result = repairer.repair(root, apply=True)
    selected = pd.read_csv(root / "metadata/transformation_log.csv", dtype=str)
    assert "unknown" in set(selected.executed_at)
    assert len(selected) == 2
    assert "ambiguous" in json.dumps(result["current_pointer_normalization"]).lower()


def test_inherited_qa_repair_cannot_certify_an_unvalidated_database_rebuild(accepted_project):
    root, _, _ = accepted_project
    with duckdb.connect(str(root / "database/housing.duckdb")) as con:
        con.execute("CREATE SCHEMA metadata")
        con.execute("CREATE TABLE metadata.transformation_history AS SELECT 'previous_event' AS event_id")
    with pytest.raises(ValueError, match="unvalidated rebuild"):
        repairer.repair(root, apply=True)


def test_source_recovery_cli_defaults_to_read_only_whole_run_plan(accepted_project, monkeypatch, capsys):
    root, _, _ = accepted_project
    calls = []
    def plan(actual_root, database, run_id, *, apply):
        calls.append((actual_root, database, run_id, apply))
        return {"status": "recovery_plan", "checkpoint_order": ["latest", "earliest"]}
    monkeypatch.setattr(repairer, "_recover_source_run", plan)
    monkeypatch.setattr(repairer, "publication_lock", lambda *args: pytest.fail("Read-only planning must not write a lock file"))
    monkeypatch.setattr(repairer, "repair", lambda *args, **kwargs: pytest.fail("Source recovery is separate from legacy migration"))
    repairer.main(["--root", str(root), "--recover-source-run", "refresh_independent_fixture"])
    assert calls == [(root, root / "database/housing.duckdb", "refresh_independent_fixture", False)]
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "read_only_plan" and result["operation"] == "recover_source_run"
    assert result["checkpoint_order"] == ["latest", "earliest"]


def test_source_recovery_apply_holds_publication_lock(accepted_project, monkeypatch, capsys):
    root, _, _ = accepted_project
    states = []
    @contextmanager
    def lock(actual_root):
        assert actual_root == root
        states.append("locked")
        yield
        states.append("released")
    def apply(actual_root, database, run_id, *, apply):
        assert states == ["locked"] and apply is True
        return {"status": "accepted_backups_restored"}
    monkeypatch.setattr(repairer, "publication_lock", lock)
    monkeypatch.setattr(repairer, "_recover_source_run", apply)
    repairer.main(["--root", str(root), "--recover-source-run", "refresh_independent_fixture", "--apply"])
    assert states == ["locked", "released"]
    assert json.loads(capsys.readouterr().out)["mode"] == "apply"


def test_source_recovery_refusal_preserves_accepted_run(accepted_project, monkeypatch):
    root, _, _ = accepted_project
    database = root / "database/housing.duckdb"
    before = database.read_bytes()
    def refuse(*args, **kwargs):
        raise RuntimeError("Accepted database publication proves run committed; rollback forbidden")
    monkeypatch.setattr(repairer, "_recover_source_run", refuse)
    with pytest.raises(RuntimeError, match="rollback forbidden"):
        repairer.recover_source_run(root, "refresh_independent_fixture", apply=True)
    assert database.read_bytes() == before


@pytest.mark.parametrize("run_id", ["../source", "..", "C:\\source", "source/receipt.json"])
def test_source_recovery_requires_run_id_instead_of_checkpoint_path(accepted_project, monkeypatch, run_id):
    root, _, _ = accepted_project
    monkeypatch.setattr(repairer, "_recover_source_run", lambda *args, **kwargs: pytest.fail("Unsafe run must not reach recovery helper"))
    with pytest.raises(ValueError, match="safe run ID"):
        repairer.recover_source_run(root, run_id)


def test_source_and_mirror_recovery_modes_cannot_be_combined(accepted_project):
    root, _, _ = accepted_project
    with pytest.raises(SystemExit):
        repairer.main(["--root", str(root), "--recover-source-run", "fixture", "--recover-mirrors"])


def test_source_recovery_real_helper_refuses_unknown_run_without_writes(accepted_project):
    root, _, _ = accepted_project
    database = root / "database/housing.duckdb"
    before = database.read_bytes()
    with pytest.raises(RuntimeError, match="Unknown source run"):
        repairer.recover_source_run(root, "refresh_independent_unknown")
    assert database.read_bytes() == before
    assert not (root / "output/refresh/checkpoints").exists()
