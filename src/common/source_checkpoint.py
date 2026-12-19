"""Durable per-source preparation checkpoints and explicit whole-run recovery.

Verified source preparation is not a database publication. Backups remain until
an accepted DuckDB publication proves the run committed, or an operator restores
all pending checkpoints in reverse order. Raw archives and event history stay.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
from uuid import uuid4

import duckdb

from src.common.finance_checkpoint import _inside


RESTORED = {"restored_after_source_failure", "recovered_uncommitted_run"}


class SourceCheckpointError(RuntimeError):
    """Prepared source files cannot be safely checkpointed or restored."""


def _signature(path: Path):
    if not path.exists():
        return None
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    result = []
    for file in files:
        digest = hashlib.sha256()
        with file.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        result.append([file.relative_to(path).as_posix() if path.is_dir() else "", digest.hexdigest()])
    return result


def _write_receipt(path: Path, record: dict) -> None:
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _committed_runs(database: Path) -> set[str]:
    if not Path(database).is_file():
        return set()
    with duckdb.connect(str(database), read_only=True) as connection:
        columns = {row[0] for row in connection.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='metadata' AND table_name='transformation_publications'").fetchall()}
        result = set()
        for column in ["publication_id", "source_run_id"]:
            if column in columns:
                result.update(str(row[0]) for row in connection.execute(f"SELECT {column} FROM metadata.transformation_publications").fetchall() if row[0])
    return result


def _read_receipts(root: Path) -> list[tuple[Path, dict]]:
    rows = []
    for path in sorted((root/"output/refresh/checkpoints").glob("source_*/receipt.json")):
        _inside(root, path)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict) or record.get("schema_version") != 1 or not isinstance(record.get("entries"), list) or not record.get("run_id"):
                raise ValueError("Invalid source checkpoint receipt")
        except (OSError, ValueError) as exc:
            raise SourceCheckpointError(f"Unreadable source checkpoint requires recovery review: {path}: {exc}") from exc
        rows.append((path, record))
    return rows


def assert_no_pending_source_checkpoints(root: Path, database: Path) -> dict:
    """Fail before another refresh can retain unaccepted preparation files."""
    root = Path(root).resolve()
    rows = _read_receipts(root)
    committed = _committed_runs(database) if rows else set()
    pending = [(path, row) for path, row in rows if row.get("status") not in RESTORED]
    blocked = sorted({row["run_id"] for _, row in pending if row["run_id"] not in committed})
    if blocked:
        raise SourceCheckpointError(
            "Pending source checkpoints may contain unaccepted generated files. "
            "Inspect and explicitly recover each uncommitted run before refreshing: "
            + "; ".join("python scripts/repair_transformation_audit.py --recover-source-run " + run for run in blocked)
            + ". Add --apply only after reviewing the recovery plan."
        )
    return {"source_checkpoint_receipts_checked": len(rows),
            "pending_source_runs_proven_committed": sorted({row["run_id"] for _, row in pending})}


def _validated_entries(root: Path, receipt_path: Path, record: dict) -> list[tuple[Path, Path, dict]]:
    from src.refresh_sources import _generated_paths
    source_id = record.get("source_id", "")
    allowed = {_inside(root, path) for path in _generated_paths(root, source_id)}
    result = []
    for entry in record["entries"]:
        path = _inside(root, root/entry["path"])
        relative = path.relative_to(root).parts
        staged_current = len(relative) == 5 and relative[:2] == ("output", "refresh") and relative[-2:] == ("audit", "transformation_log.csv")
        if path not in allowed and not staged_current:
            raise SourceCheckpointError(f"Unexpected checkpoint target: {path}")
        backup = _inside(root, root/entry["backup_path"])
        if not backup.is_relative_to(receipt_path.parent):
            raise SourceCheckpointError("Source checkpoint backup escapes its receipt directory")
        if entry["existed"]:
            if _signature(backup) != entry["checkpoint_files_sha256"]:
                raise SourceCheckpointError(f"Source checkpoint backup checksum mismatch: {backup}")
        elif entry["checkpoint_files_sha256"] is not None:
            raise SourceCheckpointError("Absent source checkpoint target has an invalid baseline signature")
        result.append((path, backup, entry))
    return result


def _restore(root: Path, receipt_path: Path, record: dict, status: str) -> dict:
    entries = _validated_entries(root, receipt_path, record)
    rejected = list(record.get("rejected_paths", []))
    rejected_targets = list(record.get("rejected_targets", []))
    for path, backup, entry in reversed(entries):
        _inside(root, path)
        if _signature(path) == entry["checkpoint_files_sha256"]:
            continue
        if path.exists():
            # Keep quarantine paths short on Windows; retain the original
            # target in the receipt rather than nesting its full relative path.
            destination = _inside(root, receipt_path.parent/"rejected"/(uuid4().hex[:12] + path.suffix))
            destination.parent.mkdir(parents=True, exist_ok=True)
            path.rename(destination)
            rejected.append(destination.relative_to(root).as_posix())
            rejected_targets.append({"path": path.relative_to(root).as_posix(),
                                     "quarantined_path": destination.relative_to(root).as_posix()})
        if entry["existed"]:
            path.parent.mkdir(parents=True, exist_ok=True)
            if backup.is_dir():
                shutil.copytree(backup, path)
            else:
                shutil.copy2(backup, path)
            if _signature(path) != entry["checkpoint_files_sha256"]:
                raise SourceCheckpointError(f"Source checkpoint restoration checksum mismatch: {path}")
    updated = record | {"status": status, "rejected_paths": rejected, "rejected_targets": rejected_targets,
                        "restored_at_utc": datetime.now(timezone.utc).isoformat()}
    _write_receipt(receipt_path, updated)
    return updated


class SourceCheckpoint:
    """Checkpoint the existing per-source allowlist before cleaner writes."""
    def __init__(self, root: Path, source_id: str, paths: list[Path], *, run_id: str):
        self.root = Path(root).resolve()
        self.source_id = source_id
        self.paths = [_inside(self.root, path) for path in paths]
        self.directory = self.root/"output/refresh/checkpoints"/("source_" + uuid4().hex)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.receipt_path = self.directory/"receipt.json"
        self.record = {"schema_version": 1, "run_id": run_id, "source_id": source_id,
                       "created_at_utc": datetime.now(timezone.utc).isoformat(),
                       "status": "pending_source_preparation", "entries": [], "rejected_paths": [],
                       "raw_archives_changed_by_checkpoint": False, "event_history_restored_or_deleted": False}
        try:
            for index, path in enumerate(self.paths):
                backup = self.directory/str(index)
                existed = path.exists()
                before = _signature(path)
                if existed:
                    if path.is_dir():
                        shutil.copytree(path, backup)
                    else:
                        shutil.copy2(path, backup)
                    if _signature(backup) != before or _signature(path) != before:
                        raise SourceCheckpointError(f"Source changed during checkpoint: {path}")
                self.record["entries"].append({"path": path.relative_to(self.root).as_posix(),
                    "backup_path": backup.relative_to(self.root).as_posix(), "existed": existed,
                    "checkpoint_files_sha256": before})
            # Durable before __enter__ returns and any source output can change.
            _write_receipt(self.receipt_path, self.record)
        except Exception as exc:
            raise SourceCheckpointError(f"Could not checkpoint {source_id}; no cleaner writes were authorized: {exc}") from exc

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is not None:
            try:
                self.record = _restore(self.root, self.receipt_path, self.record, "restored_after_source_failure")
            except Exception as error:
                raise SourceCheckpointError(f"Source restoration incomplete; checkpoint retained at {self.directory}: {error}") from error
        else:
            self.record = self.record | {"status": "source_completed_pending_publication"}
            _write_receipt(self.receipt_path, self.record)
        return False


def recover_source_run(root: Path, database: Path, run_id: str, *, apply: bool = False,
                       allow_empty: bool = False) -> dict:
    """Plan or restore a complete uncommitted run in reverse execution order.

    The apply caller holds publication_lock. Every backup is verified before any
    target is changed. Attempted event history and raw archives are not targets.
    """
    root = Path(root).resolve()
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", run_id):
        raise ValueError("Invalid source checkpoint run ID")
    rows = [(path, row) for path, row in _read_receipts(root) if row["run_id"] == run_id]
    if not rows and allow_empty:
        return {"run_id": run_id, "applied": False, "checkpoint_count": 0}
    if not rows:
        raise SourceCheckpointError("Unknown source run or legacy checkpoints without durable receipts; no automatic recovery is allowed")
    if run_id in _committed_runs(database):
        raise SourceCheckpointError("Source run is proven committed by accepted DuckDB publication history; rollback is prohibited")
    pending = [(path, row) for path, row in rows if row.get("status") not in RESTORED]
    pending.sort(key=lambda item: (item[1]["created_at_utc"], str(item[0])), reverse=True)
    for path, row in pending:
        _validated_entries(root, path, row)
    result = {"run_id": run_id, "applied": False, "checkpoint_count": len(rows),
              "pending_checkpoint_count": len(pending), "restoration_order": [row["source_id"] for _, row in pending],
              "receipt_paths": [path.relative_to(root).as_posix() for path, _ in pending],
              "raw_archives_changed": False, "attempted_event_history_preserved": True,
              "accepted_database_modified": False}
    if apply:
        for path, row in pending:
            _restore(root, path, row, "recovered_uncommitted_run")
        result["applied"] = True
    return result
