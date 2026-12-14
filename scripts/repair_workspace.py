"""Inventory missing working products; optionally restore exact stored DuckDB tables.

Recovery alone never downloads data or replaces existing products. --validate
runs ordinary QA. --apply --refresh-available additionally runs the integrated
online refresh and checks the published workspace again.
"""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import traceback
from uuid import uuid4

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.common.audit_publication import publication_lock
from src.common.config import load_config
from src.common.finance_checkpoint import _inside, assert_no_pending_finance_checkpoints
from src.common.source_checkpoint import assert_no_pending_source_checkpoints

HUD_DIRECTORY = "data/restricted/hud_usps/active/"
# Exact general Parquet-to-DuckDB registrations in src/database/build.py.

FINAL_PRODUCTS = {
    "analytics.fact_housing_observation": "fact_housing_observation.parquet",
    "analytics.county_monthly_panel": "county_monthly_panel.parquet",
    "analytics.zip_monthly_panel": "zip_monthly_panel.parquet",
    "analytics.homebuying_cost_scenarios": "homebuying_cost_scenarios.parquet",
    "analytics.metro_monthly_controls": "metro_monthly_controls.parquet",
    "analytics.state_monthly_controls": "state_monthly_controls.parquet",
    "analytics.state_quarterly_panel": "state_quarterly_panel.parquet",
    "analytics.state_annual_controls": "state_annual_controls.parquet",
    "analytics.metro_quarterly_panel": "metro_quarterly_panel.parquet",
    "analytics.metro_quarterly_controls": "metro_quarterly_controls.parquet",
    "analytics.county_annual_controls": "county_annual_controls.parquet",
    "analytics.zcta_annual_controls": "zcta_annual_controls.parquet",
    "analytics.coc_annual_controls": "coc_annual_controls.parquet",
    "analytics.county_quarterly_controls": "county_quarterly_controls.parquet",
}

OPTIONAL_FINAL_PRODUCTS = {
    "analytics.nine_constructions": "nine_constructions.parquet",
    "analytics.macro_financial_monthly": "macro_financial_monthly.parquet",
    "analytics.comparable_county_monthly_analytics": "comparable_county_monthly_analytics.parquet",
    "analytics.zip_market_regime_quarterly": "zip_market_regime_quarterly.parquet",
    "analytics.la_zip_market_regime_summary_quarterly": "la_zip_market_regime_summary_quarterly.parquet",
    "analytics.la_zip_market_regime_transitions_quarterly": "la_zip_market_regime_transitions_quarterly.parquet",
}



def products(config):
    """Only registrations that store SELECT * from the corresponding Parquet."""
    result = {f"data/final/{filename}": table for table, filename in
              (FINAL_PRODUCTS | OPTIONAL_FINAL_PRODUCTS).items()}
    result["data/clean/geography.parquet"] = "metadata.geography"
    for source in config.selected_sources():
        sid = source.source_id
        if sid == "hsh_county_quarterly_reports":
            # HSH selection evidence binds original Parquet BYTES. Re-encoding
            # its DB projections cannot restore that evidence faithfully.
            continue
        filename = "redfin_zip_monthly_la_county" if sid == "redfin_zip_monthly" else sid
        result[f"data/clean/{filename}.parquet"] = "clean." + re.sub(r"[^a-z0-9_]", "_", sid.lower())
    if any(s.source_id == "ca_hdis_system_performance" for s in config.selected_sources()):
        result["data/interim/ca_hdis_system_performance_native.parquet"] = "raw.ca_hdis_system_performance"
        result["data/interim/ca_hdis_system_performance_dictionary.parquet"] = "metadata.ca_hdis_system_performance_dictionary"
    return result


def quoted(table):
    if not re.fullmatch(r"[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*", table):
        raise ValueError(f"Unexpected table identifier: {table}")
    return ".".join('"' + part + '"' for part in table.split("."))


def signature(con, source, parameters=None):
    parameters = parameters or []
    schema = [row[:2] for row in con.execute("DESCRIBE SELECT * FROM " + source, parameters).fetchall()]
    stats = con.execute("SELECT count(*), bit_xor(hash(t)), sum(hash(t)::HUGEINT) FROM " + source + " t", parameters).fetchone()
    return {"schema": schema, "rows": stats[0], "row_hash_xor": stats[1], "row_hash_sum": stats[2]}


def restore(con, root, relative, table, expected):
    destination = _inside(root, root / relative)
    if not relative.startswith(("data/final/", "data/clean/", "data/interim/")) or destination.suffix != ".parquet":
        raise ValueError("Restoration destination is not an allowed generated Parquet")
    if destination.exists():
        raise FileExistsError(f"Existing file preserved: {relative}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = _inside(root, destination.with_name("." + destination.name + "." + uuid4().hex + ".tmp"))
    try:
        con.execute(f"COPY {quoted(table)} TO ? (FORMAT PARQUET)", [str(temporary)])
        if signature(con, "read_parquet(?)", [str(temporary)]) != expected:
            raise ValueError("Restored schema, row count or logical row fingerprints differ")
        # Same-directory hard link atomically refuses an existing destination.
        os.link(temporary, destination)
        return hashlib.sha256(destination.read_bytes()).hexdigest()
    finally:
        temporary.unlink(missing_ok=True)


def supporting_inputs(config):
    """Inputs that cannot be manufactured from analytical table projections."""
    paths = {"metadata/raw_file_manifest.csv", "metadata/version_a_freeze_manifest.csv"}
    for section in config.pipeline.values():
        if isinstance(section, dict):
            paths.update(str(section[key]) for key in ("model_path", "frozen_parameters_path") if section.get(key))
    enabled = {s.source_id for s in config.selected_sources()}
    if "redfin_zip_monthly" in enabled:
        paths.add("data/interim/redfin_zip_monthly_observations.parquet")
    if "hsh_county_quarterly_reports" in enabled:
        paths.update("data/interim/hsh_quarterly_reports/" + name for name in
                     ("reports.parquet", "selected_flows.parquet", "pages.parquet", "cells.parquet", "selected_flow_qa.json"))
        paths.add("output/qa/hsh_quarterly_reports/inventory.json")
    if "hud_usps_ncwm_quarterly" in enabled:
        paths.update(HUD_DIRECTORY + name for name in
                     ("ca_county_quarterly.parquet", "la_tract_2020_quarterly.parquet", "la_postal_zip_county_part_quarterly.parquet"))
    return sorted(paths)


def run(config, *, apply=False, validate=False):
    root = config.root.resolve()
    report_dir = _inside(root, root / "output/qa" / ("workspace_recovery_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")))
    report_dir.mkdir(parents=True)
    report = dict(apply=apply, validation_requested=validate, products=[], issues=[],
                  validation={"status": "not_requested"}, report_directory=str(report_dir),
                  restoration_changes_database=False, restoration_changes_raw_files=False,
                  scope="General stored products, configured source files, referenced archives and supporting evidence; no provider downloads or finance B/C rebuild.")

    def issue(path, status, detail, category="workspace", severity="error"):
        report["issues"].append(dict(category=category, severity=severity, path=path, status=status, detail=str(detail)))

    database = _inside(root, root / config.pipeline["database_path"])
    connection = None
    blocked = False
    context = publication_lock(root) if apply or validate else nullcontext()
    try:
        with context:
            for guard in (assert_no_pending_source_checkpoints, assert_no_pending_finance_checkpoints):
                try:
                    guard(root, database)
                except Exception as exc:
                    blocked = True
                    issue("output/refresh", "pending_or_invalid_checkpoint", exc)
            tables = {}
            if database.is_file():
                try:
                    connection = duckdb.connect(str(database), read_only=True)
                    tables = {f"{s}.{t}": kind for s, t, kind in connection.execute(
                        "SELECT table_schema,table_name,table_type FROM information_schema.tables").fetchall()}
                except Exception as exc:
                    issue(str(database), "database_unreadable", exc)
            else:
                issue(str(database), "database_missing", "Provision the existing working database; no empty database was created.")

            print("Checking all registered working products...", flush=True)
            for relative, table in products(config).items():
                row = dict(path=relative, table=table, status="unchecked")
                report["products"].append(row)
                try:
                    path = _inside(root, root / relative)
                    physical = tables.get(table) == "BASE TABLE"
                    stored = signature(connection, quoted(table)) if physical else None
                    if stored is not None:
                        row["stored_signature"] = stored
                    if stored is not None and table in {"analytics.fact_housing_observation", "metadata.geography"} and not stored["rows"]:
                        row["status"] = "existing_empty_source" if path.is_file() else "missing_empty_source"
                        issue(relative, row["status"], "Stored source is empty; a matching empty file is not a usable baseline.")
                        continue
                    if path.is_file():
                        actual = signature(connection, "read_parquet(?)", [str(path)]) if connection else None
                        if actual is None:
                            raise ValueError("Cannot verify this file without the existing database")
                        if stored is not None and actual != stored:
                            row["status"] = "existing_differs_from_database"
                            issue(relative, row["status"], "Existing file preserved. Reconcile working and database versions before refreshing.")
                        else:
                            row["status"] = "existing_verified" if physical else "existing_readable_without_stored_table"
                            if not physical:
                                issue(relative, "stored_table_unavailable", table + " is not a physical stored table.")
                    elif path.exists():
                        raise ValueError("Destination exists but is not a regular file")
                    elif not physical:
                        row["status"] = "missing_not_recoverable"
                        issue(relative, row["status"], table + " is unavailable; provision its source inputs, then use a validated rebuild.")
                    else:
                        row["status"] = "missing_recoverable"
                except Exception as exc:
                    row["status"] = "inspection_failed"
                    issue(relative, row["status"], exc)

            # Inspect the complete batch before publishing any missing product.
            conflicts = any(r["status"] in {"existing_differs_from_database", "inspection_failed"} for r in report["products"])
            for row in report["products"]:
                if row["status"] != "missing_recoverable":
                    continue
                if not apply or blocked or conflicts:
                    issue(row["path"], "missing_recoverable", "Run --apply after resolving checkpoint/conflicting-file errors." if blocked or conflicts else "Available from stored DuckDB; use --apply.")
                    continue
                try:
                    print("Restoring " + row["path"], flush=True)
                    row["restored_file_sha256"] = restore(connection, root, row["path"], row["table"], row["stored_signature"])
                    row["status"] = "restored_verified"
                except Exception as exc:
                    row["status"] = "restoration_failed"
                    issue(row["path"], row["status"], exc)
            retained_detail = set()
            absent_detail = set()
            if connection and any(s.source_id == "hud_usps_ncwm_quarterly" for s in config.selected_sources()):
                from src.database.build import HUD_USPS_RESTRICTED_CLEAN_TABLES, retained_hud_usps_tables
                try:
                    retained_detail = {
                        HUD_DIRECTORY + HUD_USPS_RESTRICTED_CLEAN_TABLES[name]
                        for name in retained_hud_usps_tables(connection, config)
                    }
                    # Older projects can have just the canonical long series.
                    # No detail tables are added or removed in that case.
                    paths = {HUD_DIRECTORY + name for name in HUD_USPS_RESTRICTED_CLEAN_TABLES.values()}
                    if (not retained_detail and not any((root / p).exists() for p in paths)
                            and any(r["table"] == "clean.hud_usps_ncwm_quarterly"
                                    and r["status"] in {"restored_verified", "existing_verified"}
                                    and r["stored_signature"]["rows"] for r in report["products"])):
                        absent_detail = paths
                except (ValueError, OSError, duckdb.Error) as exc:
                    issue(HUD_DIRECTORY, "invalid_hud_baseline", exc)
            if connection:
                connection.close()
                connection = None

            for relative in supporting_inputs(config):
                try:
                    path = _inside(root, root / relative)
                    if not path.is_file() and relative in retained_detail:
                        issue(relative, "retained_in_database",
                              "Missing separate restricted file. Its accepted table is retained inside DuckDB only.",
                              severity="warning")
                    elif not path.is_file() and relative in absent_detail:
                        issue(relative, "detail_unavailable",
                              "Verified long observations only. No separate restricted detail file or table is available.",
                              severity="warning")
                    elif not path.is_file():
                        issue(relative, "missing_supporting_input", "Provision the matching original input/evidence; it cannot be invented from analytical rows.")
                    elif path.suffix == ".json":
                        json.loads(path.read_text(encoding="utf-8"))
                    elif path.suffix == ".parquet":
                        import pyarrow.parquet as pq
                        pq.ParquetFile(path)  # header/schema readability; full checks follow in QA
                except Exception as exc:
                    issue(relative, "invalid_supporting_input", exc)

            # Inventory every manifest reference, not just the first absent archive.
            for manifest_name, checksum in [("raw_file_manifest.csv", "checksum_sha256"), ("version_a_freeze_manifest.csv", "sha256")]:
                manifest = root / "metadata" / manifest_name
                if not manifest.is_file():
                    continue
                try:
                    frame = pd.read_csv(manifest, dtype=str, keep_default_na=False)
                    for record in frame.drop_duplicates("relative_path").to_dict("records"):
                        relative = record["relative_path"]
                        if not relative:
                            continue
                        try:
                            path = _inside(root, root / relative)
                            if not path.is_file():
                                issue(relative, "missing_manifest_file", "Restore the original file and matching manifest; archived vintages are immutable.", "manifest")
                            elif checksum == "sha256" and hashlib.sha256(path.read_bytes()).hexdigest() != record[checksum]:
                                issue(relative, "frozen_checksum_mismatch", "Preserve existing work; restore the exact accepted frozen bytes.", "manifest")
                        except Exception as exc:
                            issue(relative, "invalid_manifest_file", exc, "manifest")
                except Exception as exc:
                    issue(str(manifest), "invalid_manifest", exc, "manifest")

            if validate:
                prerequisites = [r for r in report["products"] if r["path"].startswith("data/final/") or r["path"] == "data/clean/geography.parquet"]
                usable = {"existing_verified", "restored_verified"}
                if blocked or any(r["status"] not in usable for r in prerequisites):
                    report["validation"] = {"status": "blocked_by_input_errors", "complete": False}
                else:
                    print("Running full pipeline QA; all reported failure checks will be listed...", flush=True)
                    try:
                        from src.validation import run_qa
                        summary = run_qa(config, raise_on_error=False)
                        failed = summary.loc[summary.failure_count.gt(0)]
                        for record in failed.to_dict("records"):
                            issue(record["check_id"], "qa_failure", record.get("detail", "") + f" ({record['failure_count']} failing rows)", "validation", record["severity"])
                        report["validation"] = dict(status="completed", complete=True,
                            error_checks=int(((failed.severity == "error")).sum()),
                            warning_checks=int(((failed.severity == "warning")).sum()),
                            quality_tables_updated=True)
                    except Exception as exc:
                        report["validation"] = dict(status="incomplete_runtime_error", complete=False)
                        issue("pipeline_validation", "validation_incomplete", exc, "validation")
                        (report_dir / "validation_traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
    except Exception as exc:
        issue("workspace", "operation_failed", exc)
    finally:
        if connection:
            connection.close()

    report["restored_files"] = sum(r["status"] == "restored_verified" for r in report["products"])
    report["error_count"] = sum(r["severity"] == "error" for r in report["issues"])
    report["status"] = "action_required" if report["error_count"] else "checks_completed"
    report["limitations"] = "Restores existing stored versions, not newer releases or byte-identical Parquet encodings. Raw archive contents are not all rehashed; finance B/C readiness is outside this scan. Blocked/incomplete validation is not a pass."
    content = json.dumps(report, indent=2, default=str) + "\n"
    (report_dir / "report.json").write_text(content, encoding="utf-8")
    issues = pd.DataFrame(report["issues"], columns=["category", "severity", "path", "status", "detail"])
    issues.to_csv(report_dir / "issues.csv", index=False)
    pd.DataFrame(report["products"]).to_csv(report_dir / "products.csv", index=False)
    # Each dated receipt remains intact; these are convenient current summaries.
    (root / "output/qa/workspace_recovery_latest.json").write_text(content, encoding="utf-8")
    issues.to_csv(root / "output/qa/workspace_recovery_issues.csv", index=False)
    print(f"Restored: {report['restored_files']} | Unresolved errors/actions: {report['error_count']}")
    if not issues.empty:
        print(issues[["severity", "path", "status"]].to_string(index=False))
    print("Full issue list: output/qa/workspace_recovery_issues.csv")
    print("Receipt: " + str(report_dir / "report.json"))
    return report


def refresh_blockers(config, report):
    """Only defer missing products owned by active public acquisition steps."""
    from src.ingestion.refresh import _provider_review_holds

    holds = _provider_review_holds(config)
    eligible = {s.source_id for s in config.selected_sources() if s.auto_download and s.source_id not in holds}
    expected = set()
    if "ca_hdis_system_performance" in eligible:
        expected.update({
            "data/clean/ca_hdis_system_performance.parquet",
            "data/interim/ca_hdis_system_performance_native.parquet",
            "data/interim/ca_hdis_system_performance_dictionary.parquet",
        })
    if "lahsa_pit_coc_2026" in eligible:
        expected.add("data/clean/lahsa_pit_coc_2026.parquet")
    if "hsh_county_quarterly_reports" in eligible:
        expected.update(path for path in supporting_inputs(config)
                        if path.startswith(("data/interim/hsh_quarterly_reports/", "output/qa/hsh_quarterly_reports/")))
    if "redfin_zip_monthly" in eligible:
        expected.add("data/clean/redfin_zip_monthly_la_county.parquet")
        expected.add("data/interim/redfin_zip_monthly_observations.parquet")
    return [r for r in report["issues"] if r["severity"] == "error" and not (
        r["status"] in {"missing_not_recoverable", "missing_supporting_input"} and r["path"] in expected
    )]


def update_workspace(config):
    """Restore first, release the recovery lock, then use normal publication safeguards."""
    from src.system_refresh import main as refresh

    before = run(config, apply=True)
    blockers = refresh_blockers(config, before)
    if blockers:
        print("Refresh stopped before downloads. Resolve these files or checkpoints first:")
        for row in blockers:
            print(f"  {row['path']}  {row['detail']}")
        return 1
    print("Starting the integrated provider refresh. Missing public inputs require successful acquisition.", flush=True)
    status = refresh([])
    if status not in (0, 2):
        print("Refresh failed. Stop before modeling. Inspect metadata/source_refresh_status.csv and output/qa/qa_failures.csv.")
        return 1
    after = run(config, validate=True)
    if after["error_count"] or not after["validation"].get("complete"):
        print("Post-refresh checks failed. Stop before modeling.")
        return 1
    if status == 2:
        print("Validation passed with source actions. Review metadata/source_refresh_status.csv for retained inputs.")
    else:
        print("Refresh and validation passed.")
    return status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--apply", action="store_true", help="Restore missing allowed products; never overwrite existing files")
    parser.add_argument("--validate", action="store_true", help="Run full QA after required products are verified; updates normal QA reports/quality tables")
    parser.add_argument("--refresh-available", action="store_true",
                        help="With --apply, download available updates, publish through structural QA and recheck the workspace.")
    args = parser.parse_args(argv)
    if args.refresh_available:
        if not args.apply or args.root.resolve() != ROOT:
            parser.error("--refresh-available requires --apply in this project")
        return update_workspace(load_config(ROOT))
    report = run(load_config(args.root.resolve()), apply=args.apply, validate=args.validate)
    return 1 if report["error_count"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
