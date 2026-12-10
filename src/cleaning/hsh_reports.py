"""Source-native PDF text and ruled-table extraction, without analytical IDs.

Only QR32's two previously reviewed exhibit layouts receive typed metric rows.
Every other cell is an unreviewed transcription, not an inferred observation.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import uuid
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import pandas as pd
import pdfplumber
from pypdf import PdfReader

SOURCE_ID = "hsh_county_quarterly_reports"
TRANSFORMATION_ID = "hsh_report_native_pdf_v1"
METHOD = "pdfplumber_ruled_lines_v1"
TEXT_ALIGNMENT_METHOD = "pdfplumber_text_alignment_v1"
STATUS = "machine_extracted_unreviewed"
BBOX_COLUMNS = ["bbox_x0", "bbox_top", "bbox_x1", "bbox_bottom"]
PROVENANCE_COLUMNS = [
    "source_id", "report_id", "report_number", "checksum_sha256",
    "source_filename", "original_filename", "source_vintage", "retrieved_at",
    "source_url", "source_report_page_url", "source_publication_date", "data_vintage_basis",
]
SCHEMAS = {
    "raw.hsh_quarterly_reports": PROVENANCE_COLUMNS + [
        "source_report_title", "page_count", "table_count", "cell_count",
        "empty_text_page_count", "image_page_count", "pdf_metadata_json",
        "extraction_method", "extraction_status",
    ],
    "raw.hsh_quarterly_report_pages": PROVENANCE_COLUMNS + [
        "page_number", "source_text", "width", "height", "image_count",
        "table_count", "cell_count", "text_status", "image_extraction_status",
        "extraction_method", "extraction_status",
    ],
    "raw.hsh_quarterly_report_tables": PROVENANCE_COLUMNS + [
        "page_number", "table_number", "row_count", "column_count", "cell_count",
        *BBOX_COLUMNS, "extraction_method", "extraction_status",
    ],
    "raw.hsh_quarterly_report_cells": PROVENANCE_COLUMNS + [
        "page_number", "table_number", "row_number", "column_number",
        "source_text", "is_empty", "has_cell_geometry", "numeric_tokens_json",
        *BBOX_COLUMNS, "extraction_method", "extraction_status",
    ],
    "raw.hsh_qr32_verified_metrics": PROVENANCE_COLUMNS + [
        "page_number", "table_number", "row_number", "column_number",
        "table_label", "geography_label", "source_metric_label", "reported_value",
        "value", "unit", "period_start", "period_end", "period_basis",
        "geography_basis", "source_page_text", "header_text", *BBOX_COLUMNS,
        "extraction_method", "extraction_status",
    ],
}
OUTPUT_FILENAMES = dict(zip(SCHEMAS, [
    "reports.parquet", "pages.parquet", "tables.parquet", "cells.parquet",
    "qr32_verified_sample.parquet",
], strict=True))
CELL_KEY = ["report_id", "page_number", "table_number", "row_number", "column_number"]
TABLE_SETTINGS = {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
TEXT_TABLE_SETTINGS = {
    "vertical_strategy": "text", "horizontal_strategy": "text",
    "min_words_vertical": 3, "min_words_horizontal": 1,
}
_NUMBER_TOKEN = re.compile(r"(?<!\w)[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?(?!\w)")
_VALUE_TOKEN = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?\Z")
QR32_ORIGINAL_FILENAME = "1192241_QR32.pdf"
QR32_GEOGRAPHIES = ("Total", *(f"SPA {number}" for number in range(1, 9)), "Multiple or No SPA")
QR32_HEADERS = {
    35: ("Countywide Outreach System (DHS & LAHSA)", (
        "Number of unduplicated individuals initiated contact",
        "Number of unduplicated individuals newly engaged during reporting period",
        "Number of unduplicated individuals who received services or successfully attained referrals",
        "Number of unduplicated individuals who are placed in crisis or bridge housing",
        "Number of unduplicated individuals who are linked to a permanent housing resource",
        "Number of unduplicated individuals who are placed in permanent housing",
    )),
    36: ("Interim Housing (LAHSA)", (
        "Number of individuals newly enrolled in the program within the reporting period",
        "Number of individuals active in the program within the reporting period",
        "Number of persons that exited to permanent housing destination within the report date range",
        "Number of persons that exited to any destination within the report date range",
        "Percentage of persons that exited to permanent housing destination within the report date range",
    )),
}


def _text(value: object) -> str:
    return " ".join(str(value or "").split())


def _bbox(value) -> dict:
    if value is None:
        return dict.fromkeys(BBOX_COLUMNS)
    if len(value) != 4 or any(not math.isfinite(float(number)) for number in value):
        raise ValueError("HSH invalid PDF table/cell bounding box")
    x0, top, x1, bottom = (float(number) for number in value)
    if x1 < x0 or bottom < top:
        raise ValueError("HSH PDF bounding box has reversed coordinates")
    return dict(zip(BBOX_COLUMNS, (x0, top, x1, bottom), strict=True))


def _provenance(path: Path, record: dict, payload: bytes) -> dict:
    if record.get("source_id") != SOURCE_ID:
        raise ValueError("HSH cleaner received another source's archive")
    checksum = hashlib.sha256(payload).hexdigest()
    if checksum != record.get("checksum_sha256"):
        raise ValueError(f"HSH immutable archive checksum mismatch: {path}")
    if record.get("byte_size") and int(record["byte_size"]) != len(payload):
        raise ValueError("HSH archive byte size differs from manifest")
    required = ("report_number", "download_url", "retrieved_at", "source_filename", "data_vintage")
    if any(not str(record.get(key, "")).strip() for key in required):
        raise ValueError("HSH archive manifest lacks required source provenance")
    number = int(record["report_number"])
    if number < 1:
        raise ValueError("HSH report number must be positive")
    url = str(record["download_url"])
    identifier = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
    return {
        "source_id": SOURCE_ID, "report_id": f"HSH_QR_{number}_{identifier}",
        "report_number": number, "checksum_sha256": checksum,
        "source_filename": record["source_filename"],
        "original_filename": record.get("original_filename", path.name),
        "source_vintage": record["data_vintage"], "retrieved_at": record["retrieved_at"],
        "source_url": url, "source_report_page_url": record.get("source_report_page_url") or None,
        "source_publication_date": record.get("source_publication_date") or None,
        "data_vintage_basis": record.get("data_vintage_basis"),
    }


def _native_table(table, base: dict, page_number: int, table_number: int, *, method: str = METHOD) -> tuple[dict, list[dict]]:
    matrix = table.extract()
    geometry = table.rows
    if len(matrix) != len(geometry) or not matrix:
        raise ValueError("HSH table extraction does not match geometric row count")
    width = max(len(row) for row in matrix)
    if width < 1 or any(len(row) != width for row in matrix):
        raise ValueError("HSH extracted table is not a rectangular native cell grid")
    if any(len(row.cells) != width for row in geometry):
        raise ValueError("HSH cell text and geometric column counts differ")
    table_row = {
        **base, "page_number": page_number, "table_number": table_number,
        "row_count": len(matrix), "column_count": width, "cell_count": len(matrix) * width,
        **_bbox(table.bbox), "extraction_method": method, "extraction_status": STATUS,
    }
    cells = []
    for row_number, (texts, row_geometry) in enumerate(zip(matrix, geometry, strict=True), 1):
        for column_number, (source_text, box) in enumerate(zip(texts, row_geometry.cells, strict=True), 1):
            if source_text is not None and not isinstance(source_text, str):
                raise ValueError("HSH native cell extraction must return text or null")
            cells.append({
                **base, "page_number": page_number, "table_number": table_number,
                "row_number": row_number, "column_number": column_number,
                "source_text": source_text, "is_empty": not bool((source_text or "").strip()),
                "has_cell_geometry": box is not None,
                "numeric_tokens_json": json.dumps(_NUMBER_TOKEN.findall(source_text or ""), ensure_ascii=False),
                **_bbox(box), "extraction_method": method, "extraction_status": STATUS,
            })
    return table_row, cells


def _find_native_tables(page) -> tuple[list, str]:
    """Prefer visible rules; expose aligned text as explicitly unreviewed grids."""
    tables = page.find_tables(TABLE_SETTINGS)
    if tables:
        return tables, METHOD
    if len(page.extract_words()) < 20:
        return [], METHOD
    candidates = page.find_tables(TEXT_TABLE_SETTINGS)
    # Text alignment can mistake prose for a table. Preserve its separate method
    # label and require a minimally tabular grid, without claiming semantics.
    return [table for table in candidates if len(table.rows) >= 3 and len(table.columns) >= 2], TEXT_ALIGNMENT_METHOD


def _qr32_sample(page_number: int, source_page_text: str, cells: list[dict]) -> list[dict]:
    """Recognize reviewed headers and read actual PDF cells, never fixed values."""
    if page_number not in QR32_HEADERS:
        return []
    if "for Quarter 2 Fiscal Year 2024-25" not in _text(source_page_text):
        raise ValueError("QR32 sample reporting-period header changed or is missing")
    program, headers = QR32_HEADERS[page_number]
    matches = [cell for cell in cells if cell["column_number"] == 1 and _text(cell["source_text"]) == program]
    if len(matches) != 1:
        raise ValueError(f"QR32 sample requires exactly one {program!r} header")
    header_cell = matches[0]
    table_number = header_cell["table_number"]
    header_row = header_cell["row_number"]
    lookup = {(cell["row_number"], cell["column_number"]): cell for cell in cells if cell["table_number"] == table_number}
    for column, expected in enumerate(headers, 2):
        if _text(lookup.get((header_row, column), {}).get("source_text")) != expected:
            raise ValueError("QR32 sample metric header changed or is missing")
    observations = []
    for offset, geography in enumerate(QR32_GEOGRAPHIES, 1):
        row = header_row + offset
        if _text(lookup.get((row, 1), {}).get("source_text")) != geography:
            raise ValueError("QR32 sample has missing, reordered or unexpected geography rows")
        for column, label in enumerate(headers, 2):
            cell = lookup.get((row, column))
            if cell is None:
                raise ValueError("QR32 sample is missing a source cell")
            token = (cell["source_text"] or "").strip()
            percent = label.startswith("Percentage")
            if token == "N/A":
                value = None
            elif not _VALUE_TOKEN.fullmatch(token) or token.endswith("%") != percent:
                raise ValueError(f"QR32 sample has an unsupported numeric token: {token!r}")
            else:
                value = float(token.rstrip("%").replace(",", ""))
                if (percent and not 0 <= value <= 100) or (not percent and not value.is_integer()):
                    raise ValueError("QR32 sample value does not match its native unit")
            observations.append({
                **{key: cell[key] for key in PROVENANCE_COLUMNS + CELL_KEY[1:] + BBOX_COLUMNS},
                "table_label": program, "geography_label": geography,
                "source_metric_label": label, "reported_value": token, "value": value,
                "unit": "percent" if percent else "people",
                "period_start": "2024-10-01", "period_end": "2024-12-31",
                "period_basis": "FY 2024-25 Quarter 2, explicit table-level reporting header",
                "geography_basis": "Provider Total or SPA where participants were served; not allocated to ZIP/CoC",
                "source_page_text": source_page_text,
                "header_text": lookup[(header_row, column)]["source_text"],
                "extraction_method": "qr32_reviewed_header_and_ruled_cell_v1",
                "extraction_status": "verified_layout_sample",
            })
    return observations


def _extract_report(path: Path, record: dict) -> dict[str, list[dict]]:
    payload = path.read_bytes()
    base = _provenance(path, record, payload)
    if not payload.startswith(b"%PDF-"):
        raise ValueError("HSH archived response is not a PDF")
    reader = PdfReader(io.BytesIO(payload))
    if reader.is_encrypted:
        raise ValueError("HSH encrypted PDF requires explicit review")
    page_count = len(reader.pages)
    if page_count < 1:
        raise ValueError("HSH PDF has no pages")
    expected_pages = record.get("pdf_page_count") or record.get("page_count")
    if expected_pages and int(expected_pages) != page_count:
        raise ValueError("HSH PDF page count differs from archived manifest")
    rows = {key: [] for key in SCHEMAS}
    qr32 = base["report_number"] == 32 and base["original_filename"].lower() == QR32_ORIGINAL_FILENAME.lower()
    if qr32 and page_count < 36:
        raise ValueError("QR32 is missing its verified exhibit pages 35 and 36")
    with pdfplumber.open(io.BytesIO(payload)) as pdf:
        if len(pdf.pages) != page_count:
            raise ValueError("HSH PDF readers disagree on page count")
        for page_number, page in enumerate(pdf.pages, 1):
            source_text = page.extract_text() or ""
            native_tables, table_method = _find_native_tables(page)
            page_cells = []
            for table_number, table in enumerate(native_tables, 1):
                table_row, cells = _native_table(table, base, page_number, table_number, method=table_method)
                rows["raw.hsh_quarterly_report_tables"].append(table_row)
                page_cells.extend(cells)
            rows["raw.hsh_quarterly_report_cells"].extend(page_cells)
            image_count = len(page.images)
            text_status = "text_extracted" if source_text.strip() else "empty_text_image_present" if image_count else "empty_text_no_image"
            rows["raw.hsh_quarterly_report_pages"].append({
                **base, "page_number": page_number, "source_text": source_text,
                "width": float(page.width), "height": float(page.height), "image_count": image_count,
                "table_count": len(native_tables), "cell_count": len(page_cells),
                "text_status": text_status, "image_extraction_status": "not_decoded",
                "extraction_method": f"pdfplumber_page_text_v1;tables={table_method}", "extraction_status": STATUS,
            })
            if qr32 and page_number in QR32_HEADERS:
                rows["raw.hsh_qr32_verified_metrics"].extend(_qr32_sample(page_number, source_text, page_cells))
            # Release cached geometry after each page; the PDF is traversed once.
            page.close()
    if qr32 and len(rows["raw.hsh_qr32_verified_metrics"]) != 110:
        raise ValueError("QR32 sample did not yield its complete 110-cell reviewed scope")
    pages = rows["raw.hsh_quarterly_report_pages"]
    rows["raw.hsh_quarterly_reports"].append({
        **base, "source_report_title": record.get("source_report_title"),
        "page_count": page_count, "table_count": len(rows["raw.hsh_quarterly_report_tables"]),
        "cell_count": len(rows["raw.hsh_quarterly_report_cells"]),
        "empty_text_page_count": sum(page["text_status"] != "text_extracted" for page in pages),
        "image_page_count": sum(page["image_count"] > 0 for page in pages),
        "pdf_metadata_json": json.dumps({str(key): str(value) for key, value in (reader.metadata or {}).items()}, ensure_ascii=False),
        "extraction_method": "pypdf_metadata_and_pdfplumber_ruled_or_aligned_text_v1", "extraction_status": STATUS,
    })
    return rows


def _validate_frames(frames: dict[str, pd.DataFrame]) -> None:
    keys = {
        "raw.hsh_quarterly_reports": ["report_id"],
        "raw.hsh_quarterly_report_pages": CELL_KEY[:2],
        "raw.hsh_quarterly_report_tables": CELL_KEY[:3],
        "raw.hsh_quarterly_report_cells": CELL_KEY,
        "raw.hsh_qr32_verified_metrics": CELL_KEY,
    }
    for name, frame in frames.items():
        if frame[keys[name]].isna().any().any() or frame.duplicated(keys[name]).any():
            raise ValueError(f"HSH missing/duplicate native keys in {name}")
    reports = frames["raw.hsh_quarterly_reports"]
    pages = frames["raw.hsh_quarterly_report_pages"]
    tables = frames["raw.hsh_quarterly_report_tables"]
    cells = frames["raw.hsh_quarterly_report_cells"]
    for report in reports.to_dict("records"):
        report_pages = pages.loc[pages["report_id"].eq(report["report_id"])]
        if set(report_pages["page_number"]) != set(range(1, report["page_count"] + 1)):
            raise ValueError("HSH page extraction is incomplete")
        if report_pages["table_count"].sum() != report["table_count"] or report_pages["cell_count"].sum() != report["cell_count"]:
            raise ValueError("HSH report and page extraction counts disagree")
    if len(tables) != reports["table_count"].sum() or len(cells) != reports["cell_count"].sum():
        raise ValueError("HSH report and native table/cell counts disagree")
    grouped_cells = {key: group for key, group in cells.groupby(CELL_KEY[:3], sort=False)}
    for table in tables.to_dict("records"):
        key = tuple(table[column] for column in CELL_KEY[:3])
        selected = grouped_cells.get(key, cells.iloc[:0])
        expected = {(r, c) for r in range(1, table["row_count"] + 1) for c in range(1, table["column_count"] + 1)}
        if set(zip(selected["row_number"], selected["column_number"])) != expected:
            raise ValueError("HSH native table grid is missing cells, including empty cells")
    sample = frames["raw.hsh_qr32_verified_metrics"]
    if not sample.empty:
        joined = sample.merge(cells[CELL_KEY + ["source_text"]], on=CELL_KEY, how="left", validate="one_to_one", indicator=True)
        if not joined["_merge"].eq("both").all() or not joined["reported_value"].eq(joined["source_text"].str.strip()).all():
            raise ValueError("QR32 verified sample does not reconcile to native cells")


def _publish(frames: dict[str, pd.DataFrame], output_dir: Path, qa: dict) -> None:
    """Build all products first, then exchange directories with rollback."""
    output_dir = output_dir.resolve()
    parent = output_dir.parent
    parent.mkdir(parents=True, exist_ok=True)
    transaction = uuid.uuid4().hex
    staging = parent / f".hsh-stage-{transaction}"
    backup = parent / f".hsh-previous-{transaction}"
    for target in (staging, backup):
        if target.resolve().parent != parent or not target.name.startswith(".hsh-"):
            raise ValueError("HSH generated output transaction escaped its intended parent")
    staging.mkdir()
    try:
        for name, frame in frames.items():
            frame.to_parquet(staging / OUTPUT_FILENAMES[name], index=False)
        qa["outputs"] = [{
            "table": name, "filename": filename, "rows": len(frames[name]),
            "checksum_sha256": hashlib.sha256((staging / filename).read_bytes()).hexdigest(),
        } for name, filename in OUTPUT_FILENAMES.items()]
        (staging / "extraction_qa.json").write_text(json.dumps(qa, indent=2), encoding="utf-8")
        had_prior = output_dir.exists()
        if had_prior:
            os.replace(output_dir, backup)
        try:
            os.replace(staging, output_dir)
        except BaseException:
            if had_prior:
                os.replace(backup, output_dir)
            raise
        if backup.exists():
            try:
                shutil.rmtree(backup)
            except OSError:
                logging.getLogger("la_housing.clean.hsh_reports").warning(
                    "Completed HSH output published; prior generated backup retained at %s", backup,
                )
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def clean_hsh_reports(archive_files: list[tuple[Path, dict]], output_dir: Path) -> dict[str, pd.DataFrame]:
    """Extract every supplied latest report/PDF URL; publish a complete native set.

    Discovery coverage is the downloader's responsibility. These outputs include
    every supplied PDF, all its pages, and detected ruled or aligned-text grids;
    diagrams/images and machine grids are not claimed to be verified metrics.
    """
    if not archive_files:
        raise ValueError("HSH full-archive extraction requires archived PDFs")
    seen = set()
    logger = logging.getLogger("la_housing.clean.hsh_reports")
    for path, record in archive_files:
        key = (str(record.get("report_number")), str(record.get("download_url")))
        if key in seen:
            raise ValueError("HSH extraction requires one latest archive per report/PDF URL")
        seen.add(key)
    ordered = sorted(archive_files, key=lambda item: (int(item[1]["report_number"]), str(item[1]["download_url"])))
    extracted_reports = {}
    if len(ordered) <= 3:
        for index, (path, record) in enumerate(ordered):
            logger.info("Extracting HSH report %s: %s", record["report_number"], Path(path).name)
            extracted_reports[index] = _extract_report(Path(path), record)
    else:
        logger.info("Extracting %s HSH PDFs using at most 3 worker processes", len(ordered))
        with ProcessPoolExecutor(max_workers=3) as executor:
            futures = {executor.submit(_extract_report, Path(path), record): index for index, (path, record) in enumerate(ordered)}
            try:
                for future in as_completed(futures):
                    index = futures[future]
                    extracted_reports[index] = future.result()
                    report = extracted_reports[index]["raw.hsh_quarterly_reports"][0]
                    logger.info("HSH PDF %s/%s complete (report %s): %s pages, %s detected tables, %s cells", len(extracted_reports), len(ordered), report["report_number"], report["page_count"], report["table_count"], report["cell_count"])
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
    all_rows = {name: [] for name in SCHEMAS}
    for index in range(len(ordered)):
        extracted = extracted_reports[index]
        for name in SCHEMAS:
            all_rows[name].extend(extracted[name])
    frames = {name: pd.DataFrame(rows, columns=SCHEMAS[name]) for name, rows in all_rows.items()}
    _validate_frames(frames)
    reports = frames["raw.hsh_quarterly_reports"]
    qa = {
        "source_id": SOURCE_ID, "transformation_id": TRANSFORMATION_ID,
        "status": "complete_native_extraction; machine_cells_unreviewed",
        "report_numbers": sorted(int(value) for value in reports["report_number"].unique()),
        "pdf_count": len(reports), "page_count": int(reports["page_count"].sum()),
        "table_count": int(reports["table_count"].sum()), "cell_count": int(reports["cell_count"].sum()),
        "empty_text_page_count": int(reports["empty_text_page_count"].sum()),
        "image_page_count": int(reports["image_page_count"].sum()),
        "unique_pdf_checksum_count": int(reports["checksum_sha256"].nunique()),
        "text_alignment_table_count": int(frames["raw.hsh_quarterly_report_tables"]["extraction_method"].eq(TEXT_ALIGNMENT_METHOD).sum()),
        "ruled_table_count": int(frames["raw.hsh_quarterly_report_tables"]["extraction_method"].eq(METHOD).sum()),
        "verified_sample_cell_count": len(frames["raw.hsh_qr32_verified_metrics"]),
        "limitations": ["No added OCR or image/chart numeric interpretation; source-provided OCR text is retained as extracted", "Ruled-table text is machine-extracted and unreviewed",
                        "Text-alignment fallback grids may include false tables or misaligned prose; their distinct extraction_method must be retained",
                        "All pages retain extracted text, including pages without detected tables",
                        "Only QR32's two reviewed table layouts have explicit metric units and periods",
                        "No new analytical variable IDs or canonical facts; no ZIP/geography allocation"],
    }
    _publish(frames, Path(output_dir), qa)
    return frames
