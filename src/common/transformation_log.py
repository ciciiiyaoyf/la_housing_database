"""Immutable transformation events and a stage-owned current-event view.

An event records a computation, not successful database publication. Acceptance
is established by the publication manifest and current-event table embedded in
the validated database. Historical timestamps and source provenance are retained
verbatim; legacy rows with unknown run identity are explicitly unverified.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
from typing import Iterable, Iterator
from uuid import uuid4

import pandas as pd


BASE_COLUMNS = [
    "transformation_id", "source_id", "input_file", "output_file",
    "input_rows_or_shape", "output_rows", "description", "code_module",
    "source_vintage", "executed_at", "source_filename", "checksum_sha256",
    "retrieved_at", "provider_last_updated",
]
EVENT_COLUMNS = ["event_id", "run_id", "stage", "event_status"]
CURRENT_KEY = ["stage", "transformation_id", "source_id", "output_file"]
_CONTEXT: ContextVar[dict | None] = ContextVar("transformation_context", default=None)


def transformation_paths(root: str | Path) -> dict[str, Path]:
    """Return the current context's CSV paths, otherwise the project metadata."""
    root = Path(root).resolve()
    context = _CONTEXT.get()
    directory = context["directory"] if context and context["root"] == root else root / "metadata"
    return {"current": directory / "transformation_log.csv",
            "history": directory / "transformation_history.csv"}


def current_run_id(root: str | Path) -> str | None:
    context = _CONTEXT.get()
    return context["run_id"] if context and context["root"] == Path(root).resolve() else None


def _text(value) -> str:
    return "" if value is None or pd.isna(value) else str(value)


def _row(row: dict) -> dict[str, str]:
    return {str(key): _text(value) for key, value in row.items()}


def _execution_identity(row: dict) -> str:
    # Empty schema-extension cells do not change an existing event's identity.
    payload = {key: _text(value) for key, value in row.items()
               if key not in EVENT_COLUMNS and _text(value)}
    payload["stage"] = row["stage"]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def event_identity(row: dict) -> str:
    """Hash the entire immutable event, including run/stage/status metadata."""
    payload = {key: _text(value) for key, value in row.items() if key != "event_id" and _text(value)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def validate_event(row: dict) -> dict[str, str]:
    """Return a normalized event or reject altered payload/identity metadata."""
    row = _row(row)
    if not row.get("event_id") or not row.get("stage") or event_identity(row) != row["event_id"]:
        raise ValueError("Transformation event payload changed after recording")
    return row


def _legacy_stage(row: dict) -> str:
    identifier, module = row.get("transformation_id", ""), row.get("code_module", "")
    if identifier.startswith("version_b_"):
        return "finance_B"
    if identifier.startswith("version_c_"):
        cutoff = next((part.split("=", 1)[1] for part in row.get("source_vintage", "").split("|")
                       if part.startswith("information_cutoff_date=")), "unknown")
        return "finance_C:" + cutoff
    if "nine_constructions" in module or identifier == "nine_constructions_native_rows_v1":
        return "nine_constructions"
    if identifier == "variable_units_temporal_metadata_v1":
        return "variable_metadata"
    if "harmonization" in module or "src.features." in module or identifier.startswith("bps_5_plus_"):
        return "harmonization"
    if "cleaning" in module or row.get("source_id", "") not in {"", "multiple"}:
        return "cleaning"
    return "legacy_unknown"


def _read(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    return [_row(row) for row in pd.read_csv(path, dtype=str, keep_default_na=False).to_dict("records")]


def _normalize_existing(row: dict) -> dict:
    row = _row(row)
    if row.get("event_id"):
        return validate_event(row)
    row.update(stage=_legacy_stage(row), run_id="", event_status="legacy_import_unverified")
    row["event_id"] = event_identity(row)
    return row


def _frame(rows: list[dict]) -> pd.DataFrame:
    columns = BASE_COLUMNS + EVENT_COLUMNS
    columns += sorted({name for row in rows for name in row} - set(columns))
    return pd.DataFrame(rows, columns=columns).fillna("")


def _atomic_csv(path: Path, frame: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        frame.to_csv(temporary, index=False)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _write_lock(directory: Path) -> Iterator[None]:
    directory.mkdir(parents=True, exist_ok=True)
    lock = directory / ".transformation-events.lock"
    # Keep the tiny lock file: unlinking while a waiting writer holds its handle
    # can create a second inode/lock. The OS releases the lock after process death.
    with lock.open("a+b") as handle:
        if lock.stat().st_size == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("Another transformation metadata writer is active") from exc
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
                raise RuntimeError("Another transformation metadata writer is active") from exc
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _load_state(paths: dict[str, Path]) -> tuple[list[dict], list[dict]]:
    history = [_normalize_existing(row) for row in _read(paths["history"])]
    current = [_normalize_existing(row) for row in _read(paths["current"])]
    events = {}
    for row in history:
        existing = events.get(row["event_id"])
        if existing and {k: v for k, v in existing.items() if v} != {k: v for k, v in row.items() if v}:
            raise ValueError("Conflicting immutable transformation event records")
        events[row["event_id"]] = row
    for row in current:
        if row["event_id"] not in events:
            events[row["event_id"]] = row
        elif {k: v for k, v in events[row["event_id"]].items() if v} != {k: v for k, v in row.items() if v}:
            raise ValueError("Current transformation pointer disagrees with immutable history")
    return current, list(events.values())


@contextmanager
def transformation_run(root: str | Path, run_id: str, directory: str | Path | None = None) -> Iterator[dict[str, Path]]:
    """Route this run's events to a staged directory without publishing it.

    A supplied directory is seeded from accepted metadata once. On exceptions,
    staged evidence stays available for inspection; root metadata is untouched.
    A nested context for a different project is rejected to prevent misrouting.
    """
    root = Path(root).resolve()
    if not str(run_id).strip():
        raise ValueError("Transformation run ID must be explicit")
    outer = _CONTEXT.get()
    if outer is not None:
        raise RuntimeError("Nested transformation run contexts are unsupported")
    directory = Path(directory).resolve() if directory is not None else root / "metadata"
    if not directory.is_relative_to(root):
        raise ValueError("Transformation staging directory must stay within the project")
    accepted = transformation_paths(root)
    token = _CONTEXT.set({"root": root, "run_id": str(run_id), "directory": directory})
    try:
        paths = transformation_paths(root)
        with _write_lock(directory):
            if directory != root / "metadata":
                if paths["current"].exists() != paths["history"].exists():
                    raise ValueError("Incomplete transformation staging state")
                if not paths["current"].exists():
                    current, history = _load_state(accepted)
                    _atomic_csv(paths["history"], _frame(history))
                    _atomic_csv(paths["current"], _frame(current))
            else:
                current, history = _load_state(paths)
                _atomic_csv(paths["history"], _frame(history))
                _atomic_csv(paths["current"], _frame(current))
        yield paths
    finally:
        _CONTEXT.reset(token)


def record_transformations(root: str | Path, rows: Iterable[dict] | pd.DataFrame,
                           stage: str, *, active_source_ids: Iterable[str] | None = None,
                           replaced_source_ids: Iterable[str] = ()) -> pd.DataFrame:
    """Append distinct immutable events and advance only their stage-owned keys.

    Exact replay preserves the original event/run record. ``active_source_ids``
    can retire unconfigured sources from this stage's CURRENT view only; history
    and every other stage are retained. A complete replacement can retire obsolete
    method IDs for sources explicitly represented in this batch.
    A standalone call has an explicit new
    operation ID but makes no assertion of accepted database publication.
    """
    incoming = rows.to_dict("records") if isinstance(rows, pd.DataFrame) else list(rows)
    paths = transformation_paths(root)
    if not incoming:
        return _frame(_read(paths["current"]))
    if not str(stage).strip():
        raise ValueError("Transformation stage must be explicit")
    run_id = current_run_id(root) or "standalone_" + uuid4().hex
    with _write_lock(paths["current"].parent):
        current, history = _load_state(paths)
        known = {_execution_identity(row): row for row in history}
        additions = []
        for value in incoming:
            row = _row(value)
            if not row.get("transformation_id") or not row.get("executed_at"):
                raise ValueError("New transformation events require an ID and actual execution timestamp")
            # Callers cannot rewrite imported event metadata or choose success.
            row.update(stage=str(stage), run_id=run_id, event_status="recorded")
            identity = _execution_identity(row)
            row["event_id"] = event_identity(row)
            if identity in known:
                row = known[identity]
            else:
                known[identity] = row
                history.append(row)
            additions.append(row)
        keys = {tuple(row.get(column, "") for column in CURRENT_KEY) for row in additions}
        active = set(active_source_ids) if active_source_ids is not None else None
        replaced = set(replaced_source_ids).intersection(row.get("source_id") for row in additions)
        current = [row for row in current
                   if tuple(row.get(column, "") for column in CURRENT_KEY) not in keys
                   and not (row["stage"] == stage and row.get("source_id") in replaced)
                   and not (active is not None and row["stage"] == stage and row.get("source_id", "") not in active)]
        last_additions = {tuple(row.get(column, "") for column in CURRENT_KEY): row for row in additions}
        current.extend(last_additions.values())
        # Multiple exact input rows are one event; distinct executions stay in history.
        current = list({row["event_id"]: row for row in current}.values())
        _atomic_csv(paths["history"], _frame(history))
        _atomic_csv(paths["current"], _frame(current))
    return _frame(current)


def import_legacy_history(root: str | Path, rows: Iterable[dict] | pd.DataFrame) -> dict[str, int]:
    """Recover historical execution evidence without advancing current pointers.

    Keep recovery/Git provenance in a separate receipt: adding it to an original
    execution payload would change that event's identity. Unknown historical run
    IDs and acceptance remain unknown; this function never asserts publication.
    """
    incoming = rows.to_dict("records") if isinstance(rows, pd.DataFrame) else list(rows)
    paths = transformation_paths(root)
    with _write_lock(paths["current"].parent):
        current, history = _load_state(paths)
        known = {_execution_identity(row) for row in history}
        added = 0
        for value in incoming:
            row = _normalize_existing(value)
            identity = _execution_identity(row)
            if identity not in known:
                history.append(row)
                known.add(identity)
                added += 1
        _atomic_csv(paths["history"], _frame(history))
        _atomic_csv(paths["current"], _frame(current))
    return {"historical_events_added": added, "history_events": len(history), "current_events": len(current)}


def normalize_current_pointers(root: str | Path, *, dry_run: bool = False) -> dict:
    """Normalize legacy current duplicates without promoting recovered history.

    Only the existing CURRENT rows are candidates. Prefer the latest original
    timezone-qualified execution timestamp when every candidate has one; ties
    use original CSV order. Otherwise use the last original CSV row and report
    the ambiguity. Apply only inside a staged run, before validated publication.
    """
    root = Path(root).resolve()
    paths = transformation_paths(root)
    context = _CONTEXT.get()
    if not dry_run and (not context or context["root"] != root or context["directory"] == root / "metadata"):
        raise ValueError("Current-pointer normalization must run in a staged transformation context")

    def choose():
        current, history = _load_state(paths)
        groups: dict[tuple, list[dict]] = {}
        for row in current:
            groups.setdefault(tuple(row.get(column, "") for column in CURRENT_KEY), []).append(row)
        selected, ambiguous = [], []
        timestamp_groups = 0
        for key, candidates in groups.items():
            if len(candidates) == 1:
                selected.append(candidates[0])
                continue
            times = []
            for row in candidates:
                try:
                    stamp = pd.Timestamp(row.get("executed_at", ""))
                    times.append(stamp.tz_convert("UTC") if pd.notna(stamp) and stamp.tzinfo is not None else None)
                except (ValueError, TypeError):
                    times.append(None)
            if all(stamp is not None for stamp in times):
                index = max(range(len(candidates)), key=lambda position: (times[position], position))
                timestamp_groups += 1
            else:
                index = len(candidates) - 1
                ambiguous.append(dict(zip(CURRENT_KEY, key)) | {
                    "reason": "At least one original execution timestamp is absent, invalid, or lacks a timezone; last original CSV row selected",
                    "candidate_event_ids": [row["event_id"] for row in candidates],
                    "selected_event_id": candidates[index]["event_id"],
                })
            selected.append(candidates[index])
        receipt = {
            "before_count": len(current), "current_count": len(selected),
            "retired_pointer_count": len(current) - len(selected), "history_events": len(history),
            "timestamp_selected_groups": timestamp_groups,
            "ambiguous_keys": ambiguous,
            "selected_event_ids": [row["event_id"] for row in selected],
            "selection_policy": "Existing current rows only; latest original timezone-qualified executed_at; timestamp ties use last CSV order; incomplete timestamps use last CSV order with ambiguity reported",
            "historical_rows_promoted": False,
            "dry_run": dry_run,
        }
        return selected, history, receipt

    if dry_run:
        return choose()[2]
    with _write_lock(paths["current"].parent):
        selected, history, receipt = choose()
        _atomic_csv(paths["history"], _frame(history))
        _atomic_csv(paths["current"], _frame(selected))
    return receipt
