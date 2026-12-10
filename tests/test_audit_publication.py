"""Audit snapshots become authoritative with the database and recover mirrors."""
from pathlib import Path
import hashlib
import json

import duckdb
import pandas as pd
import pytest

from src.common import audit_publication as publication
from src.common.transformation_log import record_transformations, transformation_run


def event(description="first", executed_at="2026-12-10T00:00:00+00:00"):
    return dict(transformation_id="test_method", source_id="test_source", input_file="input.parquet",
                output_file="output.parquet", description=description, executed_at=executed_at,
                source_vintage="2026-10", checksum_sha256="fixture-checksum")


@pytest.fixture
def candidate(tmp_path):
    database = tmp_path/"candidate.duckdb"
    with duckdb.connect(str(database)) as con:
        con.execute("CREATE TABLE observations AS SELECT 42 AS value")
    return tmp_path, database


def snapshot(root, database, run_id="run1", row=None):
    with transformation_run(root, run_id, directory=root/run_id) as paths:
        record_transformations(root, [row or event()], stage="cleaning")
        record = publication.embed_audit(database, paths, run_id=run_id,
            validation={"qa_error_checks": 0, "qa_warning_checks": 1})
    return record, paths


def test_candidate_embeds_exact_audit_and_acceptance_event_ids(candidate):
    root, database = candidate
    record, paths = snapshot(root, database)
    assert not (root/"metadata/transformation_log.csv").exists()
    with duckdb.connect(str(database), read_only=True) as con:
        current = con.execute("SELECT event_id,event_status FROM metadata.transformation_log").fetchall()
        assert current[0][1] == "recorded"  # acceptance is separate from immutable event payload
        assert json.loads(record["accepted_event_ids_json"]) == [current[0][0]]
        blobs = dict(con.execute("SELECT filename,contents FROM metadata.transformation_audit_files").fetchall())
        assert bytes(blobs["transformation_log.csv"]) == paths["current"].read_bytes()
        assert con.execute("SELECT value FROM observations").fetchone()[0] == 42
    publication.restore_audit_mirrors(root, database)
    assert publication.verify_audit_mirrors(root, database)["matches_accepted_database"]


def test_unvalidated_audit_cannot_be_embedded(candidate):
    root, database = candidate
    with transformation_run(root, "bad", directory=root/"bad") as paths:
        with pytest.raises(ValueError, match="zero-error"):
            publication.embed_audit(database, paths, run_id="bad", validation={"qa_error_checks": 1})


def test_current_event_must_exist_unchanged_in_history(candidate):
    root, database = candidate
    with transformation_run(root, "bad", directory=root/"bad") as paths:
        record_transformations(root, [event()], stage="cleaning")
        frame = pd.read_csv(paths["current"], dtype=str, keep_default_na=False)
        frame.loc[0, "description"] = "modified behind event store"
        frame.to_csv(paths["current"], index=False)
        with pytest.raises(ValueError, match="payload disagrees"):
            publication.embed_audit(database, paths, run_id="bad", validation={"qa_error_checks": 0})


def test_next_publication_retains_prior_events_and_accepted_snapshot(candidate):
    root, database = candidate
    original, _ = snapshot(root, database)
    publication.restore_audit_mirrors(root, database)
    second, _ = snapshot(root, database, "run2", event("second", "2026-12-10T01:00:00+00:00"))
    with duckdb.connect(str(database), read_only=True) as con:
        assert con.execute("SELECT count(*) FROM metadata.transformation_history").fetchone()[0] == 2
        rows = con.execute("SELECT publication_id,accepted_event_ids_json FROM metadata.transformation_publications ORDER BY publication_id").fetchall()
        assert rows == [("run1", original["accepted_event_ids_json"]), ("run2", second["accepted_event_ids_json"])]
        assert con.execute("SELECT publication_id FROM metadata.transformation_publication").fetchone()[0] == "run2"


def test_candidate_cannot_drop_previously_accepted_history(candidate):
    root, database = candidate
    snapshot(root, database)
    # No mirrors restored: a stage seeded from this empty root omits prior history.
    with transformation_run(root, "bad", directory=root/"bad") as paths:
        with pytest.raises(ValueError, match="removes a previously accepted"):
            publication.embed_audit(database, paths, run_id="bad", validation={"qa_error_checks": 0})
    with duckdb.connect(str(database), read_only=True) as con:
        assert con.execute("SELECT publication_id FROM metadata.transformation_publication").fetchone()[0] == "run1"


def test_tampering_both_current_and_history_cannot_bypass_event_hash(candidate):
    root, database = candidate
    with transformation_run(root, "bad", directory=root/"bad") as paths:
        record_transformations(root, [event()], stage="cleaning")
        for path in paths.values():
            frame = pd.read_csv(path, dtype=str, keep_default_na=False)
            frame.loc[0, "event_status"] = "invented_success"
            frame.to_csv(path, index=False)
        with pytest.raises(ValueError, match="payload changed"):
            publication.embed_audit(database, paths, run_id="bad", validation={"qa_error_checks": 0})


def test_missing_construction_method_stops_publication(candidate):
    root, database = candidate
    with duckdb.connect(str(database)) as con:
        con.execute("CREATE SCHEMA analytics")
        con.execute("CREATE TABLE analytics.county_monthly_panel AS SELECT 2.5 AS new_apartments_completed_proxy_central")
    with transformation_run(root, "bad", directory=root/"bad") as paths:
        with pytest.raises(ValueError, match="construction values lack"):
            publication.embed_audit(database, paths, run_id="bad", validation={"qa_error_checks": 0})


def test_partial_mirror_failure_is_detectable_and_recoverable(candidate, monkeypatch):
    root, database = candidate
    record, _ = snapshot(root, database)
    original = publication._atomic_bytes
    writes = []
    def interrupted(path, content):
        writes.append(path.name)
        if len(writes) == 2:
            raise OSError("simulated interruption")
        original(path, content)
    monkeypatch.setattr(publication, "_atomic_bytes", interrupted)
    with pytest.raises(publication.AuditMirrorPublicationError, match="recovery required"):
        publication.restore_audit_mirrors(root, database)
    assert not publication.verify_audit_mirrors(root, database)["matches_accepted_database"]
    with duckdb.connect(str(database), read_only=True) as con:
        assert con.execute("SELECT publication_id FROM metadata.transformation_publication").fetchone()[0] == record["publication_id"]
        assert con.execute("SELECT value FROM observations").fetchone()[0] == 42
    monkeypatch.setattr(publication, "_atomic_bytes", original)
    publication.restore_audit_mirrors(root, database)
    assert publication.verify_audit_mirrors(root, database)["matches_accepted_database"]


def test_publication_lock_rejects_a_second_writer_and_releases_after_failure(tmp_path):
    with publication.publication_lock(tmp_path):
        with pytest.raises(RuntimeError, match="Another refresh"):
            with publication.publication_lock(tmp_path):
                pytest.fail("second writer entered")
    with publication.publication_lock(tmp_path):
        pass


def test_recovery_archives_divergent_unaccepted_mirrors_before_replacing(candidate):
    root, database = candidate
    record, _ = snapshot(root, database)
    publication.restore_audit_mirrors(root, database)
    changed = {
        "transformation_log.csv": b"unaccepted local current bytes\n",
        "transformation_history.csv": b"unaccepted local historical event bytes\n",
        "transformation_publication.json": b'{"publication_id":"unaccepted-local"}\n',
    }
    for name, content in changed.items():
        (root/"metadata"/name).write_bytes(content)
    restored = publication.restore_audit_mirrors(root, database)
    backup = Path(restored["previous_mirrors_backup"])
    assert backup.is_relative_to(root/"output/refresh")
    receipt = json.loads((backup/"receipt.json").read_text())
    assert receipt["target_publication_id"] == record["publication_id"]
    for row in receipt["files"]:
        content = (backup/row["filename"]).read_bytes()
        assert content == changed[row["filename"]]
        assert hashlib.sha256(content).hexdigest() == row["sha256"]
        assert len(content) == row["bytes"]
    assert publication.verify_audit_mirrors(root, database)["matches_accepted_database"]
    directories = list((root/"output/refresh").glob("audit_mirror_recovery_*"))
    assert publication.restore_audit_mirrors(root, database)["previous_mirrors_backup"] is None
    assert list((root/"output/refresh").glob("audit_mirror_recovery_*")) == directories


def test_failed_backup_receipt_prevents_any_mirror_overwrite(candidate, monkeypatch):
    root, database = candidate
    snapshot(root, database)
    publication.restore_audit_mirrors(root, database)
    path = root/"metadata/transformation_history.csv"
    content = path.read_bytes() + b"unaccepted data needing preservation\n"
    path.write_bytes(content)
    original = publication._atomic_bytes
    def fail_receipt(target, data):
        if target.name == "receipt.json":
            raise OSError("cannot durably record backup")
        original(target, data)
    monkeypatch.setattr(publication, "_atomic_bytes", fail_receipt)
    with pytest.raises(publication.AuditMirrorPublicationError, match="recovery required"):
        publication.restore_audit_mirrors(root, database)
    assert path.read_bytes() == content


def test_preflight_allows_legacy_bootstrap_and_accepts_matching_embedded_audit(candidate):
    root, database = candidate
    assert publication.assert_accepted_audit_mirrors(root, database)["legacy_bootstrap"]
    snapshot(root, database)
    with pytest.raises(RuntimeError, match="--recover-mirrors"):
        publication.assert_accepted_audit_mirrors(root, database)
    publication.restore_audit_mirrors(root, database)
    assert publication.assert_accepted_audit_mirrors(root, database)["matches_accepted_database"]
    (root/"metadata/transformation_publication.json").write_text("[]", encoding="utf-8")
    with pytest.raises(RuntimeError, match="--recover-mirrors"):
        publication.assert_accepted_audit_mirrors(root, database)


def test_unvalidated_rebuild_preserves_history_but_cannot_claim_legacy_or_acceptance(candidate):
    root, database = candidate
    snapshot(root, database)
    publication.restore_audit_mirrors(root, database)
    with duckdb.connect(str(database)) as con:
        con.execute("DROP TABLE metadata.transformation_publication")
    record_transformations(root, [event("new unvalidated build", "2026-12-11T00:00:00+00:00")], stage="harmonization")
    result = publication.assert_accepted_audit_mirrors(root, database)
    assert result["status"] == "unvalidated_existing_build"
    assert result["legacy_bootstrap"] is False
    assert result["matches_accepted_database"] is None
    assert result["retained_history_verified"] and result["requires_validated_publication"]
    with pytest.raises(ValueError, match="no accepted"):
        publication.restore_audit_mirrors(root, database)


def test_unvalidated_rebuild_with_missing_event_history_stops_before_refresh(candidate):
    root, database = candidate
    snapshot(root, database)
    publication.restore_audit_mirrors(root, database)
    with duckdb.connect(str(database)) as con:
        con.execute("DROP TABLE metadata.transformation_publication")
    (root/"metadata/transformation_history.csv").unlink()
    with pytest.raises(RuntimeError, match="matching retained audit history"):
        publication.assert_accepted_audit_mirrors(root, database)
