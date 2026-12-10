"""Integrity checks for the three selected HSH flow families and their provenance."""
from __future__ import annotations

import hashlib
import json
import re
import duckdb
import pandas as pd

from src.common.config import ProjectConfig
from src.common.io import sha256_file
from src.cleaning.hsh_reports import PROVENANCE_COLUMNS
from src.cleaning.hsh_selected_flows import CATEGORIES, OUTPUT_COLUMNS, select_flow_cells
from src.database.hsh_reports import (
    ARTIFACT_DIRECTORY, DICTIONARY_TABLE, FLOWS, LEGACY_TABLES, REPORTS, SOURCE_ID,
    hsh_artifact_paths, hsh_selected_frames, hsh_source_enabled,
)

SELECTED_KEY = ["report_id", "page_number", "selection_index"]

def hsh_report_failures(config: ProjectConfig, fact: pd.DataFrame,
                        connection: duckdb.DuckDBPyConnection | None = None) -> pd.DataFrame:
    """Validate selected metrics, raw archive lineage, narrow schemas and DB output."""
    if not hsh_source_enabled(config):
        return pd.DataFrame()
    failures = []
    def fail(reason, detail="", report_id=""):
        failures.append({"failure_reason": reason, "source_id": SOURCE_ID,
                         "report_id": str(report_id), "detail": str(detail)})
    if "source_id" in fact and fact["source_id"].eq(SOURCE_ID).any():
        fail("hsh_provider_native_rows_in_analytical_fact")
    try:
        frames = hsh_selected_frames(config)
    except Exception as exc:
        fail("hsh_selected_artifacts_missing_or_invalid", exc)
        return pd.DataFrame(failures)
    reports, flows = frames[REPORTS], frames[FLOWS]
    for table, frame, key in ((REPORTS, reports, ["report_id"]), (FLOWS, flows, SELECTED_KEY)):
        if frame[key].isna().any().any() or frame.duplicated(key).any():
            fail("hsh_duplicate_or_missing_keys", table)
        if not frame["source_id"].eq(SOURCE_ID).all():
            fail("hsh_source_id_mismatch", table)
        for field in ("checksum_sha256", "source_filename", "source_vintage", "retrieved_at", "source_url"):
            if frame[field].isna().any() or frame[field].astype("string").str.strip().eq("").any():
                fail("hsh_missing_provenance", f"{table}.{field}")
        if not frame["checksum_sha256"].astype("string").str.fullmatch(r"[0-9a-f]{64}", na=False).all():
            fail("hsh_invalid_checksum", table)
        if pd.to_datetime(frame["retrieved_at"], utc=True, format="mixed", errors="coerce").isna().any():
            fail("hsh_invalid_retrieval_timestamp", table)
    if reports.empty:
        fail("hsh_empty_report_provenance")
    if not flows["selection_category"].isin(CATEGORIES).all():
        fail("hsh_selected_category_scope")
    if not flows["unit"].isin({"people", "households", "families"}).all():
        fail("hsh_selected_unit_scope")
    if not flows["extraction_status"].eq("selected_source_metric_machine_extracted").all():
        fail("hsh_selected_review_status")
    if not flows["evidence_kind"].isin({"table_cell", "page_text_span"}).all():
        fail("hsh_selected_evidence_kind")
    spans = flows["evidence_kind"].eq("page_text_span")
    coordinates = ["table_number", "row_number", "column_number", "bbox_x0", "bbox_top", "bbox_x1", "bbox_bottom"]
    if (flows.loc[spans, coordinates].notna().any().any()
            or flows.loc[~spans, ["table_number", "row_number", "column_number"]].isna().any().any()
            or flows.loc[~spans, ["source_text_start", "source_text_end"]].notna().any().any()):
        fail("hsh_selected_evidence_location")
    if flows["source_metric_label"].isna().any() or flows["source_metric_label"].astype("string").str.strip().eq("").any():
        fail("hsh_selected_missing_metric_label")
    geography = flows["geography_label"]
    labeled = geography.notna() & geography.astype("string").str.strip().ne("")
    if ((labeled & flows["geography_basis"].ne("provider_geography_label"))
            | (~labeled & flows["geography_basis"].ne("program_total_geography_not_explicit"))).any():
        fail("hsh_selected_geography_basis")
    start = pd.to_datetime(flows["period_start"], errors="coerce")
    end = pd.to_datetime(flows["period_end"], errors="coerce")
    parsed = flows["period_basis"].eq("explicit_source_month_range")
    if (start.notna().ne(end.notna()) | start.gt(end)
            | (parsed & (start.isna() | end.isna())) | (~parsed & (start.notna() | end.notna()))).any():
        fail("hsh_selected_period_evidence")
    if not reports.duplicated(["report_id"]).any():
        inherited = flows[PROVENANCE_COLUMNS + ["page_number"]].merge(
            reports[PROVENANCE_COLUMNS + ["page_count"]], on="report_id", how="left",
            suffixes=("_flow", "_report"), indicator=True)
        mismatch = inherited["_merge"].ne("both")
        for field in set(PROVENANCE_COLUMNS) - {"report_id"}:
            left, right = inherited[f"{field}_flow"], inherited[f"{field}_report"]
            mismatch |= ~(left.eq(right) | (left.isna() & right.isna()))
        if mismatch.any():
            fail("hsh_selected_report_provenance", int(mismatch.sum()))
        numbers = pd.to_numeric(inherited["page_number"], errors="coerce")
        if (numbers.isna() | numbers.lt(1) | numbers.mod(1).ne(0) | numbers.gt(inherited["page_count"])).any():
            fail("hsh_selected_page_range")
    _check_archive_inventory(config, reports, fail)
    _check_selection_evidence(config, reports, flows, fail)
    owned_connection = None
    if connection is None and config.pipeline.get("database_path"):
        path = config.root / config.pipeline["database_path"]
        if path.is_file():
            try:
                owned_connection = duckdb.connect(str(path), read_only=True)
                connection = owned_connection
            except Exception as exc:
                fail("hsh_database_unreadable", exc)
    try:
        if connection is not None:
            existing = {f"{schema}.{name}" for schema, name in connection.execute(
                "SELECT table_schema, table_name FROM information_schema.tables").fetchall()}
            for table in LEGACY_TABLES:
                if table in existing:
                    fail("hsh_broad_legacy_table_still_active", table)
            for table, frame in frames.items():
                try:
                    columns = [row[0] for row in connection.execute(f"DESCRIBE {table}").fetchall()]
                    if columns != list(frame.columns):
                        fail("hsh_database_selected_schema", table)
                        continue
                    connection.register("hsh_expected_selected_frame", frame)
                    try:
                        difference = connection.execute(
                            f"SELECT count(*) FROM ((SELECT * FROM {table} EXCEPT ALL SELECT * FROM hsh_expected_selected_frame) "
                            f"UNION ALL (SELECT * FROM hsh_expected_selected_frame EXCEPT ALL SELECT * FROM {table}))"
                        ).fetchone()[0]
                    finally:
                        connection.unregister("hsh_expected_selected_frame")
                    if difference:
                        fail("hsh_database_artifact_mismatch", f"{table}: {difference}")
                except Exception as exc:
                    fail("hsh_database_table_missing_or_schema_mismatch", f"{table}: {exc}")
            try:
                dictionary = connection.execute(f"SELECT * FROM {DICTIONARY_TABLE}").df()
                expected = {(table, field) for table, frame in frames.items() for field in frame.columns}
                if (set(zip(dictionary["table_name"], dictionary["field_name"])) != expected
                        or dictionary.duplicated(["table_name", "field_name"]).any()
                        or dictionary["analytical_variable_id"].notna().any()):
                    fail("hsh_database_dictionary_coverage")
            except Exception as exc:
                fail("hsh_database_dictionary_missing", exc)
    finally:
        if owned_connection is not None:
            owned_connection.close()
    return pd.DataFrame(failures)


def _check_selection_evidence(config, reports, flows, fail):
    """Recheck source cells/headers in the inactive cache, never copying them to DB."""
    directory = config.root / ARTIFACT_DIRECTORY
    try:
        qa = json.loads((directory / "selected_flow_qa.json").read_text(encoding="utf-8"))
        if (qa.get("source_id") != SOURCE_ID or qa.get("table") != FLOWS
                or qa.get("selected_rows") != len(flows)
                or qa.get("output_checksum_sha256") != sha256_file(directory / "selected_flows.parquet")):
            fail("hsh_selection_summary_or_checksum")
        for filename in ("reports.parquet", "pages.parquet", "cells.parquet"):
            if qa.get("input_checksums", {}).get(filename) != sha256_file(directory / filename):
                fail("hsh_selection_input_checksum", filename)
        coverage = qa["report_coverage"]
        by_number = {row["report_number"]: row for row in coverage}
        if len(by_number) != len(coverage) or set(by_number) != set(reports["report_number"]):
            fail("hsh_selection_report_coverage")
        for number, row in by_number.items():
            selected = flows.loc[flows["report_number"].eq(number)]
            counts = {category: int(selected["selection_category"].eq(category).sum()) for category in CATEGORIES}
            missing = [category for category, count in counts.items() if not count]
            status = "selected_metrics_present" if len(selected) else "no_reliably_recognized_selected_table_metrics"
            if (row.get("selected_rows") != len(selected) or row.get("category_rows") != counts
                    or row.get("missing_categories") != missing or row.get("status") != status):
                fail("hsh_selection_report_coverage", number)
        cells = pd.read_parquet(directory / "cells.parquet")
        pages = pd.read_parquet(directory / "pages.parquet")
        expected = select_flow_cells(cells, pages)
        pd.testing.assert_frame_equal(
            flows.sort_values(SELECTED_KEY).reset_index(drop=True),
            expected[OUTPUT_COLUMNS].sort_values(SELECTED_KEY).reset_index(drop=True),
            check_dtype=False,
        )
    except AssertionError as exc:
        fail("hsh_selected_source_evidence_mismatch", str(exc)[:1000])
    except Exception as exc:
        fail("hsh_selection_evidence_missing_or_invalid", exc)


def _check_archive_inventory(config: ProjectConfig, reports: pd.DataFrame, fail) -> None:
    inventory_path = config.root / "output/qa/hsh_quarterly_reports/inventory.json"
    manifest_path = config.root / "metadata/raw_file_manifest.csv"
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        if inventory.get("status") != "complete" or inventory.get("source_id") != SOURCE_ID:
            fail("hsh_discovery_not_complete")
        discovered_reports = inventory["reports"]
        if not isinstance(discovered_reports, list) or not discovered_reports:
            raise ValueError("discovered report list is empty")
        discovered = []
        for report in discovered_reports:
            if report.get("status") != "complete":
                fail("hsh_discovered_report_not_complete", report.get("report_number"))
            if not report.get("pdfs"):
                fail("hsh_discovered_report_has_no_archived_pdf", report.get("report_number"))
            observed_urls = report.get("discovered_pdf_urls")
            archived_urls = {str(pdf.get("download_url")) for pdf in report.get("pdfs", [])}
            failed_links = report.get("failed_pdf_urls", [])
            failed_urls = {str(item.get("download_url")) for item in failed_links}
            if len(failed_urls) != len(failed_links) or archived_urls.intersection(failed_urls):
                fail("hsh_duplicate_or_ambiguous_failed_pdf_link", report.get("report_number"))
            for failure in failed_links:
                if not _verified_obsolete_cover_failure(report, failure):
                    fail("hsh_unresolved_discovered_pdf_failure", failure.get("download_url"))
            if not isinstance(observed_urls, list) or set(observed_urls) != archived_urls | failed_urls:
                fail("hsh_discovered_pdf_url_coverage", report.get("report_number"))
            for pdf in report.get("pdfs", []):
                discovered.append((int(report["report_number"]), str(pdf["download_url"]), str(pdf["checksum_sha256"])))
        if len(discovered) != len(set(discovered)):
            fail("hsh_duplicate_discovered_pdf")
    except Exception as exc:
        fail("hsh_discovery_inventory_missing_or_invalid", exc)
        return
    try:
        manifest = pd.read_csv(manifest_path, dtype=str)
        archive = manifest.loc[manifest["source_id"].eq(SOURCE_ID) & manifest["artifact_role"].eq("quarterly_report_pdf")].copy()
        required = {"report_number", "download_url", "relative_path", "source_filename", "checksum_sha256", "retrieved_at", "byte_size"}
        if missing := required - set(archive.columns):
            raise ValueError(f"missing columns: {sorted(missing)}")
        archive["report_number"] = pd.to_numeric(archive["report_number"], errors="raise").astype(int)
        archive["_retrieved"] = pd.to_datetime(archive["retrieved_at"], utc=True, format="mixed", errors="raise")
        archive = archive.sort_values("_retrieved").drop_duplicates(["report_number", "download_url"], keep="last")
    except Exception as exc:
        fail("hsh_archive_manifest_missing_or_invalid", exc)
        return
    archived_keys = set(zip(archive["report_number"], archive["download_url"], archive["checksum_sha256"]))
    if set(discovered) != archived_keys:
        fail("hsh_discovery_archive_coverage", f"discovered={len(discovered)}, archived={len(archived_keys)}")
    extracted_keys = set(zip(reports["report_number"], reports["source_url"], reports["checksum_sha256"]))
    if extracted_keys != archived_keys or len(reports) != len(archive):
        fail("hsh_archive_extraction_coverage", f"extracted={len(reports)}, archived={len(archive)}")
    for record in archive.to_dict("records"):
        report_id = f"HSH_QR_{record['report_number']}_" + hashlib.sha256(record["download_url"].encode()).hexdigest()[:12]
        selected = reports.loc[reports["report_id"].eq(report_id)]
        if len(selected) != 1:
            fail("hsh_report_id_identity", report_id=report_id)
        else:
            for manifest_field, report_field in (("source_filename", "source_filename"), ("retrieved_at", "retrieved_at"), ("data_vintage", "source_vintage")):
                if str(selected.iloc[0][report_field]) != str(record.get(manifest_field, "")):
                    fail("hsh_report_manifest_provenance", report_field, report_id)
        path = (config.root / record["relative_path"]).resolve()
        if not path.is_relative_to(config.root.resolve() / "data"):
            fail("hsh_archive_path_outside_data", record["relative_path"], report_id)
            continue
        if not path.is_file():
            fail("hsh_archived_pdf_missing", record["relative_path"], report_id)
            continue
        if path.stat().st_size != int(record["byte_size"]) or sha256_file(path) != record["checksum_sha256"]:
            fail("hsh_archived_pdf_checksum_or_size", record["relative_path"], report_id)


def _verified_obsolete_cover_failure(report: dict, failure: dict) -> bool:
    """Allow only the two documented dead cover links with same-page full PDFs."""
    number = report.get("report_number")
    expected_pages = {20: 53, 21: 54}.get(number)
    if expected_pages is None:
        return False
    if (failure.get("http_status") not in {404, 410}
            or failure.get("artifact_role") != "obsolete_cover_pdf_link"
            or failure.get("anchor_role") != "image_only"
            or failure.get("anchor_contains_image") is not True
            or str(failure.get("anchor_text") or "").strip()
            or not failure.get("retrieved_at")):
        return False
    candidates = [pdf for pdf in report.get("pdfs", [])
                  if pdf.get("download_url") == failure.get("resolved_by_download_url")]
    if len(candidates) != 1:
        return False
    replacement = candidates[0]
    evidence = str(replacement.get("report_title_evidence_text") or "")
    return (
        replacement.get("verified_full_report") is True
        and replacement.get("anchor_role") == "text_link"
        and replacement.get("verified_report_number") == number
        and replacement.get("verified_pdf_page_count") == expected_pages
        and replacement.get("checksum_verified") is True
        and replacement.get("source_report_page_url") == report.get("source_report_page_url")
        and bool(report.get("source_report_page_url"))
        and replacement.get("report_title_evidence_page_number") in range(1, 9)
        and re.search(rf"quarterly\s*report\s*(?:no\.?|number|#)?\s*{number}\b", evidence, re.I) is not None
    )


def hsh_report_warnings(config: ProjectConfig) -> pd.DataFrame:
    """Expose verified obsolete cover-link failures separately from QA errors."""
    if not hsh_source_enabled(config):
        return pd.DataFrame()
    path = config.root / "output/qa/hsh_quarterly_reports/inventory.json"
    try:
        inventory = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return pd.DataFrame()  # The structural helper reports missing/invalid discovery.
    rows = []
    for report in inventory.get("reports", []):
        for failure in report.get("failed_pdf_urls", []):
            if _verified_obsolete_cover_failure(report, failure):
                rows.append({
                    "warning_reason": "hsh_obsolete_cover_pdf_link_unavailable",
                    "source_id": SOURCE_ID, "report_number": report["report_number"],
                    "download_url": failure["download_url"], "http_status": failure["http_status"],
                    "retrieved_at": failure["retrieved_at"],
                    "resolved_by_download_url": failure["resolved_by_download_url"],
                    "detail": "Published image-only cover link is unavailable; the same source page's full report was archived with verified report number, title and page count.",
                })
    return pd.DataFrame(rows)



def hsh_report_extraction_warnings(config: ProjectConfig) -> pd.DataFrame:
    """Surface incomplete selected-family coverage without retaining full text."""
    if not hsh_source_enabled(config):
        return pd.DataFrame()
    try:
        qa = json.loads((config.root / ARTIFACT_DIRECTORY / "selected_flow_qa.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return pd.DataFrame()  # Structural QA reports missing/invalid selection evidence.
    return pd.DataFrame([{
        "warning_reason": "hsh_selected_family_not_reliably_extracted",
        "source_id": SOURCE_ID, "report_number": report["report_number"],
        "selected_rows": report.get("selected_rows"),
        "missing_categories": "|".join(report.get("missing_categories", [])),
        "detail": "One or more requested flow families could not be reliably selected from this report. This is an extraction-coverage limitation, not a zero-valued observation.",
    } for report in qa.get("report_coverage", []) if report.get("missing_categories")])
