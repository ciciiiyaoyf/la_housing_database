"""Publish one validated database after independent source refresh attempts."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import shutil

import duckdb

from src.cleaning.zillow_history import load_accepted_zillow_history, zillow_history_policy
from src.common.config import ProjectConfig
from src.common.audit_publication import assert_accepted_audit_mirrors, embed_audit, publication_lock, restore_audit_mirrors
from src.common.transformation_log import transformation_run
from src.common.finance_checkpoint import assert_no_pending_finance_checkpoints
from src.common.source_checkpoint import assert_no_pending_source_checkpoints, recover_source_run
from src.database import build_database
from src.database.housing_finance import retain_accepted_finance
from src.harmonization import build_analytical_outputs
from src.ingestion.discover import discover_sources
from src.refresh_sources import _Checkpoint, refresh_sources_independently
from src.reporting import build_catalog_outputs, export_outputs
from src.reporting.revisions import build_revision_report
from src.reporting.variable_metadata import refresh_variable_metadata
from src.validation import run_qa


def refresh_all_sources(config: ProjectConfig, source_filter: str | None = None,
                        start_date: str | None = None, end_date: str | None = None,
                        local_file: str | None = None):
    """Retain failed-source inputs, then validate a candidate before publication.

    Source-level failures are reported as actions only when their accepted
    generated inputs can be retained. Missing baselines, restoration failures,
    and combined structural QA failures remain fatal. An explicitly selected
    source/group is strict: any source requiring action prevents publication.
    Acquisition is selected, but combined outputs and QA use the full project.
    """
    with publication_lock(config.root):
        return _refresh_locked(config, source_filter, start_date, end_date, local_file)


def _refresh_locked(config, source_filter, start_date, end_date, local_file):
    logger = logging.getLogger("la_housing.refresh_all")
    policy = config.pipeline.get("source_refresh_failure_policy", "retain_accepted_continue")
    if policy != "retain_accepted_continue":
        raise ValueError(f"Unsupported source_refresh_failure_policy: {policy}")
    audit_policy = {"schema_version": 1, "history_policy": "preserve_recorded_events",
                    "current_policy": "stage_owned_pointers", "publication_policy": "embedded_with_validated_database"}
    if config.pipeline.get("transformation_audit", audit_policy) != audit_policy:
        raise ValueError("Unsupported transformation_audit policy; audit history and publication rules must not change silently")
    live = config.root / config.pipeline["database_path"]
    if not live.is_file():
        raise FileNotFoundError("All-source refresh requires an existing accepted DuckDB database.")
    # Check exclusive access before any downloads or generated-output changes.
    with duckdb.connect(str(live)) as connection:
        connection.execute("SELECT 1")
    audit_preflight = assert_accepted_audit_mirrors(config.root, live)
    finance_checkpoint_preflight = assert_no_pending_finance_checkpoints(config.root, live)
    source_checkpoint_preflight = assert_no_pending_source_checkpoints(config.root, live)
    # Compare coverage to the approved DuckDB history before any download.
    for source in config.selected_sources(source_filter):
        if zillow_history_policy(config, source.source_id) in {"append_only", "latest_verified_history"}:
            load_accepted_zillow_history(config, source.source_id)

    run_id = "refresh_independent_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run_dir = config.root / "output" / "refresh" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    audit_directory = run_dir / "audit"
    publication = {
        "run_id": run_id,
        "source_filter": source_filter,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "published": False,
        "status": "acquiring",
        "audit_authority": "Physical audit tables and embedded CSV bytes in the published DuckDB",
        "audit_staging_directory": str(audit_directory.relative_to(config.root)),
        "audit_preflight": audit_preflight,
        "finance_checkpoint_preflight": finance_checkpoint_preflight,
        "source_checkpoint_preflight": source_checkpoint_preflight,
    }
    try:
        with transformation_run(config.root, run_id, directory=audit_directory) as audit_paths:
            options = {key: value for key, value in dict(source_filter=source_filter,
                       start_date=start_date, end_date=end_date, local_file=local_file).items() if value is not None}
            discovery_options = {"source_filter": source_filter} if source_filter is not None else {}
            discover_sources(config, offline=False, **discovery_options)
            summary = refresh_sources_independently(config, **options)
            # Keep the source controller's public run-directory convention. Its
            # run ID normally inherits this context; injected callers may differ.
            run_dir = config.root / "output" / "refresh" / summary.run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            candidate = run_dir / "candidate.duckdb"
            if candidate.exists():
                raise FileExistsError(f"Candidate already exists; inspect the prior attempt: {candidate}")
            publication.update(run_id=summary.run_id, audit_run_id=run_id, status="building",
                accepted_sources=list(summary.accepted_ids), sources_requiring_action=list(summary.action_ids),
                verified_local_editions=list(getattr(summary, "local_ids", ())),
                failed_sources_retained=list(summary.failed_ids))
            if source_filter is not None and summary.action_ids:
                raise RuntimeError(
                    "Selected-source refresh requires action; the live database was not replaced: "
                    + ", ".join(summary.action_ids)
                )
            verified = len(set(summary.accepted_ids) - set(summary.action_ids))
            logger.info("Rebuilding from %s verified sources, %s verified local editions and %s pending actions.",
                        verified, len(publication["verified_local_editions"]), len(summary.action_ids))
            # Source request bounds must never truncate unrelated accepted
            # history in the combined database rebuild.
            with _Checkpoint(config.root, "_analytical_parquets", run_id=run_id):
                build_analytical_outputs(config)
                shutil.copy2(live, candidate)
                candidate_config = replace(config, pipeline={
                    **config.pipeline, "database_path": str(candidate),
                    "_accepted_database_path": str(live),
                })
                build_database(candidate_config)
            for period in getattr(summary, "retained_county_months", ()):
                from src.cleaning.bps_history import load_accepted_county_month
                original = load_accepted_county_month(config, period)
                rebuilt = load_accepted_county_month(candidate_config, period)
                if not rebuilt.equals(original):
                    raise RuntimeError(f"Retained county permits changed during rebuild for {period}")
            if zillow_history_policy(config, "zillow_county_zhvi") in {"append_only", "latest_verified_history"}:
                publication["retained_finance_rows"] = retain_accepted_finance(live, candidate)
            qa = run_qa(candidate_config)
            publication["qa_error_checks"] = int(((qa.severity == "error") & (qa.failure_count > 0)).sum())
            publication["qa_warning_checks"] = int(((qa.severity == "warning") & (qa.failure_count > 0)).sum())
            if publication["qa_error_checks"]:
                raise RuntimeError("Structural QA failed; the live database was not replaced.")
            # These steps must also complete against the candidate before replacing live.
            build_catalog_outputs(candidate_config)
            refresh_variable_metadata(candidate_config)
            export_outputs(candidate_config)
            if config.pipeline.get("revision_report", False):
                publication["revisions"] = build_revision_report(
                    live, candidate, run_dir, accepted_ids=summary.accepted_ids,
                    bounded=bool(start_date or end_date),
                )
            publication["audit_snapshot"] = embed_audit(candidate, audit_paths, run_id=run_id,
                source_run_id=summary.run_id,
                validation={"qa_error_checks": publication["qa_error_checks"],
                            "qa_warning_checks": publication["qa_warning_checks"]})
            # The only authoritative commit: data and audit live in this same file.
            os.replace(candidate, live)
            publication["published"] = True
            publication["status"] = "published_audit_mirror_recovery_required"
            restore_audit_mirrors(config.root, live)
            publication["audit_csv_mirrors_match_database"] = True
            publication["status"] = (
                "completed_with_action_required" if summary.action_ids else "succeeded"
            )
            logger.info("Database refresh %s: %s sources verified; %s local editions verified; %s retained pending action. "
                        "See metadata/source_refresh_status.csv.", publication["status"],
                        verified, len(publication["verified_local_editions"]), len(summary.action_ids))
    except BaseException as exc:
        publication["status"] = "published_audit_mirror_recovery_required" if publication["published"] else "failed"
        publication["error"] = f"{type(exc).__name__}: {exc}"
        if not publication["published"]:
            # Under the publication lock, undo only preparations from this run.
            # The recovery code also checks the durable DuckDB commit history.
            publication["recovery"] = recover_source_run(
                config.root, live, run_id, apply=True, allow_empty=True,
            )
        raise
    finally:
        publication["finished_at"] = datetime.now(timezone.utc).isoformat()
        (run_dir / "publication.json").write_text(
            json.dumps(publication, indent=2, default=str), encoding="utf-8"
        )
    return summary
