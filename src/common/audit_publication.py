"""Commit authoritative transformation audit tables with a candidate DuckDB.

CSV files are recoverable mirrors. Only replacing the candidate database commits
the data and its audit snapshot together; several filesystem paths cannot be
replaced atomically as one operation. Publication records retain the accepted
event IDs of earlier snapshots without changing immutable event payloads.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import uuid

import duckdb
import pandas as pd
from src.common.transformation_log import validate_event


AUDIT_FILES = {"current": "transformation_log.csv", "history": "transformation_history.csv"}
PUBLICATION_COLUMNS = ["publication_id", "source_run_id", "validated_at_utc", "validation_json",
                       "current_sha256", "history_sha256", "accepted_event_ids_json"]


class AuditMirrorPublicationError(RuntimeError):
    """The accepted database is committed, but its CSV mirrors need recovery."""


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _table_exists(con, name: str) -> bool:
    return bool(con.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='metadata' AND table_name=?", [name]).fetchone()[0])


def _validate_frames(current: pd.DataFrame, history: pd.DataFrame) -> None:
    required = {"event_id", "run_id", "stage", "event_status", "transformation_id", "source_id"}
    for label, frame in [("current", current), ("history", history)]:
        if required - set(frame):
            raise ValueError(f"Transformation {label} audit is missing event fields")
        if frame.event_id.eq("").any() or frame.event_id.duplicated().any():
            raise ValueError(f"Transformation {label} audit has empty or duplicate event IDs")
    indexed = history.set_index("event_id", drop=False)
    for row in current.to_dict("records"):
        if row["event_id"] not in indexed.index:
            raise ValueError("Current transformation event is absent from immutable history")
        historical = indexed.loc[row["event_id"]].to_dict()
        if any(str(row.get(column, "")) != str(historical.get(column, "")) for column in set(row) | set(historical)):
            raise ValueError("Current transformation payload disagrees with immutable history")
    for row in history.to_dict("records"):
        validate_event(row)


def _check_preserved_history(con, history: pd.DataFrame) -> None:
    if not _table_exists(con, "transformation_history"):
        return
    prior = con.execute("SELECT * FROM metadata.transformation_history").df().fillna("").astype(str)
    index = history.set_index("event_id", drop=False)
    for row in prior.to_dict("records"):
        if row["event_id"] not in index.index:
            raise ValueError("Candidate transformation history removes a previously accepted event")
        incoming = index.loc[row["event_id"]].to_dict()
        if any(str(incoming.get(column, "")) != str(value) for column, value in row.items()):
            raise ValueError("Candidate transformation history changes a previously accepted event")


def _check_proxy_lineage(con, current: pd.DataFrame) -> None:
    methods = {
        "new_apartments_completed_proxy_central": "bps_5_plus_distributed_completion_lag_v1",
        "new_apartments_completed_proxy_slow": "bps_5_plus_distributed_completion_lag_v1",
        "multifamily_under_construction_proxy_central": "bps_5_plus_stock_flow_pipeline_v1",
        "multifamily_under_construction_proxy_slow": "bps_5_plus_stock_flow_pipeline_v1",
    }
    columns = {row[0] for row in con.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='analytics' AND table_name='county_monthly_panel'").fetchall()}
    ids = set(current.transformation_id)
    for column, method in methods.items():
        if column in columns and method not in ids:
            populated = con.execute(f'SELECT count("{column}") FROM analytics.county_monthly_panel').fetchone()[0]
            if populated:
                raise ValueError(f"Published construction values lack their current method record: {method}")


def embed_audit(database: Path, paths: dict[str, Path], *, run_id: str,
                source_run_id: str | None = None, validation: dict | None = None) -> dict:
    """Validate and embed one complete snapshot in an unpublished candidate.

    The caller must have completed the data QA before calling this function.
    The embedded record means validated candidate, accepted only when this
    database is published as the project's authoritative database.
    """
    validation = dict(validation or {})
    if validation.get("qa_error_checks") != 0:
        raise ValueError("Audit publication requires an explicit zero-error candidate QA result")
    blobs = {key: Path(paths[key]).read_bytes() for key in AUDIT_FILES}
    frames = {key: pd.read_csv(io.BytesIO(value), dtype=str, keep_default_na=False) for key, value in blobs.items()}
    _validate_frames(frames["current"], frames["history"])
    record = {
        "publication_id": run_id, "source_run_id": source_run_id or run_id,
        "validated_at_utc": datetime.now(timezone.utc).isoformat(),
        "validation_json": json.dumps(validation, sort_keys=True),
        "current_sha256": _sha(blobs["current"]), "history_sha256": _sha(blobs["history"]),
        "accepted_event_ids_json": json.dumps(sorted(frames["current"].event_id.tolist())),
    }
    with duckdb.connect(str(database)) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            _check_preserved_history(con, frames["history"])
            _check_proxy_lineage(con, frames["current"])
            con.execute("CREATE SCHEMA IF NOT EXISTS metadata")
            publications = con.execute("SELECT * FROM metadata.transformation_publications").df() if _table_exists(con, "transformation_publications") else pd.DataFrame(columns=PUBLICATION_COLUMNS)
            if run_id in set(publications.publication_id):
                raise ValueError("Publication ID already exists; every accepted snapshot needs a unique ID")
            publications = pd.concat([publications, pd.DataFrame([record])], ignore_index=True)
            for label, frame in frames.items():
                con.register("audit_frame", frame)
                table = "transformation_log" if label == "current" else "transformation_history"
                con.execute(f"CREATE OR REPLACE TABLE metadata.{table} AS SELECT * FROM audit_frame")
                con.unregister("audit_frame")
            con.register("audit_publications", publications)
            con.execute("CREATE OR REPLACE TABLE metadata.transformation_publications AS SELECT * FROM audit_publications")
            con.execute("CREATE OR REPLACE TABLE metadata.transformation_audit_files (filename VARCHAR, contents BLOB, sha256 VARCHAR, publication_id VARCHAR)")
            for key, filename in AUDIT_FILES.items():
                con.execute("INSERT INTO metadata.transformation_audit_files VALUES (?, ?, ?, ?)", [filename, blobs[key], _sha(blobs[key]), run_id])
            con.execute("CREATE OR REPLACE TABLE metadata.transformation_publication AS SELECT * FROM metadata.transformation_publications WHERE publication_id=?", [run_id])
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    return record


def _atomic_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _accepted_snapshot(database: Path) -> tuple[dict, list[tuple]]:
    with duckdb.connect(str(database), read_only=True) as con:
        con.execute("BEGIN TRANSACTION")
        if not _table_exists(con, "transformation_publication"):
            raise ValueError("Database has no accepted transformation audit snapshot")
        records = con.execute("SELECT * FROM metadata.transformation_publication").df().to_dict("records")
        if len(records) != 1:
            raise ValueError("Database must have exactly one current audit publication")
        files = con.execute("SELECT filename,contents,sha256,publication_id FROM metadata.transformation_audit_files ORDER BY filename").fetchall()
        con.execute("COMMIT")
    record = records[0]
    if {row[0] for row in files} != set(AUDIT_FILES.values()) or len(files) != len(AUDIT_FILES):
        raise ValueError("Accepted database has an incomplete audit-file snapshot")
    for name, content, checksum, publication_id in files:
        if publication_id != record["publication_id"] or _sha(bytes(content)) != checksum:
            raise ValueError("Accepted audit-file checksum or publication identity mismatch")
        key = next(key for key, filename in AUDIT_FILES.items() if filename == name)
        if record[key + "_sha256"] != checksum:
            raise ValueError("Accepted audit manifest disagrees with its file snapshot")
    return record, files


def restore_audit_mirrors(root: Path, database: Path) -> dict:
    """Recover CSV mirrors exclusively from the authoritative accepted database.

    Divergent existing bytes are backed up with checksums before any overwrite.
    The marker is written last. Failure leaves the accepted database intact and
    rerunning this function is safe; no successful new model/data run is invented.
    """
    record, files = _accepted_snapshot(database)
    marker = {"publication_id": record["publication_id"], "database": str(Path(database).resolve()),
              "authority": "DuckDB metadata.transformation_publication and embedded audit files",
              "current_sha256": record["current_sha256"], "history_sha256": record["history_sha256"]}
    expected = {name: bytes(content) for name, content, _, _ in files}
    expected["transformation_publication.json"] = (json.dumps(marker, indent=2) + "\n").encode()
    try:
        backup = _backup_divergent_mirrors(Path(root), expected, record["publication_id"])
        for name, content in expected.items():
            path = Path(root) / "metadata" / name
            if not path.is_file() or path.read_bytes() != content:
                _atomic_bytes(path, content)
    except BaseException as exc:
        raise AuditMirrorPublicationError(f"Accepted database audit is intact; CSV mirror recovery required: {exc}") from exc
    return marker | {"previous_mirrors_backup": str(backup) if backup else None}


def _backup_divergent_mirrors(root: Path, expected: dict[str, bytes], publication_id: str) -> Path | None:
    """Preserve every divergent existing mirror, including unaccepted events."""
    divergent = {}
    for name, accepted in expected.items():
        path = root / "metadata" / name
        if path.exists():
            content = path.read_bytes()
            if content != accepted:
                divergent[name] = content
    if not divergent:
        return None
    stamp = datetime.now(timezone.utc)
    directory = root / "output/refresh" / ("audit_mirror_recovery_" + stamp.strftime("%Y%m%dT%H%M%SZ_") + uuid.uuid4().hex[:12])
    if not directory.resolve().is_relative_to(root.resolve()):
        raise ValueError("Mirror recovery backup escapes the project")
    directory.mkdir(parents=True, exist_ok=False)
    rows = []
    for name, content in divergent.items():
        path = directory / name
        _atomic_bytes(path, content)
        if path.read_bytes() != content:
            raise ValueError("Divergent audit mirror changed while preserving recovery backup")
        rows.append({"filename": name, "sha256": _sha(content), "bytes": len(content)})
    receipt = {"recorded_at_utc": stamp.isoformat(), "target_publication_id": publication_id,
               "purpose": "Preserve prior local audit bytes before restoring accepted mirrors; backup is not proof of accepted ingestion",
               "files": rows}
    _atomic_bytes(directory / "receipt.json", (json.dumps(receipt, indent=2) + "\n").encode())
    return directory


def verify_audit_mirrors(root: Path, database: Path) -> dict:
    record, files = _accepted_snapshot(database)
    mismatches = [name for name, _, checksum, _ in files if not (Path(root)/"metadata"/name).is_file() or _sha((Path(root)/"metadata"/name).read_bytes()) != checksum]
    marker_path = Path(root)/"metadata/transformation_publication.json"
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        if not isinstance(marker, dict) or any(marker.get(key) != record[key] for key in ["publication_id", "current_sha256", "history_sha256"]):
            mismatches.append(marker_path.name)
    except (OSError, ValueError):
        mismatches.append(marker_path.name)
    return {"publication_id": record["publication_id"], "matches_accepted_database": not mismatches, "mismatches": mismatches}


def assert_accepted_audit_mirrors(root: Path, database: Path) -> dict:
    """Stop before acquisition if accepted audit mirrors need explicit recovery.

    A database predating audit publication is allowed through the legacy
    bootstrap. An explicitly unvalidated rebuild retains history/publications
    without a current accepted pointer; its local event files must preserve that
    history and it requires a new full validation/publication. Once a database
    has a current accepted publication, missing or divergent mirrors require
    recovery before another refresh.
    """
    with duckdb.connect(str(database), read_only=True) as con:
        embedded = _table_exists(con, "transformation_publication")
        if not embedded:
            retained = {name for name in ["transformation_history", "transformation_publications", "transformation_log", "transformation_audit_files"] if _table_exists(con, name)}
            if not retained:
                return {"embedded_audit_present": False, "legacy_bootstrap": True, "status": "legacy_bootstrap"}
            if not {"transformation_history", "transformation_publications"}.issubset(retained):
                raise RuntimeError("Unvalidated database audit history/publication records are incomplete; restore retained history before refreshing")
            try:
                frames = {key: pd.read_csv(Path(root)/"metadata"/name, dtype=str, keep_default_na=False) for key, name in AUDIT_FILES.items()}
                _validate_frames(frames["current"], frames["history"])
                _check_preserved_history(con, frames["history"])
                historical_ids = set(frames["history"].event_id)
                for (encoded,) in con.execute("SELECT accepted_event_ids_json FROM metadata.transformation_publications").fetchall():
                    if not set(json.loads(encoded)).issubset(historical_ids):
                        raise ValueError("Prior publication references absent historical events")
            except (OSError, ValueError, KeyError) as exc:
                raise RuntimeError("Unvalidated database build lacks matching retained audit history; preserve/provision its event files before a validated refresh: " + str(exc)) from exc
            return {"embedded_audit_present": True, "legacy_bootstrap": False,
                    "status": "unvalidated_existing_build", "matches_accepted_database": None,
                    "retained_history_verified": True, "requires_validated_publication": True}
    result = verify_audit_mirrors(root, database)
    if not result["matches_accepted_database"]:
        raise RuntimeError(
            "Accepted audit CSV mirrors are missing or differ from the database: "
            + ", ".join(result["mismatches"])
            + ". Before refreshing, run python scripts/repair_transformation_audit.py --recover-mirrors. "
              "Recovery preserves divergent prior mirror bytes before restoring the accepted snapshot."
        )
    return result | {"embedded_audit_present": True, "legacy_bootstrap": False, "status": "accepted_snapshot_matches"}


@contextmanager
def publication_lock(root: Path):
    """Serialize candidate publication; an OS-held lock releases on interruption."""
    path = Path(root)/"output/refresh/publication.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if path.stat().st_size == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("Another refresh publication is active; wait for it to finish") from exc
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError("Another refresh publication is active; wait for it to finish") from exc
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
