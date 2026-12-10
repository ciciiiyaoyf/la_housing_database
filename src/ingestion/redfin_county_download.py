"""Acquire the two official county products as one immutable, checksummed bundle.

The CSVs and discovery index are preserved byte for byte. The container manifest
records each provider filename, URL, retrieval timestamp and checksum. Existing
legacy archives are never replaced, and only the reviewed v2 schema is reusable.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import urlsplit

import pandas as pd
import requests

from src.common.config import ProjectConfig, SourceConfig
from src.common.io import append_csv, sha256_file
from src.ingestion.redfin_download import DOWNLOAD_HUB, PUBLIC_BASE, PUBLIC_INDEX, _fetch_file

SOURCE_ID = "redfin_county_monthly"
SCHEMA_VERSION = "redfin_county_public_monthly_v2"
RETRIEVAL_METHOD = "official_public_download"
PRODUCT_MEMBERS = {
    "housing_market": "housing_market.csv",
    "price_drops": "price_drops.csv",
}


def published_county_urls(index: dict[str, Any]) -> dict[str, str]:
    """Resolve only provider-published relative paths within approved products."""
    urls = {}
    for product, member in PRODUCT_MEMBERS.items():
        try:
            relative = index[product]["monthly"]["county"]["all"]
        except (KeyError, TypeError) as exc:
            raise ValueError(f"Redfin index lacks {product}.monthly.county.all") from exc
        if not isinstance(relative, str):
            raise ValueError("Redfin county file path must be a string")
        parsed = urlsplit(relative)
        if (parsed.scheme or parsed.netloc or parsed.query or parsed.fragment
                or not relative.startswith(product + "/monthly/")
                or not relative.endswith(".csv")
                or any(part in {"", ".", ".."} for part in relative.split("/"))
                or any(ch in relative for ch in ("%", "\\", ":"))
                or any(ch.isspace() for ch in relative)):
            raise ValueError("Redfin county index path is outside the approved public source")
        urls[member] = PUBLIC_BASE + relative
    return urls


def _official_download(destination: Path, timeout_seconds: int) -> dict[str, Any]:
    """Stream national originals, then losslessly package them with provenance."""
    retrieved_at = datetime.now(timezone.utc).isoformat()
    with tempfile.TemporaryDirectory(prefix=".redfin_county_", dir=destination.parent) as temporary:
        working = Path(temporary)
        with requests.Session() as session:
            buffer = io.BytesIO()
            index_http = _fetch_file(session, PUBLIC_INDEX, buffer, timeout_seconds,
                                     max_bytes=2_000_000)
            index_bytes = buffer.getvalue()
            urls = published_county_urls(json.loads(index_bytes))
            (working / "index.json").write_bytes(index_bytes)
            members = {"index.json": {
                "checksum_sha256": hashlib.sha256(index_bytes).hexdigest(),
                "source_filename": "index.json", "download_url": PUBLIC_INDEX,
                "retrieved_at": retrieved_at, "byte_size": len(index_bytes), **index_http,
            }}
            for name, url in urls.items():
                path = working / name
                with path.open("xb") as target:
                    details = _fetch_file(session, url, target, timeout_seconds)
                members[name] = {
                    "checksum_sha256": sha256_file(path),
                    "source_filename": PurePosixPath(urlsplit(url).path).name,
                    "download_url": url, "retrieved_at": retrieved_at,
                    "byte_size": path.stat().st_size, **details,
                }
        manifest = {
            "schema_version": SCHEMA_VERSION, "source_id": SOURCE_ID,
            "source_page_url": DOWNLOAD_HUB, "retrieved_at": retrieved_at,
            "members": members,
            "preservation": "Exact downloaded CSV/index bytes; no row filtering or value conversion in raw archive",
        }
        with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6) as archive:
            for name in members:
                archive.write(working / name, arcname=name)
            archive.writestr("manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
    return {
        "download_url": urls["housing_market.csv"],
        "price_drops_download_url": urls["price_drops.csv"],
        "source_index_url": PUBLIC_INDEX,
        "source_index_checksum_sha256": members["index.json"]["checksum_sha256"],
        "source_index_bundle_member": "index.json",
        "source_member_manifest": json.dumps(members, separators=(",", ":")),
        "request_query": "housing_market.monthly.county.all|price_drops.monthly.county.all",
        "raw_scope": "Unmodified national county tracker and price-drop CSVs, all published dates and metrics",
        "original_filename": "|".join(members[name]["source_filename"] for name in PRODUCT_MEMBERS.values()),
    }


def _validate(path: Path) -> dict[str, Any]:
    from src.cleaning.redfin_county import validate_county_bundle
    validation = validate_county_bundle(path)
    required = {"source_first_observation", "source_latest_observation", "provider_last_updated",
                "row_count", "source_schema_version"}
    if not required.issubset(validation) or validation["source_schema_version"] != SCHEMA_VERSION:
        raise ValueError("County validation did not return the reviewed v2 source contract")
    if int(validation["row_count"]) <= 0:
        raise ValueError("County source validation returned no observations")
    return validation


def _publish_no_replace(partial: Path, destination: Path) -> None:
    """Publish atomically without replacing an existing raw vintage."""
    if os.name == "nt":
        # Windows rename fails if the destination exists (unlike POSIX rename).
        partial.rename(destination)
    else:
        os.link(partial, destination)
        partial.unlink()


def download_redfin_county(
    config: ProjectConfig, source: SourceConfig, *, force: bool = False,
    downloader: Callable[[Path, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Fetch the complete successor release; selection/normalization is cleaning."""
    if source.source_id != SOURCE_ID:
        raise ValueError("County downloader supports only redfin_county_monthly")
    now = datetime.now(timezone.utc)
    manifest_path = config.root / "metadata/raw_file_manifest.csv"
    if manifest_path.exists() and not force:
        previous = pd.read_csv(manifest_path, dtype=str).fillna("")
        for record in reversed(previous.to_dict("records")):
            if (record.get("source_id") == SOURCE_ID
                    and record.get("retrieval_method") == RETRIEVAL_METHOD
                    and record.get("source_schema_version") == SCHEMA_VERSION
                    and record.get("retrieved_at", "").startswith(now.date().isoformat())):
                path = config.root / record["relative_path"]
                if not path.is_file() or sha256_file(path) != record.get("checksum_sha256"):
                    raise ValueError("Existing Redfin county bundle is missing or its checksum changed")
                _validate(path)
                return {**record, "download_status": "reused_today"}
    raw = config.root / "data/raw/redfin"
    raw.mkdir(parents=True, exist_ok=True)
    token = now.strftime("%Y%m%dT%H%M%S%fZ")
    partial = raw / f".{SOURCE_ID}_{token}.part"
    if partial.exists():
        raise FileExistsError("Redfin county acquisition collision; existing file retained")
    try:
        details = (downloader or _official_download)(partial,
            int(config.pipeline.get("redfin_download_timeout_seconds", 900)))
        validation = _validate(partial)
        checksum = sha256_file(partial)
        destination = raw / f"{SOURCE_ID}_{token}_{checksum[:12]}.zip"
        if destination.exists():
            raise FileExistsError("Refusing to replace an existing Redfin county archive")
        # Flush the completed, validated file before the atomic publication step.
        with partial.open("r+b") as stream:
            os.fsync(stream.fileno())
        _publish_no_replace(partial, destination)
    finally:
        partial.unlink(missing_ok=True)
    record = {
        "source_id": SOURCE_ID, "provider": source.provider, "dataset_name": source.dataset_name,
        "source_page_url": DOWNLOAD_HUB, "native_frequency": source.native_frequency,
        "geography_levels": "|".join(source.geography_levels), "retrieved_at": now.isoformat(),
        "data_vintage": str(validation["provider_last_updated"]),
        "source_filename": destination.name, "stored_filename": destination.name,
        "relative_path": destination.relative_to(config.root).as_posix(),
        "byte_size": destination.stat().st_size, "checksum_sha256": checksum,
        "retrieval_method": RETRIEVAL_METHOD, "ingestion_status": "downloaded",
        "selected_start_date": str(validation["source_first_observation"]),
        "selected_end_date": str(validation["source_latest_observation"]),
        "requested_end_date": "latest_published", "source_frequency": "Monthly",
        "response_first_observation": str(validation["source_first_observation"]),
        "response_latest_observation": str(validation["source_latest_observation"]),
        "response_observation_count": int(validation["row_count"]),
        "latest_observation_evidence": "Maximum observed county month across validated independently released bundle members; per-variable coverage remains explicit",
        "source_last_updated": str(validation["provider_last_updated"]),
        "license_or_use_notes": source.license_or_use_notes,
        "revision_notes": source.revision_notes, "revision_policy": source.revision_notes,
        **details, **validation,
    }
    append_csv(manifest_path, [record])
    return record
