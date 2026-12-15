"""Check one ACS 5-year Summary File vintage against local Census API archives.

Compares the requested cells before any analytical transformations, including
the complete B25127 union. This command makes no requests or database changes.
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.cleaning.acs import (
    ACS_API_REQUEST_COLUMN_OVERRIDES,
    ACS_MISSING_SENTINELS,
    ACS_TABLE_MAP,
    _acs_api_variable,
    _numeric_acs,
)
from src.common.io import sha256_file
from src.geography.zcta_reference import load_zcta_reference
from src.ingestion.acs_summary import read_summary_requests
from src.ingestion.download import ACS_HISTORICAL_TABLES


def api_references(year: int) -> dict[str, dict[str, str]]:
    """Select the latest local API archive covering the year for each table."""
    selected = {}
    manifest = ROOT / "metadata/raw_file_manifest.csv"
    with manifest.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            sid = row["source_id"]
            if (
                sid not in ACS_HISTORICAL_TABLES
                or row["retrieval_method"] != "official_census_api"
                or row["ingestion_status"] != "downloaded"
                or not int(row["request_start_year"]) <= year <= int(row["request_end_year"])
            ):
                continue
            path = (ROOT / row["relative_path"]).resolve()
            if not path.is_relative_to(ROOT / "data/raw/census_acs") or not path.is_file():
                continue
            if sid not in selected or row["retrieved_at"] > selected[sid]["retrieved_at"]:
                selected[sid] = row
    return selected


def api_requests(record: dict[str, str], table_id: str) -> list[dict]:
    path = ROOT / record["relative_path"]
    if sha256_file(path) != record["checksum_sha256"]:
        raise ValueError("API archive checksum mismatch")
    payload = json.loads(path.read_bytes())
    if (
        payload.get("api") != "Census ACS 5-year API"
        or payload.get("table_id") != table_id
        or payload.get("dataset") != "acs/acs5"
    ):
        raise ValueError("Unexpected API archive")
    return payload["requests"]


def cells(
    requests: list[dict], year: int, zctas: set[str], columns: list[str]
) -> pd.Series:
    """Align by geography and field, independently of source row and column order."""
    by_geo = {}
    for request in requests:
        if int(request["year"]) != year:
            continue
        geography = request["geography"]
        header, *rows = request["response"]
        if len(header) != len(set(header)) or not set(columns).issubset(header):
            raise ValueError("Duplicate or missing columns")
        indices = [header.index(column) for column in columns]
        for row in rows:
            if len(row) != len(header):
                raise ValueError("Malformed response row")
            if geography == "county":
                county = (row[header.index("state")], row[header.index("county")])
                if county != ("06", "037"):
                    raise ValueError("Unexpected county")
                geo = "COUNTY_06037"
            elif geography == "zcta":
                zcta = row[header.index("zip code tabulation area")]
                if zcta not in zctas:
                    continue  # The API archive includes out-of-scope ZCTAs.
                geo = f"ZCTA_{zcta}"
            else:
                raise ValueError("Unexpected geography type")
            if geo in by_geo:
                raise ValueError("Duplicate geography")
            by_geo[geo] = [row[i] for i in indices]
    expected = {"COUNTY_06037"} | {f"ZCTA_{zcta}" for zcta in zctas}
    if set(by_geo) != expected:
        raise ValueError("Incomplete geography grid")

    raw = pd.Series([item for geo in sorted(by_geo) for item in by_geo[geo]], dtype=object)
    text = raw.astype("string").str.strip()
    # All configured cells are integer counts, dollar amounts or their MOEs.
    # Do not allow coercion of an unexpected string to a matching missing value.
    valid = raw.isna() | text.isin(ACS_MISSING_SENTINELS) | text.str.fullmatch(r"[0-9]+")
    if not valid.all():
        raise ValueError("Unrecognized ACS cell")
    return _numeric_acs(raw)


def compare(api: pd.Series, summary: pd.Series) -> dict[str, int]:
    both_missing = api.isna() & summary.isna()
    missing_diff = api.isna() ^ summary.isna()
    value_diff = api.notna() & summary.notna() & api.ne(summary)
    return {
        "compared_cells": len(api),
        "matched_nulls": int(both_missing.sum()),
        "missingness_mismatches": int(missing_diff.sum()),
        "numeric_mismatches": int(value_diff.sum()),
        "mismatches": int((missing_diff | value_diff).sum()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--summary-dir", type=Path, required=True,
        help="Folder containing acsdt5yYYYY-bNNNNN.dat",
    )
    parser.add_argument(
        "--year", type=int, required=True, help="Ending year of the 5-year ACS vintage",
    )
    args = parser.parse_args()
    year = args.year
    zctas = set(load_zcta_reference(ROOT)[0])
    references = api_references(year)
    results = []
    for sid in sorted(ACS_HISTORICAL_TABLES):
        table = sid.rsplit("_", 1)[-1]
        fields = ACS_API_REQUEST_COLUMN_OVERRIDES.get(table) or ACS_TABLE_MAP[table]
        columns = [_acs_api_variable(field) for field in fields]
        result = {
            "year": year,
            "table_id": table.upper(),
            "fields": len(columns),
            "geographies": len(zctas) + 1,
        }
        stage = "api"
        try:
            if sid not in references:
                raise ValueError("No local original API archive")
            record = references[sid]
            api = cells(api_requests(record, table), year, zctas, columns)
            result["api_sha256"] = record["checksum_sha256"]
            stage = "summary"
            path = args.summary_dir / f"acsdt5y{year}-{table}.dat"
            result["summary_sha256"] = sha256_file(path)
            with path.open("rb") as stream:
                requests = read_summary_requests(stream, table, year, zctas)
            summary = cells(requests, year, zctas, columns)
            result.update(compare(api, summary))
            result["status"] = "mismatch" if result["mismatches"] else "matched"
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            result["status"] = f"invalid_{stage}_{type(exc).__name__}"
        print(f"{table.upper()}  {result['status']}", flush=True)
        results.append(result)
    output = ROOT / f"output/qa/acs_summary_verification_{year}.csv"
    output.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(results).to_csv(output, index=False)
    total = sum(row.get("compared_cells", 0) for row in results)
    matched = sum(row["status"] == "matched" for row in results)
    print(f"Compared {total:,} cells. {matched} of {len(results)} tables matched.")
    return int(any(row["status"] != "matched" for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
