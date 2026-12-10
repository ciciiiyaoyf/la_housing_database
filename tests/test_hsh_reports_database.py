"""Selected HSH database tables preserve evidence without broad PDF payloads."""
from __future__ import annotations

import hashlib
import json

import duckdb
import pandas as pd
import pytest

from src.cleaning.hsh_reports import PROVENANCE_COLUMNS
from src.cleaning.hsh_selected_flows import CATEGORIES, clean_hsh_selected_flows
from src.common.config import ProjectConfig, SourceConfig
from src.database.hsh_reports import (
    ARTIFACT_DIRECTORY, DICTIONARY_TABLE, FLOWS, LEGACY_TABLES, REPORTS, SOURCE_ID,
    hsh_artifact_paths, register_hsh_report_tables,
)
from src.validation.hsh_reports import (
    hsh_report_failures, hsh_report_warnings, hsh_report_extraction_warnings,
    _verified_obsolete_cover_failure,
)

def _fixture(root, report_number=32):
    source = SourceConfig(source_id=SOURCE_ID, provider="Fixture official provider", dataset_name="Fixture reports",
        source_page_url="https://example.gov/reports", download_url="https://example.gov/reports",
        native_frequency="mixed_reported_periods", geography_levels=("provider_native",), file_format="pdf", key_variables=())
    config = ProjectConfig(root=root, verified_at="2026-10-01", sources=(source,), pipeline={},
                           variables=(), geographies=(), crosswalk_version="fixture")
    raw = root / "data/raw/hsh_reports/fixture.pdf"
    raw.parent.mkdir(parents=True)
    payload = b"%PDF-1.4 Synthetic archive integrity fixture"
    raw.write_bytes(payload)
    original_filename = f"123_QR{report_number}_FullReport.pdf"
    url = "https://example.gov/reports/" + original_filename
    report_id = f"HSH_QR_{report_number}_" + hashlib.sha256(url.encode()).hexdigest()[:12]
    provenance = {
        "source_id": SOURCE_ID, "report_id": report_id, "report_number": report_number,
        "checksum_sha256": hashlib.sha256(payload).hexdigest(), "source_filename": raw.name,
        "original_filename": original_filename, "source_vintage": "2026-10-01",
        "retrieved_at": "2026-10-01T00:00:00+00:00", "source_url": url,
        "source_report_page_url": f"https://example.gov/reports/{report_number}",
        "source_publication_date": None, "data_vintage_basis": "retrieval_date",
    }
    matrix = [
        ["Countywide Outreach System", "Number of individuals newly engaged during reporting period",
         "Number of individuals who entered interim housing",
         "Number of individuals who are placed in permanent housing", "Number of individuals initiated contact"],
        ["Total", " 0012 ", "N/A", "40", "999"],
        ["SPA 1", "4", "3", "5", "300"],
    ]
    cells = []
    for row, values in enumerate(matrix, 1):
        for column, text in enumerate(values, 1):
            cells.append({**provenance, "page_number": 1, "table_number": 1, "row_number": row, "column_number": column,
                "source_text": text, "bbox_x0": 0., "bbox_top": 0., "bbox_x1": 10., "bbox_bottom": 10.,
                "extraction_method": "fixture", "extraction_status": "machine_extracted_unreviewed"})
    directory = root / ARTIFACT_DIRECTORY
    directory.mkdir(parents=True)
    reports = pd.DataFrame([{**provenance, "source_report_title": f"Quarterly Report {report_number}", "page_count": 2 if report_number == 4 else 1,
                             "pdf_metadata_json": '{"unrelated": "excluded"}', "table_count": 1}])
    pages = pd.DataFrame([{**provenance, "page_number": 1,
        "source_text": "Performance Data\nJuly 2024 - December 2024\nUnrelated full page text stays in cache.",
        "extraction_method": "fixture"}])
    if report_number == 4:
        pages = pd.concat([pages, pd.DataFrame([{**provenance, "page_number": 2,
            "source_text": "Unrelated narrative.\nB3 Partner with Cities to Expand Rapid Re-Housing\n17 households have been housed\nMore unrelated prose.",
            "extraction_method": "fixture"}])], ignore_index=True)
    reports.to_parquet(directory / "reports.parquet", index=False)
    pages.to_parquet(directory / "pages.parquet", index=False)
    pd.DataFrame(cells).to_parquet(directory / "cells.parquet", index=False)
    flows = clean_hsh_selected_flows(directory, directory / "selected_flows.parquet")
    manifest_record = {**provenance, "artifact_role": "quarterly_report_pdf", "download_url": url,
        "relative_path": raw.relative_to(root).as_posix(), "byte_size": len(payload), "data_vintage": provenance["source_vintage"]}
    (root / "metadata").mkdir(exist_ok=True)
    pd.DataFrame([manifest_record]).to_csv(root / "metadata/raw_file_manifest.csv", index=False)
    inventory = {"source_id": SOURCE_ID, "status": "complete", "reports": [{
        "report_number": report_number, "status": "complete", "discovered_pdf_urls": [url], "pdfs": [manifest_record]}]}
    inventory_path = root / "output/qa/hsh_quarterly_reports/inventory.json"
    inventory_path.parent.mkdir(parents=True)
    inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
    return config, {REPORTS: reports, FLOWS: flows}, hsh_artifact_paths(config), inventory_path

def _schemas(connection):
    connection.execute("CREATE SCHEMA IF NOT EXISTS raw")
    connection.execute("CREATE SCHEMA IF NOT EXISTS metadata")

def test_selected_hsh_registration_recreates_narrow_tables_and_drops_legacy(tmp_path):
    config, frames, _, _ = _fixture(tmp_path)
    with duckdb.connect() as connection:
        _schemas(connection)
        connection.execute("CREATE TABLE raw.unrelated_source AS SELECT 7 AS value")
        for table in LEGACY_TABLES:
            connection.execute(f"CREATE TABLE {table} AS SELECT 'unrelated full payload' AS source_text")
        for _ in range(2):
            counts = register_hsh_report_tables(connection, config)
            assert counts[FLOWS] == 6 and counts[REPORTS] == 1
            assert hsh_report_failures(config, pd.DataFrame(), connection).empty
            actual = {f"{schema}.{table}" for schema, table in connection.execute(
                "SELECT table_schema, table_name FROM information_schema.tables").fetchall()}
            assert not set(LEGACY_TABLES) & actual
            assert connection.execute("SELECT value FROM raw.unrelated_source").fetchone()[0] == 7
            assert connection.execute(f"SELECT selected_flow_count FROM {REPORTS}").fetchone()[0] == 6
            assert set(connection.execute(f"SELECT DISTINCT selection_category FROM {FLOWS}").df().iloc[:, 0]) == set(CATEGORIES)
            assert connection.execute(f"SELECT reported_value FROM {FLOWS} WHERE value IS NULL").fetchone()[0] == "N/A"
            report_fields = {row[0] for row in connection.execute(f"DESCRIBE {REPORTS}").fetchall()}
            assert not {"source_text", "pdf_metadata_json", "extraction_method"} & report_fields
            dictionary = connection.execute(f"SELECT * FROM {DICTIONARY_TABLE}").df()
            assert dictionary["analytical_variable_id"].isna().all()
            assert set(dictionary["table_name"]) == {FLOWS, REPORTS}
            assert not {"source_text", "ocr_text", "source_page_text"} & set(dictionary["field_name"])

def test_selected_hsh_missing_artifact_fails_before_mutation(tmp_path):
    config, _, paths, _ = _fixture(tmp_path)
    paths[FLOWS].unlink()
    with duckdb.connect() as connection:
        _schemas(connection)
        with pytest.raises(FileNotFoundError, match="artifact group"):
            register_hsh_report_tables(connection, config)
        assert connection.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='raw'").fetchone()[0] == 0

def test_selected_historical_count_keeps_only_exact_short_source_span(tmp_path):
    config, frames, paths, _ = _fixture(tmp_path, report_number=4)
    spans = frames[FLOWS].loc[frames[FLOWS]["evidence_kind"].eq("page_text_span")]
    assert len(spans) == 1
    assert spans.iloc[0]["source_evidence_text"] == "17 households have been housed"
    assert spans.iloc[0]["unit"] == "households" and spans.iloc[0]["value"] == 17
    assert pd.isna(spans.iloc[0]["period_start"])
    with duckdb.connect() as connection:
        _schemas(connection)
        register_hsh_report_tables(connection, config)
        assert hsh_report_failures(config, pd.DataFrame(), connection).empty
        evidence = connection.execute(f"SELECT source_evidence_text FROM {FLOWS} WHERE evidence_kind='page_text_span'").fetchone()[0]
        assert "unrelated" not in evidence.lower()
    altered = frames[FLOWS].copy()
    altered.loc[spans.index[0], "source_text_start"] += 1
    altered.to_parquet(paths[FLOWS], index=False)
    assert "hsh_selected_source_evidence_mismatch" in set(hsh_report_failures(config, pd.DataFrame())["failure_reason"])

def test_selected_hsh_rejects_unapproved_payload_fields(tmp_path):
    config, frames, paths, _ = _fixture(tmp_path)
    flows = frames[FLOWS].assign(source_text="Unrelated full page")
    flows.to_parquet(paths[FLOWS], index=False)
    with duckdb.connect() as connection:
        _schemas(connection)
        with pytest.raises(ValueError, match="unapproved fields"):
            register_hsh_report_tables(connection, config)

@pytest.mark.parametrize("field,value,reason", [
    ("selection_category", "unrequested_metric", "hsh_selected_category_scope"),
    ("source_filename", "other.pdf", "hsh_selected_report_provenance"),
    ("unit", "percent", "hsh_selected_unit_scope"),
    ("geography_label", "Los Angeles County", "hsh_selected_source_evidence_mismatch"),
    ("value", 9000., "hsh_selected_source_evidence_mismatch"),
    ("period_start", "1999-01-01", "hsh_selected_source_evidence_mismatch"),
    ("extraction_status", "verified", "hsh_selected_review_status"),
])
def test_selected_hsh_source_and_scope_tampering_fails(tmp_path, field, value, reason):
    config, frames, paths, _ = _fixture(tmp_path)
    flows = frames[FLOWS].copy()
    flows.loc[0, field] = value
    flows.to_parquet(paths[FLOWS], index=False)
    failures = hsh_report_failures(config, pd.DataFrame())
    assert reason in set(failures["failure_reason"])

def test_selected_hsh_duplicate_keys_and_missingness_are_not_silently_repaired(tmp_path):
    config, frames, paths, _ = _fixture(tmp_path)
    flows = frames[FLOWS]
    assert flows.loc[flows["reported_value"].eq("N/A"), "value"].isna().all()
    pd.concat([flows, flows.iloc[[0]]], ignore_index=True).to_parquet(paths[FLOWS], index=False)
    assert "hsh_duplicate_or_missing_keys" in set(hsh_report_failures(config, pd.DataFrame())["failure_reason"])

def test_selected_hsh_db_exact_contents_and_legacy_absence_checked(tmp_path):
    config, _, _, _ = _fixture(tmp_path)
    with duckdb.connect() as connection:
        _schemas(connection)
        register_hsh_report_tables(connection, config)
        connection.execute(f"UPDATE {FLOWS} SET value=9999 WHERE value IS NOT NULL")
        connection.execute(f"CREATE TABLE {LEGACY_TABLES[0]} AS SELECT 'full page' AS source_text")
        reasons = set(hsh_report_failures(config, pd.DataFrame(), connection)["failure_reason"])
        assert {"hsh_database_artifact_mismatch", "hsh_broad_legacy_table_still_active"}.issubset(reasons)

def test_selected_hsh_archive_coverage_and_fact_boundary(tmp_path):
    config, _, _, inventory_path = _fixture(tmp_path)
    inventory = json.loads(inventory_path.read_text())
    inventory["reports"][0]["discovered_pdf_urls"].append("https://example.gov/unarchived.pdf")
    inventory_path.write_text(json.dumps(inventory))
    fact = pd.DataFrame({"source_id": [SOURCE_ID], "variable_id": ["hud_pit_overall_homeless_annual"]})
    reasons = set(hsh_report_failures(config, fact)["failure_reason"])
    assert {"hsh_discovered_pdf_url_coverage", "hsh_provider_native_rows_in_analytical_fact"}.issubset(reasons)
    (tmp_path / "data/raw/hsh_reports/fixture.pdf").write_bytes(b"fixture tampering")
    assert "hsh_archived_pdf_checksum_or_size" in set(hsh_report_failures(config, pd.DataFrame())["failure_reason"])

def test_selected_hsh_coverage_warnings_do_not_create_zero_observations(tmp_path):
    config, _, _, _ = _fixture(tmp_path)
    assert hsh_report_extraction_warnings(config).empty
    directory = tmp_path / ARTIFACT_DIRECTORY
    cells = pd.read_parquet(directory / "cells.parquet")
    cells.loc[cells["column_number"].eq(2) & cells["row_number"].eq(1), "source_text"] = "Number of individuals initiated contact"
    cells.to_parquet(directory / "cells.parquet", index=False)
    flows = clean_hsh_selected_flows(directory, directory / "selected_flows.parquet")
    warnings = hsh_report_extraction_warnings(config)
    assert len(warnings) == 1
    assert warnings.iloc[0]["missing_categories"] == CATEGORIES[0]
    assert not flows["selection_category"].eq(CATEGORIES[0]).any()
    assert hsh_report_failures(config, pd.DataFrame()).empty

def test_obsolete_cover_failure_requires_verified_same_page_full_report(tmp_path):
    config, _, _, inventory_path = _fixture(tmp_path)
    replacement = {
        "download_url": "https://example.gov/qr20.pdf", "verified_full_report": True, "anchor_role": "text_link",
        "verified_report_number": 20, "verified_pdf_page_count": 53, "checksum_verified": True,
        "source_report_page_url": "https://example.gov/report20", "report_title_evidence_page_number": 1,
        "report_title_evidence_text": "Quarterly Report 20",
    }
    failure = {
        "download_url": "https://example.gov/dead-cover20.pdf", "http_status": 404,
        "artifact_role": "obsolete_cover_pdf_link", "anchor_role": "image_only", "anchor_text": "",
        "anchor_contains_image": True, "retrieved_at": "2026-10-01T00:00:00Z",
        "resolved_by_download_url": replacement["download_url"],
    }
    report = {"report_number": 20, "source_report_page_url": replacement["source_report_page_url"],
              "pdfs": [replacement], "failed_pdf_urls": [failure]}
    assert _verified_obsolete_cover_failure(report, failure)
    for mutation in ({"verified_full_report": False}, {"verified_report_number": 21},
                     {"verified_pdf_page_count": 1}, {"checksum_verified": False},
                     {"source_report_page_url": "https://example.gov/unrelated"},
                     {"report_title_evidence_text": "Unrelated title"}):
        changed = {**report, "pdfs": [{**replacement, **mutation}]}
        assert not _verified_obsolete_cover_failure(changed, failure)
    assert not _verified_obsolete_cover_failure(report, {**failure, "http_status": 403})
    assert not _verified_obsolete_cover_failure(report, {**failure, "anchor_role": "text_link"})
    inventory_path.write_text(json.dumps({"source_id": SOURCE_ID, "status": "complete", "reports": [report]}))
    warnings = hsh_report_warnings(config)
    assert len(warnings) == 1 and warnings.iloc[0]["http_status"] == 404
