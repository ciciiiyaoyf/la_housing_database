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

from src.cleaning.zillow_history import validate_zillow_refresh_dates
from src.common.config import ProjectConfig, load_config
from src.common.audit_publication import assert_accepted_audit_mirrors, embed_audit, publication_lock, restore_audit_mirrors
from src.common.transformation_log import transformation_run
from src.common.finance_checkpoint import assert_no_pending_finance_checkpoints, finance_generated_checkpoint
from src.common.source_checkpoint import assert_no_pending_source_checkpoints
from src.common.io import append_csv, ensure_directories
from src.common.refresh_summary import _safe_text, read_source_report, source_issue_lines
from src.database.housing_finance import (
    VERSION_B_OBSERVATIONS, VERSION_C_OBSERVATIONS, VERSION_C_LINEAGE,
    has_stored_cutoff, stage_monthly_finance, verify_stored_cutoff,
)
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
from src.reporting.revisions import build_revision_report, show_revision_report
from src.reporting.variable_metadata import refresh_variable_metadata
from src.validation import run_qa

# Print the source summary once, alongside any finance actions.
general_pipeline_main = partial(pipeline_main, show_source_issues=False)


def _publish_finance_candidate(
    config, run_dir, run_id, paths, *, rebuild_b, append_cutoff, source_run_id, on_commit=None,
):
    """Accept integrated finance products and their audit in one DuckDB swap."""
    live = config.root / config.pipeline["database_path"]
    candidate = run_dir / "candidate.duckdb"
    publication = {"run_id": run_id, "published": False, "status": "building"}
    try:
        shutil.copy2(live, candidate)
        working = replace(config, pipeline={
            **config.pipeline, "database_path": str(candidate),
            "_accepted_database_path": str(live),
        })
        stage_monthly_finance(candidate, config.root, rebuild_b=rebuild_b, append_cutoff=append_cutoff)
        build_catalog_outputs(working)
        refresh_variable_metadata(working)
        qa = run_qa(working)
        errors = int(((qa.severity == "error") & (qa.failure_count > 0)).sum())
        if errors:
            raise RuntimeError("Integrated candidate failed structural QA; accepted database retained")
        export_outputs(working)
        verify_version_a_freeze(config.root)
        if config.pipeline.get("revision_report", False):
            publication["revisions"] = build_revision_report(live, candidate, run_dir, finance=True)
        publication["audit"] = embed_audit(candidate, paths, run_id=run_id, source_run_id=source_run_id,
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
            "and ZIP prices and active rents. B and C run after the selected refresh "
            "unless explicitly skipped."
        )
    )
    command.add_argument("--start-date", help="Optional supported-source start date")
    command.add_argument("--end-date", help="Optional supported-source end date")
    command.add_argument(
        "--local-file",
        help="Official local file for a supported manually imported source.",
    )
    command.add_argument("--skip-version-b", action="store_true", help="Keep the accepted Version B history.")
    command.add_argument("--skip-version-c", action="store_true", help="Keep existing Version C cutoffs only.")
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


def _source_run_id(report: pd.DataFrame | None) -> str:
    if report is None or "refresh_run_id" not in report or report.refresh_run_id.nunique() != 1:
        return ""
    return str(report.refresh_run_id.iloc[0])


def _show_integrated_report(root: Path, report: pd.DataFrame) -> None:
    """Never associate an older or unrelated finance result with these sources."""
    path = root / "metadata/system_refresh_run_log.csv"
    source_run = _source_run_id(report)
    if path.is_file() and source_run:
        try:
            log = pd.read_csv(path, dtype=str, keep_default_na=False)
        except (OSError, ValueError) as exc:
            print(f"Cannot read the matching integrated refresh result. {_safe_text(exc)}", file=sys.stderr)
            return
        required = {"source_run_id", "status", "version_a_action", "version_b_action",
                    "version_c_action", "information_cutoff_date"}
        if required.issubset(log):
            matching = log.loc[log.source_run_id.eq(source_run)]
            if len(matching) == 1:
                row = matching.iloc[0]
                show_revision_report(root, row.get("finance_run_id", ""))
                print(f"Integrated refresh {row['status']}. Version A: {row['version_a_action']}. "
                      f"Version B: {row['version_b_action']}. Version C: {row['version_c_action']} "
                      f"(cutoff {row['information_cutoff_date']}).")
                for version in ("B", "C"):
                    latest = row.get(f"version_{version.lower()}_latest_la_month")
                    if latest:
                        print(f"Version {version}, latest LA County month with any value: {latest}.")
                if row.get("finance_nmdb_action"):
                    print(_safe_text(row.finance_nmdb_action))
                if row.get("error"):
                    print(_safe_text(row.error))
                return
    print("Source checks only. See metadata/system_refresh_run_log.csv for the database refresh result.")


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
    if "clean_refresh_detail" in report:
        zillow = success & report.source_id.str.startswith("zillow_")
        for row in report.loc[zillow].itertuples():
            if str(row.clean_refresh_detail).startswith("Verified full release"):
                print(f"  {_safe_text(row.source_id)}  {_safe_text(row.clean_refresh_detail)}")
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
    show_revision_report(root, _source_run_id(report))
    _show_integrated_report(root, report)
    return 0


def _prepare_nmdb(root: Path, source_filter: str | None) -> str | None:
    """Check B's growth indicator separately. Keep a local-only selection offline."""
    from src.housing_finance_monthly.nmdb import load_nmdb, refresh_nmdb

    if source_filter is not None:
        try:
            load_nmdb(root)
            return None
        except FileNotFoundError:
            if source_filter == GROUP:
                raise
    return refresh_nmdb(root)


def _validate_stored_cutoff(config: ProjectConfig, cutoff: str) -> None:
    """Recheck an accepted DuckDB vintage if its local output files are absent."""
    from src.housing_finance_monthly.pipeline import _assert_qa, _qa_inputs
    from src.housing_finance_monthly.qa import monthly_finance_qa_results

    settings = yaml.safe_load((config.root / "config/version_c_monthly_rt.yaml").read_text(encoding="utf-8"))
    dictionary, catalog = _qa_inputs(config.root, settings)
    with duckdb.connect(str(config.root / config.pipeline["database_path"]), read_only=True) as con:
        observations, lineage = (
            con.execute(f"SELECT * FROM {table} WHERE information_cutoff_date = ?::DATE", [cutoff]).df()
            for table in (VERSION_C_OBSERVATIONS, VERSION_C_LINEAGE)
        )
        benchmark = con.execute("SELECT * FROM analytics.housing_finance_benchmark").df()
    summary, _ = monthly_finance_qa_results(
        observations, lineage, version="C", dictionary=dictionary,
        transformation_catalog=catalog, benchmark=benchmark,
    )
    _assert_qa(summary)


def _finance_coverage(database: Path, cutoff: str, *, include_b: bool, include_c: bool) -> dict[str, str]:
    """Summarize the published LA series without treating placeholder months as data."""
    coverage = {}
    with duckdb.connect(str(database), read_only=True) as con:
        tables = {row[0] for row in con.execute(
            "SELECT table_schema || '.' || table_name FROM information_schema.tables"
        ).fetchall()}
        for version, table, requested in (
            ("B", VERSION_B_OBSERVATIONS, include_b), ("C", VERSION_C_OBSERVATIONS, include_c),
        ):
            if not requested or table not in tables:
                continue
            restriction = " AND information_cutoff_date = ?::DATE" if version == "C" else ""
            latest = con.execute(
                f"SELECT max(month)::DATE FROM {table} WHERE county_fips='06037' "
                f"AND value IS NOT NULL{restriction}", [cutoff] if restriction else [],
            ).fetchone()[0]
            coverage[version] = latest.isoformat() if latest else "none"
    return coverage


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
    source_run = ""
    run_id = ""
    finance_nmdb_action = ""
    coverage = {}
    checkpoint = None
    actions: list[str] = []
    try:
        _preflight(config, arguments)
        version_a_action = "verified_frozen_not_rebuilt"
        print(f"Refreshing configured datasets; Version C information cutoff: {cutoff}.", flush=True)
        general_exit_code = general_pipeline_main(_general_arguments(arguments))
        if general_exit_code not in {0, 2}:
            try:
                attempted = read_source_report(config.root, started)
                source_run = _source_run_id(attempted)
                actions = source_issue_lines(attempted)
            except (OSError, ValueError) as exc:
                print(f"Could not read the source report: {exc}", file=sys.stderr)
            raise RuntimeError(
                "General source refresh or analytical rebuild failed; see "
                "metadata/source_refresh_status.csv and metadata/pipeline_run_log.csv"
            )
        general_completed = True
        report = read_source_report(config.root, started)
        source_run = _source_run_id(report)
        show_revision_report(config.root, source_run)
        _show_local_editions(report)
        actions = _source_actions(config, arguments.source)
        if general_exit_code == 2 and not actions:
            actions.append(
                "General source refresh completed with action required; unresolved "
                "updates retained their accepted data. Detailed source actions were "
                "not available; inspect metadata/source_refresh_status.csv and "
                "metadata/pipeline_run_log.csv before treating all sources as current."
            )
        run_id = "integrated_refresh_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        run_dir = config.root / "output/refresh" / run_id
        run_dir.mkdir(parents=True, exist_ok=False)
        with publication_lock(config.root):
            # Recheck under the new lock: another run may have committed or
            # stopped after the general phase released its publication lock.
            live = config.root / config.pipeline["database_path"]
            audit = assert_accepted_audit_mirrors(config.root, live)
            assert_no_pending_finance_checkpoints(config.root, live)
            assert_no_pending_source_checkpoints(config.root, live)
            if source_run or audit.get("matches_accepted_database"):
                # Preserve the source report's identity across both publications.
                with duckdb.connect(str(live), read_only=True) as con:
                    accepted = con.execute("SELECT source_run_id FROM metadata.transformation_publication").fetchall()
                if len(accepted) != 1 or not accepted[0][0] or (source_run and accepted[0][0] != source_run):
                    raise RuntimeError("The accepted source publication changed before the finance stage.")
                source_run = accepted[0][0]
            with transformation_run(config.root, run_id, run_dir / "audit") as paths:
                build_b = not arguments.skip_version_b
                if build_b:
                    try:
                        warning = _prepare_nmdb(config.root, arguments.source)
                    except FileNotFoundError as exc:
                        build_b = False
                        version_b_action = "missing_nmdb_input"
                        finance_nmdb_action = _safe_text(f"Finance B was not rebuilt. NMDB growth input unavailable. {exc}")
                    else:
                        if warning:
                            finance_nmdb_action = _safe_text(f"Finance B uses the accepted NMDB growth input. {warning}")
                    if finance_nmdb_action:
                        actions.append(finance_nmdb_action)
                c_stage = None
                append_cutoff = None
                if not arguments.skip_version_c:
                    with duckdb.connect(str(live), read_only=True) as con:
                        stored = has_stored_cutoff(con, cutoff)
                    if _existing_c_cutoff(config.root, cutoff):
                        c_stage = "validate"
                        if stored:
                            with duckdb.connect(str(live), read_only=True) as con:
                                verify_stored_cutoff(con, config.root, cutoff)
                    elif stored:
                        _validate_stored_cutoff(config, cutoff)
                        version_c_action = "validated_existing_cutoff"
                    else:
                        c_stage = "all"
                    if not stored:
                        append_cutoff = cutoff
                with finance_generated_checkpoint(config.root, run_dir, build_b=build_b,
                                                  build_c=append_cutoff is not None, cutoff=cutoff) as checkpoint:
                    if build_b:
                        print("Rebuilding Version B monthly history.", flush=True)
                        version_b_action = "failed"
                        if monthly_finance_main("B", ["--stage", "all"]) != 0:
                            raise RuntimeError("Version B rebuild failed")
                        version_b_rebuilt = True
                        version_b_action = "rebuilt"
                    if c_stage is not None:
                        operation = "Validating existing" if c_stage == "validate" else "Building new"
                        print(f"{operation} Version C cutoff {cutoff}.", flush=True)
                        version_c_action = "failed"
                        if monthly_finance_main("C", ["--stage", c_stage, "--information-cutoff", cutoff]) != 0:
                            raise RuntimeError(f"Version C cutoff {cutoff} failed during stage {c_stage}")
                        version_c_action = "validated_existing_cutoff" if c_stage == "validate" else "built_new_cutoff"

                    if version_b_rebuilt or append_cutoff:
                        _publish_finance_candidate(
                            config, run_dir, run_id, paths, rebuild_b=version_b_rebuilt,
                            append_cutoff=append_cutoff, source_run_id=source_run, on_commit=checkpoint.mark_committed,
                        )
                    else:
                        # The general refresh already committed a validated data/audit
                        # snapshot. No subsequent writer should invalidate its mirrors.
                        verify_version_a_freeze(config.root)
                if not (arguments.skip_version_b and arguments.skip_version_c):
                    coverage = _finance_coverage(
                        live, cutoff, include_b=not arguments.skip_version_b, include_c=not arguments.skip_version_c,
                    )
                    for version, latest in coverage.items():
                        print(f"Version {version}, latest LA County month with any value: {latest}.")
        integrated_completed = True
        show_revision_report(config.root, run_id)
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
        # Do not report a staged build as accepted after a failed QA or swap.
        if checkpoint is not None and not checkpoint.committed and status == "failed":
            if version_b_rebuilt:
                version_b_action = "rolled_back"
                version_b_rebuilt = False
            if version_c_action == "built_new_cutoff":
                version_c_action = "rolled_back"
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
                    "source_run_id": source_run,
                    "finance_run_id": run_id,
                    "version_b_latest_la_month": coverage.get("B", ""),
                    "version_c_latest_la_month": coverage.get("C", ""),
                    "finance_nmdb_action": finance_nmdb_action,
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
