"""Optional local OCR evidence for image-only HSH pages; no analytical mapping."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

import pandas as pd
import pdfplumber

from src.common.config import ProjectConfig
from src.common.io import sha256_file


SOURCE_ID = "hsh_county_quarterly_reports"
OCR_TABLE = "raw.hsh_quarterly_report_ocr_pages"
OCR_PATH = Path("data/interim/hsh_quarterly_reports/ocr_pages.parquet")
ENGINE = "Windows.Media.Ocr.OcrEngine"
LANGUAGE = "en-US"
OCR_VERSION = "hsh_windows_ocr_v1"
BASE_COLUMNS = [
    "source_id", "report_id", "report_number", "page_number", "checksum_sha256",
    "source_filename", "original_filename", "source_vintage", "retrieved_at",
    "source_url", "source_report_page_url", "source_publication_date", "data_vintage_basis",
]
OCR_COLUMNS = BASE_COLUMNS + [
    "embedded_text_status", "ocr_status", "ocr_review_status", "ocr_text", "ocr_words_json",
    "ocr_requested_language", "ocr_language", "ocr_engine", "ocr_engine_version", "ocr_method",
    "ocr_started_at", "ocr_completed_at", "ocr_error", "ocr_result_json",
    "rendered_png", "rendered_png_sha256", "render_width", "render_height", "render_dpi",
    "render_method", "rendered_at",
]


def _windows_ocr(png_path: Path, result_path: Path, script_path: Path) -> dict:
    executable = shutil.which("powershell.exe")
    if sys.platform != "win32" or executable is None:
        return {"status": "unavailable", "error": "Local Windows PowerShell/Windows.Media.Ocr is unavailable on this host."}
    if not script_path.is_file():
        return {"status": "unavailable", "error": "Local OCR helper source is missing."}
    # The permanent evidence filename already contains a full source checksum.
    # Appending another identifier to that stem can exceed Windows' legacy path
    # limit even when the requested evidence path itself is valid. Keep the
    # staging name short and unique; the validated result still retains its
    # original provenance filename when atomically promoted in this directory.
    temporary = result_path.with_name(f".ocr-{uuid.uuid4().hex}.json")
    environment = os.environ.copy()
    environment.update(HSH_OCR_INPUT_PATH=str(png_path), HSH_OCR_OUTPUT_PATH=str(temporary), HSH_OCR_LANGUAGE=LANGUAGE)
    # Pass trusted project code inline; do not change Windows execution policy,
    # install software, submit images to a service, or interpolate input paths.
    completed = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-Command", script_path.read_text(encoding="utf-8")],
        env=environment, capture_output=True, text=True, errors="replace", timeout=120,
    )
    if not temporary.is_file():
        return {"status": "failed", "error": f"OCR host returned {completed.returncode}: {completed.stderr[-2000:]}"}
    result = json.loads(temporary.read_text(encoding="utf-8-sig"))
    if result.get("status") not in {"success", "empty", "failed", "unavailable"}:
        raise ValueError("Local OCR helper returned an unsupported status")
    if result.get("status") in {"success", "empty"} and result.get("input_png_sha256") != sha256_file(png_path):
        raise ValueError("OCR result does not match the rendered PNG checksum")
    if result.get("status") in {"failed", "unavailable"}:
        result.update(text=None, lines=[])
        temporary.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    temporary.replace(result_path)
    return result


def _render_page(pdf_path: Path, page_number: int, png_path: Path) -> dict:
    with pdfplumber.open(pdf_path) as document:
        page = document.pages[page_number - 1]
        dpi = min(200.0, 9900 * 72 / max(page.width, page.height))
        rendered = page.to_image(resolution=dpi, antialias=True)
        rendered.save(png_path, format="PNG", quantize=False)
        width, height = rendered.original.size
    return {"render_width": width, "render_height": height, "render_dpi": dpi,
            "render_method": "pdfplumber_page_to_image_antialias_v1",
            "rendered_at": pd.Timestamp.now(tz="UTC").isoformat()}


def enrich_hsh_ocr(config: ProjectConfig) -> pd.DataFrame:
    """OCR each unique checksum/page once, retaining all source-page associations."""
    if not any(source.enabled and source.source_id == SOURCE_ID for source in config.sources):
        return pd.DataFrame(columns=OCR_COLUMNS)
    pages_path = config.root / "data/interim/hsh_quarterly_reports/pages.parquet"
    pages = pd.read_parquet(pages_path)
    required = {*BASE_COLUMNS, "text_status"}
    if missing := required - set(pages.columns):
        raise ValueError(f"HSH OCR lacks native-page provenance columns: {sorted(missing)}")
    targets = pages.loc[pages["text_status"].eq("empty_text_image_present")].copy()
    if targets.duplicated(["report_id", "page_number"]).any():
        raise ValueError("HSH OCR target pages have duplicate association keys")
    manifest = pd.read_csv(config.root / "metadata/raw_file_manifest.csv", dtype=str)
    manifest = manifest.loc[manifest["source_id"].eq(SOURCE_ID) & manifest["artifact_role"].eq("quarterly_report_pdf")]
    output_dir = config.root / "output/qa/hsh_quarterly_reports/ocr"
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    logger = logging.getLogger("la_housing.hsh_ocr")
    groups = targets.groupby(["checksum_sha256", "page_number"], sort=True)
    for index, ((checksum, page_number), associations) in enumerate(groups, 1):
        page_number = int(page_number)
        now = pd.Timestamp.now(tz="UTC").isoformat()
        evidence = {column: None for column in OCR_COLUMNS if column not in BASE_COLUMNS}
        evidence.update(embedded_text_status="empty_text_image_present", ocr_status="unavailable",
                        ocr_review_status="machine_ocr_unreviewed", ocr_requested_language=LANGUAGE,
                        ocr_engine=ENGINE, ocr_method=OCR_VERSION, ocr_started_at=now)
        if sys.platform != "win32":
            evidence["ocr_error"] = "Windows.Media.Ocr is unavailable on this operating system."
        else:
            try:
                matches = manifest.loc[manifest["checksum_sha256"].eq(checksum)
                                       & manifest["source_filename"].isin(associations["source_filename"])]
                if matches.empty:
                    raise ValueError("No archived PDF manifest matches the image-only page")
                raw_path = (config.root / matches.iloc[0]["relative_path"]).resolve()
                if not raw_path.is_relative_to((config.root / "data").resolve()) or sha256_file(raw_path) != checksum:
                    raise ValueError("OCR input archive path/checksum is invalid")
                stem = f"{checksum}_page{page_number:04d}_{LANGUAGE}_{OCR_VERSION}"
                png_path, result_path = output_dir / f"{stem}.png", output_dir / f"{stem}.json"
                evidence.update(_render_page(raw_path, page_number, png_path))
                evidence.update(rendered_png=png_path.relative_to(config.root).as_posix(),
                                rendered_png_sha256=sha256_file(png_path))
                result = _windows_ocr(png_path, result_path, config.root / "scripts/hsh_ocr.ps1")
                if result["status"] in {"failed", "unavailable"}:
                    result = {**result, "text": None, "lines": []}
                words = [dict(word, line_number=line_number, word_number=word_number)
                         for line_number, line in enumerate(result.get("lines", []), 1)
                         for word_number, word in enumerate(line.get("words", []), 1)]
                evidence.update(ocr_status=result["status"], ocr_text=result.get("text"),
                                ocr_words_json=json.dumps(words, ensure_ascii=False),
                                ocr_language=result.get("recognizer_language"), ocr_engine_version=result.get("engine_version"),
                                ocr_started_at=result.get("started_at_utc") or now,
                                ocr_completed_at=result.get("completed_at_utc"), ocr_error=result.get("error"),
                                ocr_result_json=result_path.relative_to(config.root).as_posix() if result_path.is_file() else None)
            except Exception as exc:
                evidence.update(ocr_status="failed", ocr_error=f"{type(exc).__name__}: {exc}")
        evidence["ocr_completed_at"] = evidence.get("ocr_completed_at") or pd.Timestamp.now(tz="UTC").isoformat()
        for association in associations.to_dict("records"):
            rows.append({**{column: association[column] for column in BASE_COLUMNS}, **evidence})
        logger.info("OCR image-only PDF page %s/%s: %s page %s (%s associations): %s", index, len(groups), checksum[:12], page_number, len(associations), evidence["ocr_status"])
    result = pd.DataFrame(rows, columns=OCR_COLUMNS)
    target = config.root / OCR_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    result.to_parquet(temporary, index=False)
    temporary.replace(target)
    return result
