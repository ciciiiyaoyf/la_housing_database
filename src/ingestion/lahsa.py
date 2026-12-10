"""Archive LAHSA's provider-published full 2026 LA CoC PIT summary unchanged."""

from __future__ import annotations

import hashlib
import html
from datetime import datetime, timezone
from urllib.parse import unquote

import pandas as pd
import requests

from src.cleaning.lahsa import SOURCE_ID, read_lahsa_summary
from src.common.config import ProjectConfig, SourceConfig
from src.common.io import append_csv, sha256_file

SOURCE_PAGE_URL = "https://www.lahsa.org/documents?id=10076-hc26-coc-data-summary"
PDF_URL = "https://www.lahsa.org/item.ashx?id=10076-hc26-coc-data-summary.pdf"
RELEASE_PAGE_URL = "https://www.lahsa.org/news?article=1078-2026+Greater+Los+Angeles+Homeless+Count+Data"
SOURCE_FILENAME = "hc26-coc-data-summary.pdf"
RETRIEVAL_METHOD = "official_public_download"
USER_AGENT = "UCLA housing research data pipeline/0.2"


def download_lahsa(
    config: ProjectConfig, source: SourceConfig, force: bool = False,
) -> dict:
    """Validate public page/PDF content before recording any successful ingestion."""
    if source.source_id != SOURCE_ID:
        raise ValueError("LAHSA adapter supports only the full 2026 LA CoC summary")
    if source.source_page_url != SOURCE_PAGE_URL or source.download_url != PDF_URL:
        raise ValueError("LAHSA configured URLs differ from the verified provider-published product")
    now = datetime.now(timezone.utc)
    manifest_path = config.root / "metadata/raw_file_manifest.csv"
    if manifest_path.exists() and not force:
        manifest = pd.read_csv(manifest_path, dtype=str).fillna("")
        for record in reversed(manifest.to_dict("records")):
            if (
                record.get("source_id") == SOURCE_ID
                and record.get("download_url") == PDF_URL
                and record.get("retrieved_at", "").startswith(now.date().isoformat())
            ):
                path = config.root / record["relative_path"]
                if path.is_file():
                    if sha256_file(path) != record.get("checksum_sha256"):
                        raise ValueError("Existing LAHSA raw archive checksum differs from manifest")
                    read_lahsa_summary(path.read_bytes())
                    return {**record, "download_status": "reused_today"}
    timeout = int(config.pipeline.get("download_timeout_seconds", 120))
    with requests.Session() as session:
        page = session.get(
            SOURCE_PAGE_URL, timeout=(30, timeout), allow_redirects=False,
            headers={"User-Agent": USER_AGENT},
        )
        if page.status_code != 200:
            raise RuntimeError(f"LAHSA Documents page returned HTTP {page.status_code}")
        if PDF_URL not in unquote(html.unescape(page.text)):
            raise ValueError("LAHSA Documents page no longer publishes the configured PDF URL")
        response = session.get(
            PDF_URL, timeout=(30, timeout), allow_redirects=False,
            headers={"User-Agent": USER_AGENT, "Referer": SOURCE_PAGE_URL},
        )
        if response.status_code != 200:
            raise RuntimeError(f"LAHSA PDF returned HTTP {response.status_code}")
        if response.headers.get("Content-Type", "").split(";", 1)[0].lower() != "application/pdf":
            raise ValueError("LAHSA did not return PDF content; public Documents session may be required")
        payload = response.content
        if not payload or len(payload) > 20_000_000:
            raise ValueError("LAHSA summary has an unexpected file size")
        disposition = response.headers.get("Content-Disposition", "")
        if "filename=" in disposition:
            published_filename = disposition.split("filename=", 1)[1].strip().strip('"')
            if published_filename != SOURCE_FILENAME:
                raise ValueError("LAHSA response changed the published source filename")
        summary = read_lahsa_summary(payload)
        http_last_modified = response.headers.get("Last-Modified", "")
    retrieved_at = datetime.now(timezone.utc)
    checksum = hashlib.sha256(payload).hexdigest()
    raw_root = (config.root / "data/raw").resolve()
    raw_dir = (raw_root / (source.raw_subdir or "lahsa")).resolve()
    if not raw_dir.is_relative_to(raw_root):
        raise ValueError("LAHSA raw_subdir must remain within data/raw")
    raw_dir.mkdir(parents=True, exist_ok=True)
    token = retrieved_at.strftime("%Y%m%dT%H%M%S%fZ")
    destination = raw_dir / (
        f"{SOURCE_ID}_{summary.pdf_created}_{token}_{checksum[:12]}_{SOURCE_FILENAME}"
    )
    with destination.open("xb") as target:
        target.write(payload)
    record = {
        "source_id": SOURCE_ID, "provider": source.provider,
        "dataset_name": source.dataset_name,
        "source_page_url": SOURCE_PAGE_URL, "download_url": PDF_URL,
        "source_release_page_url": RELEASE_PAGE_URL,
        "native_frequency": source.native_frequency,
        "geography_levels": "|".join(source.geography_levels),
        "retrieved_at": retrieved_at.isoformat(),
        "data_vintage": summary.pdf_created,
        "provider_last_updated": summary.pdf_created,
        "source_last_updated": summary.pdf_created,
        "source_data_as_of": summary.data_as_of,
        "provider_pdf_created": summary.pdf_created,
        "source_filename": SOURCE_FILENAME, "original_filename": SOURCE_FILENAME,
        "stored_filename": destination.name,
        "relative_path": destination.relative_to(config.root.resolve()).as_posix(),
        "byte_size": len(payload), "checksum_sha256": checksum,
        "retrieval_method": RETRIEVAL_METHOD,
        "http_status": 200, "http_content_type": "application/pdf",
        "http_last_modified": http_last_modified,
        "response_observation_count": 3,
        "response_first_observation": "2026-12-31",
        "response_latest_observation": "2026-12-31",
        "source_observation_period": "2026-01",
        "native_geography": "COC_CA-600",
        "raw_scope": "Complete provider PDF, all pages unchanged; LA CoC excludes Pasadena, Glendale, Long Beach",
        "license_or_use_notes": source.license_or_use_notes,
        "revision_notes": source.revision_notes,
        "revision_policy": source.revision_notes,
        "ingestion_status": "downloaded",
    }
    append_csv(manifest_path, [record])
    return record
