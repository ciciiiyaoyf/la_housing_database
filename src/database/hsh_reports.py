"""Persist only requested HSH flow measures and minimal report provenance."""
from __future__ import annotations

from pathlib import Path
import duckdb
import pandas as pd

from src.cleaning.hsh_reports import PROVENANCE_COLUMNS
from src.cleaning.hsh_selected_flows import OUTPUT_COLUMNS, TABLE_NAME
from src.common.config import ProjectConfig

SOURCE_ID = "hsh_county_quarterly_reports"
ARTIFACT_DIRECTORY = Path("data/interim/hsh_quarterly_reports")
REPORTS = "raw.hsh_quarterly_reports"
FLOWS = TABLE_NAME
DICTIONARY_TABLE = "metadata.hsh_quarterly_report_dictionary"
TABLE_ARTIFACTS = {REPORTS: "reports.parquet", FLOWS: "selected_flows.parquet"}
REPORT_COLUMNS = PROVENANCE_COLUMNS + ["source_report_title", "page_count"]
REQUIRED_COLUMNS = {REPORTS: set(REPORT_COLUMNS), FLOWS: set(OUTPUT_COLUMNS)}
LEGACY_TABLES = (
    "raw.hsh_quarterly_report_pages", "raw.hsh_quarterly_report_tables",
    "raw.hsh_quarterly_report_cells", "raw.hsh_qr32_verified_metrics",
    "raw.hsh_quarterly_report_ocr_pages",
)

def hsh_source_enabled(config: ProjectConfig) -> bool:
    return any(source.enabled and source.source_id == SOURCE_ID for source in config.sources)

def hsh_artifact_paths(config: ProjectConfig) -> dict[str, Path]:
    return {table: config.root / ARTIFACT_DIRECTORY / filename for table, filename in TABLE_ARTIFACTS.items()}

def hsh_selected_frames(config: ProjectConfig) -> dict[str, pd.DataFrame]:
    """Project working caches to the two explicitly permitted DB schemas."""
    paths = hsh_artifact_paths(config)
    if missing := [str(path.relative_to(config.root)) for path in paths.values() if not path.is_file()]:
        raise FileNotFoundError("HSH selected evidence artifact group is incomplete: " + ", ".join(missing))
    frames = {table: pd.read_parquet(path) for table, path in paths.items()}
    for table, frame in frames.items():
        if missing := REQUIRED_COLUMNS[table] - set(frame.columns):
            raise ValueError(f"HSH selected evidence schema is incomplete for {table}: {sorted(missing)}")
    if set(frames[FLOWS].columns) != set(OUTPUT_COLUMNS):
        raise ValueError("HSH selected flow artifact contains unapproved fields")
    reports = frames[REPORTS][REPORT_COLUMNS].copy()
    counts = frames[FLOWS].groupby("report_id").size().to_dict()
    # Counts of selected records are distinct from missing source observations.
    reports["selected_flow_count"] = reports["report_id"].map(lambda key: int(counts.get(key, 0)))
    return {REPORTS: reports, FLOWS: frames[FLOWS][OUTPUT_COLUMNS]}

FIELD_DESCRIPTIONS = {
    "source_id": "Configured source identifier; not an analytical variable ID.",
    "report_id": "Source-page/PDF-association key. Several associations may share the same archived PDF checksum.",
    "report_number": "Number on the provider detail page grouping this PDF association; crosslinked attachments may have a different document report number.",
    "checksum_sha256": "SHA-256 checksum of the immutable archived source PDF.",
    "source_filename": "Exact immutable archived source filename.",
    "original_filename": "Original filename published by the provider.",
    "source_vintage": "Manifest vintage based on source-page publication date when established, otherwise retrieval date; not an observation period.",
    "retrieved_at": "UTC timestamp when the source artifact was retrieved.",
    "source_url": "Official source PDF URL preserved by acquisition.",
    "source_report_page_url": "Official provider detail page publishing this PDF association.",
    "source_publication_date": "Landing-page publication date when unambiguous; not a verified crosslinked PDF document or observation date.",
    "data_vintage_basis": "Evidence assigning source vintage, preserving publication-date versus retrieval-date fallback.",
    "source_report_title": "Original provider title of the report landing-page grouping.",
    "page_count": "Number of pages in the archived PDF; minimal provenance/coverage metadata.",
    "selected_flow_count": "Count of selected metric cells for this PDF association. Zero indicates no selected metric, not a zero population or flow.",
    "page_number": "One-based PDF page number locating the selected metric.",
    "table_number": "One-based extracted-table sequence locating the selected metric on its PDF page.",
    "row_number": "Original extracted cell row locating the selected metric.",
    "column_number": "Original extracted cell column locating the selected metric.",
    "selection_category": "Requested source-native family: newly engaged unsheltered, interim housing entries, or permanent housing exits/placements. Not a new analytical variable ID.",
    "program_label": "Original program label, retaining population differences and avoiding combination of overlapping programs.",
    "geography_label": "Explicit provider geography label when present; absent labels are not silently assigned to county or another geography.",
    "geography_basis": "Whether geography comes from an explicit provider label or remains unspecified for the program total.",
    "source_metric_label": "Original selected metric label; no equivalence to PIT stock or another program measure is implied.",
    "reported_value": "Exact selected cell text, including whitespace, missing markers and denominator notes. Source null cells remain empty text.",
    "value": "Source count parsed only under value_basis; missing and unrecognized tokens remain null.",
    "value_basis": "Explicit parsing rule or reason the source token remains null.",
    "unit": "Native count unit from the explicit metric label: people, households or families.",
    "period_label": "Original reporting-window label; cumulative and overlapping periods are not quarterized or summed.",
    "period_start": "First day of an explicit source month range with both endpoint months and years; otherwise null.",
    "period_end": "Last day of an explicit source month range with both endpoint months and years; otherwise null.",
    "period_basis": "Evidence for parsed dates or unresolved reporting window. A fiscal-quarter label alone does not determine dates.",
    "source_header_text": "Targeted program, metric and period headers supporting this selected cell; never complete page text.",
    "selection_rule": "Layout rule linking the selected cell to an explicit metric and geography/period axis.",
    "bbox_x0": "Left PDF coordinate of the selected cell, in points.",
    "bbox_top": "Top PDF coordinate of the selected cell, in points.",
    "bbox_x1": "Right PDF coordinate of the selected cell, in points.",
    "bbox_bottom": "Bottom PDF coordinate of the selected cell, in points.",
    "extraction_method": "Software extraction method used for the selected source cell.",
    "extraction_status": "Selected source metric remains machine extracted; selection does not certify semantic equivalence, total coverage or analytical readiness.",
    "selection_index": "Deterministic one-based selected-record sequence within a PDF association/page; combines with report_id and page_number to identify selected evidence.",
    "evidence_kind": "Whether this selected count comes from an explicit table cell or a narrowly scoped original page-text span.",
    "source_text_start": "Zero-based start offset of a selected narrative span within the cached original page text; null for table-cell evidence.",
    "source_text_end": "Exclusive end offset of a selected narrative span within the cached original page text; null for table-cell evidence.",
    "source_evidence_text": "Exact targeted evidence for this selected count, retained only as a short source span or cell token; never a complete PDF page.",
    "verification_note": "Specific review evidence or limitation for this selected count. A checksum-bound visual transcription may retain the original erroneous text token separately; the note does not certify unrelated records.",
}

def register_hsh_report_tables(connection: duckdb.DuckDBPyConnection, config: ProjectConfig) -> dict[str, int]:
    """Persist selected flows and remove broad tables even in incremental builds."""
    if not hsh_source_enabled(config):
        return {}
    frames = hsh_selected_frames(config)
    dictionary_rows, counts = [], {}
    for table, frame in frames.items():
        connection.register("hsh_selected_frame", frame)
        try:
            connection.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM hsh_selected_frame")
        finally:
            connection.unregister("hsh_selected_frame")
        counts[table] = len(frame)
        for field, data_type, *_ in connection.execute(f"DESCRIBE {table}").fetchall():
            dictionary_rows.append({
                "source_id": SOURCE_ID, "table_name": table, "field_name": field,
                "data_type": data_type, "description": FIELD_DESCRIPTIONS[field],
                "field_role": "selected_source_metric_field" if table == FLOWS else "report_provenance_field",
                "analytical_variable_id": None,
                "table_review_scope": "selected_source_metric_machine_extracted" if table == FLOWS else "source_provenance_and_selection_coverage",
            })
    for table in LEGACY_TABLES:
        connection.execute(f"DROP TABLE IF EXISTS {table}")
    dictionary = pd.DataFrame(dictionary_rows)
    connection.register("hsh_report_dictionary_frame", dictionary)
    try:
        connection.execute(f"CREATE OR REPLACE TABLE {DICTIONARY_TABLE} AS SELECT * FROM hsh_report_dictionary_frame")
    finally:
        connection.unregister("hsh_report_dictionary_frame")
    dictionary_path = config.root / "metadata/hsh_quarterly_report_dictionary.csv"
    dictionary_path.parent.mkdir(parents=True, exist_ok=True)
    dictionary.to_csv(dictionary_path, index=False)
    counts[DICTIONARY_TABLE] = len(dictionary)
    return counts
