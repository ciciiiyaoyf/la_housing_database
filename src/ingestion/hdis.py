"""Acquire public California CKAN responses as one immutable HDIS snapshot."""

from __future__ import annotations

import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from zipfile import ZIP_DEFLATED, ZipFile

import requests

from src.cleaning.hdis import (
    ARCHIVE_FORMAT, CSV_ARCHIVE_FORMAT, DATA_RESOURCE_ID, DICTIONARY_RESOURCE_ID,
    PERIODS, ROLLING_PERIOD, SOURCE_ID, read_snapshot, validate_csv_snapshot, validate_payloads,
)
from src.common.config import ProjectConfig, SourceConfig
from src.common.io import append_csv, latest_raw_path, sha256_file

PACKAGE_ID = "d3f9ca4d-3e60-434b-9fa3-91ee0befd34d"
PACKAGE_URL = (
    "https://data.ca.gov/api/3/action/package_show?"
    "id=ca-system-performance-measures-statewide-and-by-coc"
)
DATA_URL = f"https://data.ca.gov/api/3/action/datastore_search?resource_id={DATA_RESOURCE_ID}&limit=10000"
DICTIONARY_URL = f"https://data.ca.gov/api/3/action/datastore_search?resource_id={DICTIONARY_RESOURCE_ID}&limit=10000"


def _fetch(url: str, member: str) -> tuple[bytes, dict, dict]:
    response = requests.get(url, timeout=(8, 20))
    response.raise_for_status()
    content = response.content
    payload = json.loads(content)
    if payload.get("success") is not True:
        raise ValueError(f"HDIS CKAN action failed: {url}")
    return content, payload, {
        "archive_member": member, "request_url": url,
        "response_url": response.url, "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "checksum_sha256": hashlib.sha256(content).hexdigest(),
        "byte_size": len(content), "http_status": response.status_code,
        "content_type": response.headers.get("Content-Type"),
        "api_help_url": payload.get("help"),
    }


def _fetch_csv(resource: dict, member: str) -> tuple[bytes, dict]:
    url = resource["url"]
    parsed = urlparse(url)
    if (parsed.scheme != "https" or parsed.hostname not in {"publish.data.ca.gov", "data.ca.gov"}
            or resource.get("format") != "CSV" or f"/resource/{resource['id']}/download/" not in parsed.path):
        raise ValueError("Unexpected HDIS provider CSV resource")
    response = requests.get(url, timeout=(8, 30))
    response.raise_for_status()
    content = response.content
    return content, {
        "archive_member": member, "request_url": url, "resource_id": resource["id"],
        # The storage redirect can include a time-limited signature.
        "response_url": response.url.split("?", 1)[0],
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "checksum_sha256": hashlib.sha256(content).hexdigest(), "byte_size": len(content),
        "http_status": response.status_code, "content_type": response.headers.get("Content-Type"),
    }


def download_hdis(config: ProjectConfig, source: SourceConfig, force: bool = False) -> dict:
    """Archive documented anonymous APIs; never replace an existing raw file."""
    if source.source_id != SOURCE_ID:
        raise ValueError(f"HDIS downloader only accepts {SOURCE_ID}")
    if not force:
        existing = latest_raw_path(config.root, SOURCE_ID)
        if existing:
            path, record = existing
            try:
                prior_retrieval = datetime.fromisoformat(
                    str(record.get("retrieved_at", "")).replace("Z", "+00:00")
                )
            except ValueError:
                prior_retrieval = None
            if (
                prior_retrieval is not None
                and prior_retrieval.tzinfo is not None
                and prior_retrieval.astimezone(timezone.utc).date()
                == datetime.now(timezone.utc).date()
            ):
                read_snapshot(path, record)
                return {**record, "download_status": "reused_today"}

    package_bytes, package_payload, package_meta = _fetch(PACKAGE_URL, "package.json")
    package = package_payload.get("result", {})
    if package.get("id") != PACKAGE_ID or package.get("private") is not False:
        raise ValueError("HDIS package is not the expected public provider dataset")
    resources = {resource["id"]: resource for resource in package.get("resources", [])}
    if not {DATA_RESOURCE_ID, DICTIONARY_RESOURCE_ID}.issubset(resources):
        raise ValueError("HDIS package lacks the published data/dictionary resources")
    for resource_id in (DATA_RESOURCE_ID, DICTIONARY_RESOURCE_ID):
        resource = resources[resource_id]
        if (resource.get("datastore_active") is not True or
                resource.get("datastore_contains_all_records_of_source_file", True) is not True):
            raise ValueError("HDIS DataStore is unavailable or does not contain the complete source")
    data_bytes, data_payload, data_meta = _fetch(DATA_URL, "data.json")
    dictionary_bytes, dictionary_payload, dictionary_meta = _fetch(DICTIONARY_URL, "dictionary.json")
    responses = [package_meta, data_meta, dictionary_meta]
    members = {"package.json": package_bytes, "data.json": data_bytes, "dictionary.json": dictionary_bytes}
    periods = list(PERIODS)
    requests_used = {"data": DATA_URL, "dictionary": DICTIONARY_URL}
    version = ARCHIVE_FORMAT
    if any(field["id"] == ROLLING_PERIOD for field in data_payload["result"]["fields"]):
        # The 2026 CKAN migration removed the old completeness flags and
        # changed numeric types. Verify the complete published CSVs instead.
        for resource_id, name in ((DATA_RESOURCE_ID, "data.csv"), (DICTIONARY_RESOURCE_ID, "dictionary.csv")):
            members[name], metadata = _fetch_csv(resources[resource_id], name)
            responses.append(metadata)
            requests_used[name] = metadata["request_url"]
        frame, _ = validate_csv_snapshot(
            package, data_payload, dictionary_payload, members["data.csv"], members["dictionary.csv"])
        periods.append(ROLLING_PERIOD)
        version = CSV_ARCHIVE_FORMAT
    else:
        if not all(resources[r].get("datastore_contains_all_records_of_source_file") is True
                   for r in (DATA_RESOURCE_ID, DICTIONARY_RESOURCE_ID)):
            raise ValueError("HDIS legacy DataStore completeness is not established")
        frame, _ = validate_payloads(data_payload, dictionary_payload)
    for resource_id, metadata in ((DATA_RESOURCE_ID, data_meta), (DICTIONARY_RESOURCE_ID, dictionary_meta)):
        resource = resources[resource_id]
        metadata.update({
            "resource_id": resource_id,
            "provider_source_url": resource["url"],
            "provider_source_filename": Path(urlparse(resource["url"]).path).name,
            "provider_last_updated": resource.get("last_modified"),
            "provider_metadata_modified": resource.get("metadata_modified"),
        })
    provider_updated = resources[DATA_RESOURCE_ID].get("last_modified")
    if not provider_updated:
        raise ValueError("HDIS resource has no published source modification timestamp")
    provenance = {
        "source_id": SOURCE_ID, "archive_format_version": version,
        "package_id": PACKAGE_ID, "package_metadata_modified": package.get("metadata_modified"),
        "provider_last_updated": provider_updated, "period_labels": periods,
        "geography_labels": sorted(frame["Location"].unique().tolist()),
        "record_count": len(frame), "responses": responses,
        "source_frequency": ("annual periods and separate trailing twelve months" if version == CSV_ARCHIVE_FORMAT
                             else "annual periods, quarterly publication cadence"),
        "missing_value_token": "N/A",
    }
    if version == CSV_ARCHIVE_FORMAT:
        provenance["missing_value_tokens"] = ["N/A", ""]
    buffer = io.BytesIO()
    with ZipFile(buffer, mode="w", compression=ZIP_DEFLATED) as archive:
        for member, content in members.items():
            archive.writestr(member, content)
        archive.writestr("provenance.json", json.dumps(provenance, indent=2).encode("utf-8"))
    content = buffer.getvalue()
    retrieved = datetime.now(timezone.utc)
    checksum = hashlib.sha256(content).hexdigest()
    filename = f"{SOURCE_ID}_{retrieved:%Y%m%dT%H%M%S%fZ}_{checksum[:12]}.zip"
    directory = config.root / "data" / "raw" / (source.raw_subdir or "ca_hdis")
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / filename
    # Exclusive creation is deliberate: every archived vintage is immutable.
    with destination.open("xb") as handle:
        handle.write(content)
    record = {
        "source_id": SOURCE_ID, "provider": source.provider,
        "dataset_name": source.dataset_name, "source_page_url": source.source_page_url,
        "download_url": DATA_URL, "native_frequency": source.native_frequency,
        "geography_levels": "|".join(source.geography_levels),
        "retrieved_at": retrieved.isoformat(), "data_vintage": str(provider_updated)[:10],
        "source_filename": filename, "original_filename": data_meta["provider_source_filename"],
        "stored_filename": filename, "relative_path": destination.relative_to(config.root).as_posix(),
        "byte_size": len(content), "checksum_sha256": sha256_file(destination),
        "retrieval_method": "official_ckan_api", "source_last_updated": provider_updated,
        "provider_last_updated": provider_updated, "archive_format_version": version,
        "response_first_observation": "2020-01-01",
        "response_latest_observation": "2026-03-31" if version == CSV_ARCHIVE_FORMAT else "2025-12-31",
        "response_observation_count": len(frame) * len(periods),
        "source_metadata_url": PACKAGE_URL,
        "request_details": json.dumps(requests_used),
        "license_or_use_notes": source.license_or_use_notes,
        "revision_notes": source.revision_notes, "revision_policy": source.revision_notes,
        "ingestion_status": "downloaded",
    }
    read_snapshot(destination, record)
    append_csv(config.root / "metadata" / "raw_file_manifest.csv", [record])
    return record
