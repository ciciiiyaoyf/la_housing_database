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
from src.database import build_database
from src.harmonization import build_analytical_outputs
from src.ingestion.discover import discover_sources
from src.refresh_sources import refresh_sources_independently
from src.reporting import build_catalog_outputs, export_outputs
from src.reporting.variable_metadata import refresh_variable_metadata
from src.validation import run_qa


def refresh_all_sources(config: ProjectConfig, source_filter: str | None = None):
    """Retain failed-source inputs, then validate a candidate before publication.

    Source-level failures are reported as actions only when their accepted
    generated inputs can be retained. Missing baselines, restoration failures,
    and combined structural QA failures remain fatal. An explicitly selected
    source/group is strict: any source requiring action prevents publication.
    Acquisition is selected, but combined outputs and QA use the full project.
    """
    logger = logging.getLogger("la_housing.refresh_all")
    policy = config.pipeline.get("source_refresh_failure_policy", "retain_accepted_continue")
    if policy != "retain_accepted_continue":
        raise ValueError(f"Unsupported source_refresh_failure_policy: {policy}")
    live = config.root / config.pipeline["database_path"]
    if not live.is_file():
        raise FileNotFoundError("All-source refresh requires an existing accepted DuckDB database.")
    # Check exclusive access before any downloads or generated-output changes.
    with duckdb.connect(str(live)) as connection:
        connection.execute("SELECT 1")
    # A readable clean file cannot substitute for a missing authoritative
    # append-only history. Fail before acquisition instead of treating that
    # provisioning problem as a provider failure with a clean-file fallback.
    for source in config.selected_sources(source_filter):
        if zillow_history_policy(config, source.source_id) == "append_only":
            load_accepted_zillow_history(config, source.source_id)

    if source_filter is None:
        discover_sources(config, offline=False)
        summary = refresh_sources_independently(config)
    else:
        discover_sources(config, source_filter=source_filter, offline=False)
        summary = refresh_sources_independently(config, source_filter=source_filter)
    run_dir = config.root / "output" / "refresh" / summary.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    candidate = run_dir / "candidate.duckdb"
    if candidate.exists():
        raise FileExistsError(f"Candidate already exists; inspect the prior attempt: {candidate}")
    publication = {
        "run_id": summary.run_id,
        "source_filter": source_filter,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "accepted_sources": list(summary.accepted_ids),
        "sources_requiring_action": list(summary.action_ids),
        "failed_sources_retained": list(summary.failed_ids),
        "published": False,
        "status": "building",
    }
    try:
        if source_filter is not None and summary.action_ids:
            raise RuntimeError(
                "Selected-source refresh requires action; the live database was not replaced: "
                + ", ".join(summary.action_ids)
            )
        logger.info("Rebuilding from %s verified sources and %s retained source inputs.",
                    len(summary.accepted_ids), len(summary.action_ids))
        build_analytical_outputs(config)
        shutil.copy2(live, candidate)
        candidate_config = replace(config, pipeline={**config.pipeline, "database_path": str(candidate)})
        build_database(candidate_config)
        qa = run_qa(candidate_config)
        publication["qa_error_checks"] = int(((qa.severity == "error") & (qa.failure_count > 0)).sum())
        publication["qa_warning_checks"] = int(((qa.severity == "warning") & (qa.failure_count > 0)).sum())
        if publication["qa_error_checks"]:
            raise RuntimeError("Structural QA failed; the live database was not replaced.")
        # These steps must also complete against the candidate before replacing live.
        build_catalog_outputs(candidate_config)
        refresh_variable_metadata(candidate_config)
        export_outputs(candidate_config)
        os.replace(candidate, live)
        publication["published"] = True
        publication["status"] = (
            "completed_with_action_required" if summary.action_ids else "succeeded"
        )
        logger.info("Database refresh %s: %s sources verified; %s retained pending action. "
                    "See metadata/source_refresh_status.csv.", publication["status"],
                    len(summary.accepted_ids), len(summary.action_ids))
    except BaseException as exc:
        publication["status"] = "failed"
        publication["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        publication["finished_at"] = datetime.now(timezone.utc).isoformat()
        (run_dir / "publication.json").write_text(
            json.dumps(publication, indent=2, default=str), encoding="utf-8"
        )
    return summary
