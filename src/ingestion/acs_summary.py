"""Official ACS five-year Detailed Tables for the keyless refresh path."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import re
from typing import BinaryIO
import zipfile

import duckdb
import requests

from src.benchmark.acs import (
    ACS_SUMMARY_FILE_FIRST_VINTAGE,
    ACS_SUMMARY_FILE_ROOT,
    _download_summary_member,
)
from src.cleaning.acs import (
    ACS_API_REQUEST_COLUMN_OVERRIDES,
    ACS_MISSING_SENTINELS,
    ACS_TABLE_MAP,
    _acs_api_variable,
    validate_b25127_labels,
)
from src.common.config import ProjectConfig
from src.geography.zcta_reference import load_zcta_reference

METHOD = "official_census_summary_file"
SCHEMA = "acs_5year_detailed_tables_v1"
GROUP_ENDPOINT = "https://api.census.gov/data/{year}/acs/acs5/groups/{table_id}.json"
COUNTY = b"0500000US06037"


def summary_url(table_id: str, year: int) -> str:
    if table_id not in ACS_TABLE_MAP and table_id not in ACS_API_REQUEST_COLUMN_OVERRIDES:
        raise ValueError(f"Unconfigured ACS table {table_id}")
    if year < ACS_SUMMARY_FILE_FIRST_VINTAGE:
        raise ValueError(f"Unsupported table-based ACS vintage {year}")
    return (f"{ACS_SUMMARY_FILE_ROOT}/{year}/table-based-SF/data/5YRData/"
            f"acsdt5y{year}-{table_id}.dat")


def latest_summary_year(table_id: str, ceiling: int) -> int:
    """Check public files directly if Census group metadata is unavailable."""
    for year in range(ceiling, ACS_SUMMARY_FILE_FIRST_VINTAGE - 1, -1):
        response = requests.head(summary_url(table_id, year), timeout=30, allow_redirects=True)
        if response.status_code == 404:
            continue
        response.raise_for_status()
        if response.status_code == 200:
            return year
        raise ValueError(f"Unexpected Summary File response for {table_id} {year}")
    raise ValueError(f"No official five-year ACS Summary File found for {table_id} through {ceiling}")


def read_summary_requests(
    stream: BinaryIO, table_id: str, year: int, zctas: set[str],
    *, expected_sha256: str | None = None,
) -> list[dict]:
    """Select exact Census identifiers and map headers into the shared cleaner."""
    summary_url(table_id, year)
    columns = ACS_API_REQUEST_COLUMN_OVERRIDES.get(table_id) or tuple(ACS_TABLE_MAP[table_id])
    header_line = stream.readline()
    digest = hashlib.sha256(header_line)
    header = header_line.decode("utf-8-sig").rstrip("\r\n").split("|")
    if (header[0] != "GEO_ID" or len(header) != len(set(header))
            or not set(columns).issubset(header)):
        raise ValueError(f"Invalid ACS Summary File header for {table_id} {year}")
    positions = [header.index(column) for column in columns]
    cells = [_acs_api_variable(column) for column in columns]
    expected = {COUNTY, *(f"860Z200US{code}".encode("ascii") for code in zctas)}
    selected = {}
    for line in stream:
        digest.update(line)
        geo = line.partition(b"|")[0]
        if geo not in expected:
            continue
        fields = line.decode("ascii").rstrip("\r\n").split("|")
        if geo in selected or len(fields) != len(header):
            raise ValueError(f"Duplicate or malformed {table_id} {year} row for {geo!r}")
        values = [fields[i].strip() for i in positions]
        for cell, value in zip(cells, values):
            if value not in ACS_MISSING_SENTINELS and not re.fullmatch(r"[0-9]+", value):
                raise ValueError(f"Unexpected {table_id} {year} value for {geo!r} {cell}")
        selected[geo] = values
    if expected_sha256 is not None and digest.hexdigest() != expected_sha256:
        raise ValueError(f"ACS Summary File checksum mismatch for {table_id} {year}")
    missing = expected.difference(selected)
    if missing:
        raise ValueError(f"{table_id} {year} missing {len(missing)} ACS geographies: {sorted(missing)[:3]}")
    return [
        {"year": year, "geography": "county",
         "response": [[*cells, "state", "county"], [*selected[COUNTY], "06", "037"]]},
        {"year": year, "geography": "zcta",
         "response": [[*cells, "zip code tabulation area"],
                      *[[*values, geo[-5:].decode("ascii")]
                        for geo, values in selected.items() if geo != COUNTY]]},
    ]


def b25127_metadata(table_id: str, start: int, end: int) -> dict:
    """Archive the group metadata used to confirm future age-band definitions."""
    groups = {}
    if table_id != "b25127":
        return groups
    for year in range(max(2025, start), end + 1):
        url = GROUP_ENDPOINT.format(year=year, table_id="B25127")
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        variables = response.json()["variables"]
        validate_b25127_labels(year, variables)
        groups[str(year)] = {
            "url": url, "variables": variables,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
        }
    return groups


def read_summary_bundle(path: Path, table_id: str, zctas: set[str]) -> dict:
    """Verify exact provider bytes and require an unbroken sequence of files."""
    with zipfile.ZipFile(path) as bundle:
        meta = json.loads(bundle.read("manifest.json"))
        if meta["schema"] != SCHEMA or meta["table_id"] != table_id:
            raise ValueError("ACS Summary File archive schema/table mismatch")
        years = range(meta["start_year"], meta["end_year"] + 1)
        names = [summary_url(table_id, y).rsplit("/", 1)[-1] for y in years]
        if (not years or sorted(bundle.namelist()) != sorted(["manifest.json", *names])
                or set(meta["files"]) != set(names)):
            raise ValueError("Missing, duplicate or unexpected ACS Summary File members")
        requests_by_geo = []
        for year, name in zip(years, names):
            entry = meta["files"][name]
            if (entry["source_url"] != summary_url(table_id, year)
                    or entry["source_filename"] != name
                    or entry["archive_member"] != name
                    or not re.fullmatch(r"[0-9a-f]{64}", str(entry["checksum_sha256"]))
                    or bundle.getinfo(name).file_size != entry["byte_size"]):
                raise ValueError(f"Invalid ACS Summary File identity for {name}")
            with bundle.open(name) as stream:
                requests_by_geo.extend(read_summary_requests(
                    stream, table_id, year, zctas, expected_sha256=entry["checksum_sha256"],
                ))
    return {**meta, "requests": requests_by_geo}


def _first_summary_year(config: ProjectConfig, contract: dict[str, str]) -> int:
    start = int(contract["request_start_year"])
    end = int(contract["request_end_year"])
    if start >= ACS_SUMMARY_FILE_FIRST_VINTAGE:
        return start
    # A complete refresh checks the last accepted vintage again and downloads
    # every later release. The cleaner verifies the full history independently.
    database = config.root / config.pipeline["database_path"]
    if database.is_file():
        with duckdb.connect(str(database), read_only=True) as con:
            latest, = con.execute(
                "SELECT year(max(observation_date)) FROM analytics.fact_housing_observation "
                "WHERE source_id = ?", [contract["request_source_id"]],
            ).fetchone()
        if latest and latest >= ACS_SUMMARY_FILE_FIRST_VINTAGE - 1 and end >= ACS_SUMMARY_FILE_FIRST_VINTAGE:
            return max(ACS_SUMMARY_FILE_FIRST_VINTAGE, min(latest, end))
    raise ValueError(
        "ACS Summary Files require accepted DuckDB history through 2021 for a full "
        "refresh. Use CENSUS_API_KEY for the initial historical API build."
    )


def download_summary(config: ProjectConfig, path: Path, contract: dict[str, str]) -> dict:
    """Package the original nationwide DAT file(s) without changing any provider bytes."""
    table = contract["request_table_id"].lower()
    first = _first_summary_year(config, contract)
    end = int(contract["request_end_year"])
    files = {}
    meta = {
        "schema": SCHEMA, "table_id": table, "start_year": first, "end_year": end,
        "request_contract": contract, "files": files,
        "b25127_groups": b25127_metadata(table, first, end),
    }
    with requests.Session() as client, zipfile.ZipFile(
        path, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1
    ) as bundle:
        for year in range(first, end + 1):
            url = summary_url(table, year)
            name = url.rsplit("/", 1)[-1]
            logging.getLogger("la_housing.download").info("Downloading Census Summary File %s", name)
            files[name] = _download_summary_member(
                bundle, client=client, url=url, source_filename=name,
                retrieved_at=datetime.now(timezone.utc).isoformat(),
                timeout=config.pipeline["request_timeout_seconds"],
            )
        bundle.writestr("manifest.json", json.dumps(meta, indent=2))
    zctas, _ = load_zcta_reference(config.root)
    read_summary_bundle(path, table, set(zctas))
    return {
        **contract, "retrieval_method": METHOD, "source_schema_version": SCHEMA,
        "original_filename": "|".join(files),
        "download_url": "|".join(item["source_url"] for item in files.values()),
        "provider_vintage": str(end),
        "response_latest_observation": f"{end}-12-31",
        "response_observation_count": str((end - first + 1) * (1 + len(zctas))),
        "summary_first_year": str(first),
    }
