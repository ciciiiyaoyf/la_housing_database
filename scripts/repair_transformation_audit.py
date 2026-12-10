"""Recover truthful Git audit history and bind it to the accepted DuckDB.

Default invocation is read-only. --apply stages a metadata-only candidate and
publishes it after identity/audit checks. --recover-source-run selects a separate
whole-run checkpoint recovery operation, also read-only unless --apply is given.
Neither operation downloads data or refits forecasting models.
"""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.common.audit_publication import (
    AuditMirrorPublicationError, embed_audit, publication_lock,
    restore_audit_mirrors, verify_audit_mirrors,
)
from src.common.transformation_log import (
    import_legacy_history, normalize_current_pointers, transformation_run,
)


PROXY_METHODS = {
    "bps_5_plus_distributed_completion_lag_v1",
    "bps_5_plus_stock_flow_pipeline_v1",
}


def sha_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _row_identity(row: dict) -> str:
    return json.dumps({str(k): str(v) for k, v in row.items() if str(v) != ""},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def collect_git_history(root: Path) -> tuple[list[dict], list[dict], dict[str, bytes]]:
    """Read actual reachable Git versions; never synthesize missing old events."""
    prefix = ["git", "-c", f"safe.directory={root.as_posix()}", "-C", str(root)]
    revisions = subprocess.check_output(
        prefix + ["log", "--format=%H", "--", "metadata/transformation_log.csv"], text=True,
    ).splitlines()
    unique, receipts, archives = {}, [], {}
    for revision in revisions:
        if len(revision) != 40 or any(c not in "0123456789abcdef" for c in revision):
            raise ValueError("Unexpected Git revision identity")
        raw = subprocess.check_output(prefix + ["show", revision + ":metadata/transformation_log.csv"])
        frame = pd.read_csv(io.BytesIO(raw), dtype=str, keep_default_na=False)
        if not {"transformation_id", "source_id", "executed_at"}.issubset(frame):
            raise ValueError("Historical transformation log lacks its source identity fields")
        payload_ids = []
        for row in frame.to_dict("records"):
            identity = _row_identity(row)
            unique.setdefault(identity, row)
            payload_ids.append(sha_bytes(identity.encode("utf-8")))
        receipts.append({"git_revision": revision, "path": "metadata/transformation_log.csv",
                         "csv_sha256": sha_bytes(raw), "rows": len(frame),
                         "original_payload_sha256": payload_ids,
                         "interpretation": "Git records this payload; original run identity and publication success are not inferred"})
        archives[revision] = raw
    if not receipts:
        raise ValueError("No committed transformation history is available to recover")
    return list(unique.values()), receipts, archives


def accepted_refresh(root: Path) -> tuple[dict, bytes, bytes]:
    ledger_bytes = (root / "metadata/source_refresh_status.csv").read_bytes()
    ledger = pd.read_csv(io.BytesIO(ledger_bytes), dtype=str, keep_default_na=False)
    if "refresh_run_id" not in ledger or ledger.empty:
        raise ValueError("A completed accepted refresh ledger is required")
    run_ids = set(ledger.refresh_run_id)
    if len(run_ids) != 1:
        raise ValueError("Refresh ledger must identify exactly one accepted run")
    run_id = next(iter(run_ids))
    if not run_id or Path(run_id).name != run_id or any(c in run_id for c in "/\\:"):
        raise ValueError("Unsafe refresh run identifier")
    publication_path = (root / "output/refresh" / run_id / "publication.json").resolve()
    if not publication_path.is_relative_to(root / "output/refresh"):
        raise ValueError("Refresh publication escapes its expected directory")
    publication_bytes = publication_path.read_bytes()
    publication = json.loads(publication_bytes)
    if (publication.get("run_id") != run_id or publication.get("published") is not True
            or publication.get("status") not in {"succeeded", "completed_with_action_required"}
            or publication.get("qa_error_checks") != 0 or not publication.get("finished_at")):
        raise ValueError("The source refresh is not a verified zero-error accepted publication")
    if "clean_refresh_status" in ledger and ledger.clean_refresh_status.eq("not_started").any():
        raise ValueError("Source refresh still has unprocessed entries")
    return publication, ledger_bytes, publication_bytes


def canonical_identity(database: Path) -> dict:
    with duckdb.connect(str(database), read_only=True) as con:
        count, checksum = con.execute(
            "SELECT count(*),bit_xor(hash(f)) FROM analytics.fact_housing_observation f"
        ).fetchone()
    return {"count": count, "hash": str(checksum)}


def _require_accepted_or_legacy_database(database: Path) -> None:
    with duckdb.connect(str(database), read_only=True) as con:
        tables = {row[0] for row in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='metadata'"
        ).fetchall()}
    if ({"transformation_history", "transformation_publications"} & tables
            and "transformation_publication" not in tables):
        raise ValueError(
            "Database contains an unvalidated rebuild with retained audit history but no accepted publication. "
            "Run the validated refresh workflow; an inherited-QA metadata repair cannot certify new data."
        )


def repair(root: Path, *, apply: bool = False) -> dict:
    root = Path(root).resolve()
    live = root / "database/housing.duckdb"
    if not live.resolve().is_relative_to(root):
        raise ValueError("Accepted DuckDB path escapes the working project")
    if not live.is_file():
        raise FileNotFoundError("The accepted writable DuckDB must already be provisioned")
    context = publication_lock(root) if apply else nullcontext()
    with context:
        _require_accepted_or_legacy_database(live)
        publication, ledger_bytes, publication_bytes = accepted_refresh(root)
        current_path = root / "metadata/transformation_log.csv"
        if not current_path.resolve().is_relative_to(root):
            raise ValueError("Accepted audit path escapes the working project")
        current_bytes = current_path.read_bytes()
        current = pd.read_csv(io.BytesIO(current_bytes), dtype=str, keep_default_na=False)
        if not PROXY_METHODS.issubset(set(current.transformation_id)):
            raise ValueError("Current proxy method records remain absent; finish the dependent validated build before migration")
        history_rows, receipts, archives = collect_git_history(root)
        before = canonical_identity(live)
        plan = {
            "mode": "apply" if apply else "read_only_plan",
            "accepted_source_run_id": publication["run_id"],
            "accepted_source_publication_finished_at": publication["finished_at"],
            "accepted_source_publication_sha256": sha_bytes(publication_bytes),
            "source_refresh_ledger_sha256": sha_bytes(ledger_bytes),
            "prior_current_csv_sha256": sha_bytes(current_bytes),
            "prior_current_rows": len(current), "git_versions": len(receipts),
            "distinct_recovered_git_records": len(history_rows),
            "current_pointer_normalization": normalize_current_pointers(root, dry_run=True),
            "canonical_before": before,
            "source_data_changed": False, "models_refit": False,
            "original_historical_run_ids_known": False,
            "historical_import_status": "legacy_import_unverified",
            "limitations": ["Recovery includes only committed historical records plus current accepted local evidence.",
                            "Uncommitted deleted events cannot be recreated from Git.",
                            "A historical execution timestamp does not establish historical publication success.",
                            "Data QA is inherited explicitly from the accepted refresh; this migration changes audit metadata only."],
        }
        if not apply:
            return plan
        run_id = "audit_repair_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "_" + uuid4().hex[:8]
        run_dir = (root / "output/refresh" / run_id).resolve()
        if not run_dir.is_relative_to(root / "output/refresh"):
            raise ValueError("Repair output escaped the project refresh directory")
        run_dir.mkdir(parents=True, exist_ok=False)
        inputs = run_dir / "inputs"
        inputs.mkdir()
        (inputs / "transformation_log.csv").write_bytes(current_bytes)
        prior_history = root / "metadata/transformation_history.csv"
        if prior_history.exists():
            shutil.copy2(prior_history, inputs / prior_history.name)
        (inputs / "source_refresh_status.csv").write_bytes(ledger_bytes)
        (inputs / "accepted_refresh_publication.json").write_bytes(publication_bytes)
        archived_git = run_dir / "git_history"
        archived_git.mkdir()
        for revision, raw in archives.items():
            (archived_git / (revision + ".csv")).write_bytes(raw)
        (run_dir / "git_recovery_receipt.json").write_text(json.dumps(receipts, indent=2) + "\n", encoding="utf-8")
        report = plan | {"repair_run_id": run_id, "published": False, "status": "staging",
                         "started_at_utc": datetime.now(timezone.utc).isoformat()}
        candidate = run_dir / "candidate.duckdb"
        try:
            with transformation_run(root, run_id, directory=run_dir / "audit") as paths:
                report["import"] = import_legacy_history(root, history_rows)
                report["current_pointer_normalization"] = normalize_current_pointers(root)
                staged_current = pd.read_csv(paths["current"], dtype=str, keep_default_na=False)
                staged_history = pd.read_csv(paths["history"], dtype=str, keep_default_na=False)
                old_fields = list(current.columns)
                if set(old_fields) - set(staged_current) or set(old_fields) - set(staged_history):
                    raise ValueError("Migration lost original current audit fields")
                originals = {_row_identity(row) for row in current.to_dict("records")}
                selected = {_row_identity(row) for row in staged_current[old_fields].to_dict("records")}
                retained = {_row_identity(row) for row in staged_history[old_fields].to_dict("records")}
                if not selected.issubset(originals) or not originals.issubset(retained):
                    raise ValueError("Historical recovery rewrote original current evidence or promoted a recovered historical event")
                shutil.copy2(live, candidate)
                if canonical_identity(candidate) != before:
                    raise ValueError("Candidate data differs from accepted live data")
                report["embedded_publication"] = embed_audit(
                    candidate, paths, run_id=run_id, source_run_id=publication["run_id"],
                    validation={"qa_error_checks": 0,
                                "qa_warning_checks": publication.get("qa_warning_checks"),
                                "data_qa_basis": "Inherited zero-error accepted refresh; canonical identity preserved by metadata-only migration",
                                "data_qa_source_run_id": publication["run_id"],
                                "data_qa_source_publication_sha256": sha_bytes(publication_bytes),
                                "historical_events_status": "legacy_import_unverified",
                                "canonical_identity": before},
                )
            report["canonical_after_candidate"] = canonical_identity(candidate)
            if report["canonical_after_candidate"] != before or canonical_identity(live) != before:
                raise ValueError("Canonical observations changed during audit migration")
            if current_path.read_bytes() != current_bytes or (root / "metadata/source_refresh_status.csv").read_bytes() != ledger_bytes:
                raise ValueError("Accepted audit/source ledger changed concurrently; candidate was not published")
            os.replace(candidate, live)
            report["published"] = True
            report["status"] = "database_committed_mirrors_pending"
            restore_audit_mirrors(root, live)
            report["mirror_verification"] = verify_audit_mirrors(root, live)
            if not report["mirror_verification"]["matches_accepted_database"]:
                raise AuditMirrorPublicationError("Published audit mirrors do not match the accepted database")
            report["canonical_after"] = canonical_identity(live)
            if report["canonical_after"] != before:
                raise ValueError("Unexpected canonical identity change after publication")
            report["status"] = "succeeded"
        except BaseException as exc:
            report["error"] = f"{type(exc).__name__}: {exc}"
            report["status"] = (
                "database_committed_mirror_recovery_required" if report["published"] and isinstance(exc, AuditMirrorPublicationError)
                else "database_committed_postpublication_check_failed" if report["published"]
                else "failed_not_published"
            )
            raise
        finally:
            report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
            (run_dir / "repair_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return report


def _recover_source_run(root: Path, database: Path, run_id: str, *, apply: bool) -> dict:
    from src.common.source_checkpoint import recover_source_run
    return recover_source_run(root, database, run_id, apply=apply)


def recover_source_run(root: Path, run_id: str, *, apply: bool = False) -> dict:
    """Plan or apply ordered recovery of one unaccepted source-refresh run."""
    root = Path(root).resolve()
    if (not run_id or run_id in {".", ".."} or Path(run_id).name != run_id
            or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for character in run_id)):
        raise ValueError("Source recovery requires a safe run ID, not a path")
    live = root / "database/housing.duckdb"
    if not live.resolve().is_relative_to(root) or not live.is_file():
        raise ValueError("Source recovery requires the existing accepted project DuckDB")
    context = publication_lock(root) if apply else nullcontext()
    with context:
        result = _recover_source_run(root, live, run_id, apply=apply)
    return result | {"operation": "recover_source_run", "mode": "apply" if apply else "read_only_plan"}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Apply the selected audit migration or whole-run source recovery after verification")
    mode.add_argument("--recover-mirrors", action="store_true", help="Restore CSV audit mirrors from the already accepted DuckDB only")
    parser.add_argument("--recover-source-run", metavar="RUN_ID",
                        help="Plan recovery of every uncommitted source checkpoint for this run in reverse order; add --apply to restore verified backups")
    args = parser.parse_args(argv)
    if args.recover_source_run and args.recover_mirrors:
        parser.error("--recover-source-run and --recover-mirrors are separate recovery operations")
    if args.recover_source_run:
        result = recover_source_run(args.root, args.recover_source_run, apply=args.apply)
    elif args.recover_mirrors:
        with publication_lock(args.root):
            result = restore_audit_mirrors(args.root, args.root / "database/housing.duckdb")
    else:
        result = repair(args.root, apply=args.apply)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
