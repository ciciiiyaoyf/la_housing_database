"""One-command source refresh and rebuild of published analytical estimates."""

from __future__ import annotations

import argparse
from dataclasses import replace
from functools import partial
import json
import os
import shutil
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd
import yaml

from src.cleaning.zillow_history import validate_zillow_refresh_dates, zillow_history_policy
from src.common.config import ProjectConfig, load_config
from src.common.audit_publication import AuditMirrorPublicationError, assert_accepted_audit_mirrors, embed_audit, publication_lock, restore_audit_mirrors
from src.common.transformation_log import transformation_run
from src.common.finance_checkpoint import assert_no_pending_finance_checkpoints, finance_generated_checkpoint
from src.common.source_checkpoint import assert_no_pending_source_checkpoints
from src.common.io import append_csv, ensure_directories
from src.common.refresh_summary import read_source_report, source_issue_lines
from src.database import build_database
from src.ingestion.acs_summary import METHOD as ACS_SUMMARY_METHOD
from src.ingestion import bls_bulk
from src.validation.local_editions import GROUP, REASONS, use_local, verify_local_edition
from src.validation.retained_sources import LOCAL_STATUS, UNSELECTED_STATUS
from src.ingestion.bps_archive import previous_bps_failures
from src.housing_finance_monthly.pipeline import (
    main as monthly_finance_main,
    verify_version_a_freeze,
)
from src.pipeline import main as pipeline_main
from src.reporting import build_catalog_outputs, export_outputs
from src.reporting.variable_metadata import refresh_variable_metadata
from src.validation import run_qa

# Print the source summary once, alongside any finance actions.
general_pipeline_main = partial(pipeline_main, show_source_issues=False)


def _publish_finance_candidate(config, run_dir, run_id, paths, *, on_commit=None):
    """Accept integrated finance products and their audit in one DuckDB swap."""
    live = config.root / config.pipeline["database_path"]
    candidate = run_dir / "candidate.duckdb"
    publication = {"run_id": run_id, "published": False, "status": "building"}
    try:
        shutil.copy2(live, candidate)
        working = replace(config, pipeline={**config.pipeline, "database_path": str(candidate)})
        build_database(working)
        build_catalog_outputs(working)
        refresh_variable_metadata(working)
        qa = run_qa(working)
        errors = int(((qa.severity == "error") & (qa.failure_count > 0)).sum())
        if errors:
            raise RuntimeError("Integrated candidate failed structural QA; accepted database retained")
        export_outputs(working)
        verify_version_a_freeze(config.root)
        publication["audit"] = embed_audit(candidate, paths, run_id=run_id,
            validation={"qa_error_checks": errors, "scope": "integrated_finance_candidate"})
        os.replace(candidate, live)
        publication.update(published=True, status="succeeded")
        if on_commit is not None:
            on_commit()
        restore_audit_mirrors(config.root, live)
    except BaseException as exc:
        publication["status"] = "committed_mirror_recovery_required" if publication["published"] else "failed"
        publication["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        (run_dir / "publication.json").write_text(json.dumps(publication, indent=2) + "\n", encoding="utf-8")


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument(
        "--information-cutoff",
        help=(
            "Date-only Version C cutoff (YYYY-MM-DD). Defaults to today's UTC "
            "date and creates/reuses that append-only vintage."
        ),
    )
    command.add_argument(
        "--source", help=(
            "Optionally refresh a general source_id or group. Use local_editions for the "
            "five stored AHS, CDC and HUD-USPS editions. The zillow group selects county "
            "and ZIP prices and active rents. Existing finance B/C are retained "
            "automatically while their raw inputs conflict with the append-only policy."
        )
    )
    command.add_argument("--start-date", help="Optional supported-source start date")
    command.add_argument("--end-date", help="Optional supported-source end date")
    command.add_argument(
        "--local-file",
        help="Official local file for a supported manually imported source.",
    )
    command.add_argument("--skip-version-b", action="store_true")
    command.add_argument("--skip-version-c", action="store_true")
    inspection = command.add_mutually_exclusive_group()
    inspection.add_argument(
        "--check", action="store_true",
        help="Check database access and frozen inputs, and list known source actions; no downloads or rebuilds.",
    )
    inspection.add_argument(
        "--report", action="store_true",
        help="Show the latest recorded source results and reasons without opening DuckDB or downloading data.",
    )
    command.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
    )
    return command


def _date_only(value: str | None) -> str:
    if value is None:
        return datetime.now(timezone.utc).date().isoformat()
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("--information-cutoff must be exactly YYYY-MM-DD") from exc
    if parsed.isoformat() != value:
        raise ValueError("--information-cutoff must be exactly YYYY-MM-DD")
    return value


def _general_arguments(arguments: argparse.Namespace) -> list[str]:
    result = ["--stage", "refresh", "--log-level", arguments.log_level]
    for flag, value in (
        ("--source", arguments.source),
        ("--start-date", arguments.start_date),
        ("--end-date", arguments.end_date),
        ("--local-file", arguments.local_file),
    ):
        if value:
            result.extend([flag, value])
    return result


def _check_database_access(config: ProjectConfig) -> None:
    """Fail before acquisition if the existing research database is in use."""
    path = config.root / config.pipeline["database_path"]
    if not path.is_file():
        raise FileNotFoundError(
            f"Refresh requires an existing database: {path}. "
            "Follow docs/database_build_and_refresh.md to provision the workspace."
        )
    try:
        with duckdb.connect(str(path)) as connection:
            connection.execute("SELECT 1")
    except (duckdb.IOException, duckdb.ConnectionException) as exc:
        raise RuntimeError(
            "Cannot open the database for refresh. Exit DuckDB with .quit, stop "
            "the SQL UI and Data Browser, and close other database readers before retrying."
        ) from exc


def _existing_c_cutoff(root: Path, cutoff: str) -> bool:
    """Existing append-only partitions must be validated, never overwritten."""
    with (root / "config" / "version_c_monthly_rt.yaml").open(encoding="utf-8") as handle:
        settings = yaml.safe_load(handle)
    partition = f"information_cutoff_date={cutoff}"
    return any(
        (root / settings[name] / partition).exists()
        for name in ("output_root", "lineage_output_root")
    )


def _source_actions(config: ProjectConfig, source_filter: str | None) -> list[str]:
    """Surface failures and manual release checks left by the general pipeline."""
    selected = {source.source_id for source in config.selected_sources(source_filter)}
    if not selected:
        return []
    frame = read_source_report(config.root)
    if frame is None:
        return ["Source refresh report is missing; current releases are not verified."]
    actions = [
        f"{source_id}: missing from source refresh report"
        for source_id in sorted(selected - set(frame["source_id"]))
    ]
    actions.extend(source_issue_lines(frame.loc[frame.source_id.isin(selected)]))
    return actions


def _show_local_editions(report: pd.DataFrame | None) -> None:
    if report is None or "clean_refresh_status" not in report:
        return
    local = report.loc[report.clean_refresh_status.eq(LOCAL_STATUS)]
    if local.empty:
        return
    print(f"{len(local)} local editions verified. No newer provider releases checked for these sources.")
    for row in local.to_dict("records"):
        through = str(row.get("refreshed_clean_latest_observation", ""))[:10]
        print(f"  {row['source_id']} through {through}. {REASONS.get(row['source_id'], '')}")


def _show_source_report(root: Path) -> int:
    """Read a prior refresh report, including those from older installations."""
    try:
        report = read_source_report(root)
    except (OSError, ValueError) as exc:
        print(f"Cannot read the source report: {exc}", file=sys.stderr)
        return 1
    if report is None or "clean_refresh_status" not in report:
        print("No usable source report at metadata/source_refresh_status.csv.", file=sys.stderr)
        return 1
    statuses = report.clean_refresh_status
    success = statuses.isin(["verified_no_endpoint_regression", "new_clean_output_verified"])
    verified = success.sum()
    failed = statuses.eq("failed_retained_previous").sum()
    skipped = statuses.eq("retained_previous_not_refreshed").sum()
    partial = statuses.eq("partial_update_retained_history").sum()
    attempted = report.iloc[0].get("attempted_at", "")
    print(f"Previous refresh attempt {attempted}".rstrip() + " | No downloads performed by --report.")
    suffix = f" | {partial} updated with retained history" if partial else ""
    local = statuses.eq(LOCAL_STATUS)
    unselected = statuses.eq(UNSELECTED_STATUS)
    providers = len(report) - local.sum() - unselected.sum()
    if providers:
        print(f"{verified} of {providers} verified | {failed} retained after failure | {skipped} skipped and retained{suffix}.")
    _show_local_editions(report)
    if unselected.any():
        print(f"{unselected.sum()} unselected ACS tables retained. No provider update checked.")
    acs = report.source_id.str.fullmatch(r"census_acs_5year_b\d{5}") & ~unselected
    if acs.any() and "access_method" in report:
        matched = report.loc[acs & success]
        downloaded = matched.access_method.eq(ACS_SUMMARY_METHOD).sum()
        print(f"ACS five-year tables: {len(matched)} of {acs.sum()} verified | "
              f"{downloaded} via Census Summary Files.")
    labor = report.source_id.isin(bls_bulk.FILES)
    if labor.any() and "access_method" in report:
        matched = report.loc[labor & success]
        downloaded = matched.access_method.eq(bls_bulk.METHOD).sum()
        print(f"BLS industry CES and county LAUS: {len(matched)} of {labor.sum()} verified | "
              f"{downloaded} via BLS bulk files.")
    for index, row in report.iterrows():
        months = previous_bps_failures(root, row.to_dict())
        if months:
            report.at[index, "detail"] = f"Missing published months include {months}. See output/coverage/bps_archive_download.csv"
    for line in source_issue_lines(report, report_only=True):
        print(line)
    print("Source checks only. See metadata/system_refresh_run_log.csv for the database refresh result.")
    return 0


def _finance_history_policy_actions(
    config: ProjectConfig, arguments: argparse.Namespace,
) -> dict[str, str]:
    """Keep B/C fixed until their separate raw-input loader honors accepted history.

    Finance B/C currently read whole raw county-ZHVI vintages. Rebuilding them
    would apply historical provider revisions that the general append-only
    contract deliberately rejects. A source filter does not change those
    finance inputs, so this automatic hold applies to any integrated refresh.
    """
    if zillow_history_policy(config, "zillow_county_zhvi") != "append_only":
        return {}
    return {
        version: (
            f"Finance {version}: existing output retained because its raw Zillow "
            "input loader does not implement the accepted-history append-only policy. "
            "Rebuilding requires an explicit input-method adaptation; no finance "
            "values were recomputed."
        )
        for version, skipped in (("B", arguments.skip_version_b), ("C", arguments.skip_version_c))
        if not skipped
    }


def _preflight(config: ProjectConfig, arguments: argparse.Namespace) -> list[str]:
    validate_zillow_refresh_dates(
        config, arguments.source, arguments.start_date, arguments.end_date,
    )
    _check_database_access(config)
    assert_no_pending_finance_checkpoints(config.root, config.root / config.pipeline["database_path"])
    assert_no_pending_source_checkpoints(config.root, config.root / config.pipeline["database_path"])
    verify_version_a_freeze(config.root)
    selected = config.selected_sources(arguments.source)
    if arguments.source == GROUP and (arguments.start_date or arguments.end_date or arguments.local_file):
        raise ValueError("Local editions have fixed date ranges and do not accept a local file.")
    holds = config.pipeline.get("source_refresh_review_holds", {})
    actions = []
    for source in selected:
        if source.source_id in holds:
            actions.append(f"{source.source_id}: {holds[source.source_id]}")
        elif use_local(config, source.source_id, arguments.source):
            if arguments.check:
                verify_local_edition(config, source)
                print(f"Verified local {source.source_id} through {source.selected_end_date}. "
                      "No provider update checked.")
        elif not source.auto_download and not arguments.local_file:
            actions.append(f"{source.source_id}: {source.manual_reason or 'Official manual release check required.'}")
    actions.extend(_finance_history_policy_actions(config, arguments).values())
    return actions


def main(argv: list[str] | None = None) -> int:
    command = parser()
    arguments = command.parse_args(argv)
    if arguments.report:
        if arguments.source or arguments.local_file or arguments.start_date or arguments.end_date:
            command.error("--report reads the last recorded source report and takes no source filters.")
        return _show_source_report(load_config().root)
    try:
        cutoff = _date_only(arguments.information_cutoff)
    except ValueError as exc:
        command.error(str(exc))
    config = load_config()
    if arguments.check:
        try:
            actions = _preflight(config, arguments)
        except Exception as exc:
            print(f"Refresh preflight failed: {exc}", file=sys.stderr)
            return 1
        print(f"Database access and frozen Version A checks passed. Planned C cutoff: {cutoff}.")
        for action in actions:
            print(f"Action required: {action}")
        print("No data downloaded or rebuilt. See docs/database_build_and_refresh.md for every dataset's update schedule.")
        return 2 if actions else 0
    ensure_directories(config.root)
    started = datetime.now(timezone.utc)
    status = "succeeded"
    error = ""
    general_completed = False
    general_exit_code = None
    version_b_rebuilt = False
    version_b_action = "skipped" if arguments.skip_version_b else "not_started"
    version_c_action = "skipped" if arguments.skip_version_c else "not_started"
    integrated_completed = False
    version_a_action = "not_verified"
    actions: list[str] = []
    try:
        _preflight(config, arguments)
        finance_retention = _finance_history_policy_actions(config, arguments)
        version_a_action = "verified_frozen_not_rebuilt"
        print(f"Refreshing configured datasets; Version C information cutoff: {cutoff}.", flush=True)
        general_exit_code = general_pipeline_main(_general_arguments(arguments))
        if general_exit_code not in {0, 2}:
            try:
                actions = source_issue_lines(read_source_report(config.root, started))
            except (OSError, ValueError) as exc:
                print(f"Could not read the source report: {exc}", file=sys.stderr)
            raise RuntimeError(
                "General source refresh or analytical rebuild failed; see "
                "metadata/source_refresh_status.csv and metadata/pipeline_run_log.csv"
            )
        general_completed = True
        _show_local_editions(read_source_report(config.root, started))
        actions = _source_actions(config, arguments.source)
        if general_exit_code == 2 and not actions:
            actions.append(
                "General source refresh completed with action required; unresolved "
                "updates retained their accepted data. Detailed source actions were "
                "not available; inspect metadata/source_refresh_status.csv and "
                "metadata/pipeline_run_log.csv before treating all sources as current."
            )
        actions.extend(finance_retention.values())
        run_id = "integrated_refresh_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        run_dir = config.root / "output/refresh" / run_id
        run_dir.mkdir(parents=True, exist_ok=False)
        with publication_lock(config.root):
            # Recheck under the new lock: another run may have committed or
            # stopped after the general phase released its publication lock.
            live = config.root / config.pipeline["database_path"]
            assert_accepted_audit_mirrors(config.root, live)
            assert_no_pending_finance_checkpoints(config.root, live)
            assert_no_pending_source_checkpoints(config.root, live)
            with transformation_run(config.root, run_id, run_dir / "audit") as paths:
                build_b = "B" not in finance_retention and not arguments.skip_version_b
                c_stage = None
                if "C" not in finance_retention and not arguments.skip_version_c:
                    c_stage = "validate" if _existing_c_cutoff(config.root, cutoff) else "all"
                with finance_generated_checkpoint(config.root, run_dir, build_b=build_b,
                                                  build_c=c_stage == "all", cutoff=cutoff) as checkpoint:
                    if "B" in finance_retention:
                        version_b_action = "retained_pending_input_policy"
                    elif build_b:
                        if monthly_finance_main("B", ["--stage", "all"]) != 0:
                            raise RuntimeError("Version B rebuild failed")
                        version_b_rebuilt = True
                        version_b_action = "rebuilt"
                    if "C" in finance_retention:
                        version_c_action = "retained_pending_input_policy"
                    elif c_stage is not None:
                        if monthly_finance_main("C", ["--stage", c_stage, "--information-cutoff", cutoff]) != 0:
                            raise RuntimeError("Version C cutoff build failed")
                        version_c_action = "validated_existing_cutoff" if c_stage == "validate" else "built_new_cutoff"

                    if version_b_rebuilt or version_c_action == "built_new_cutoff":
                        _publish_finance_candidate(config, run_dir, run_id, paths, on_commit=checkpoint.mark_committed)
                    else:
                        # The general refresh already committed a validated data/audit
                        # snapshot. No subsequent writer should invalidate its mirrors.
                        verify_version_a_freeze(config.root)
        integrated_completed = True
        if actions:
            status = "completed_with_action_required"
        print(
            f"Refresh {status}. Frozen Version A is preserved; "
            f"general sources: {'completed_with_action_required' if general_exit_code == 2 else 'succeeded'}; "
            f"Version B: {version_b_action}; "
            f"Version C: {version_c_action}. See metadata/source_refresh_status.csv "
            "and metadata/system_refresh_run_log.csv. Fixed-edition and benchmark "
            "inputs remain at the documented vintages in the refresh schedule.",
            flush=True,
        )
    except (KeyboardInterrupt, SystemExit) as exc:
        status = "failed"
        error = f"Refresh interrupted: {type(exc).__name__}"
        print(error, file=sys.stderr)
        raise
    except Exception as exc:
        status = "failed"
        error = f"{type(exc).__name__}: {exc}"
        print(error, file=sys.stderr)
    finally:
        if actions:
            print("Sources and products requiring attention", file=sys.stderr)
            for action in actions:
                print(f"  {action}", file=sys.stderr)
        append_csv(
            config.root / "metadata" / "system_refresh_run_log.csv",
            [
                {
                    "started_at": started.isoformat(),
                    "completed_at": datetime.now(timezone.utc).isoformat(),
                    "information_cutoff_date": cutoff,
                    "source_filter": arguments.source,
                    "start_date": arguments.start_date,
                    "end_date": arguments.end_date,
                    "version_a_action": version_a_action,
                    "general_completed": general_completed,
                    "general_exit_code": general_exit_code,
                    "version_b_rebuilt": version_b_rebuilt,
                    "version_b_action": version_b_action,
                    "version_c_rebuilt": version_c_action == "built_new_cutoff",
                    "version_c_action": version_c_action,
                    "integrated_completed": integrated_completed,
                    "action_required_count": len(actions),
                    "action_required_detail": " | ".join(actions),
                    "status": status,
                    "error": error,
                }
            ],
        )
    return {"succeeded": 0, "completed_with_action_required": 2, "failed": 1}[status]


if __name__ == "__main__":
    raise SystemExit(main())
