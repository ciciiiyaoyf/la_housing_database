"""Compare the four BLS California flat files with archived monthly API cells.

Pass --bulk-dir containing la.data.11.California and sm.data.5[a-c].California.
Reads local files only. Independent of the ingestion parsers and cleaned data.
"""

from __future__ import annotations

import argparse
import csv
from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "bls_laus_la_county": ("la.data.11.California",),
    "bls_ces_ca_la_industry_earnings": tuple(f"sm.data.5{part}.California" for part in "abc"),
}
HEADER = ["series_id", "year", "period", "value", "footnote_codes"]
Cells = dict[int, tuple[Decimal | None, tuple[str, ...]]]


def api_reference(root: Path, source: str) -> tuple[dict, dict]:
    with (root / "metadata/raw_file_manifest.csv").open(encoding="utf-8-sig", newline="") as f:
        candidates = [
            r for r in csv.DictReader(f)
            if r["source_id"] == source and r["retrieval_method"] == "official_api"
            and r["ingestion_status"] == "downloaded" and r["request_start_year"] == "1990"
        ]
    for row in sorted(candidates, key=lambda r: r["retrieved_at"], reverse=True):
        path = (root / row["relative_path"]).resolve()
        if not path.is_relative_to(root / "data/raw/bls") or not path.is_file():
            continue
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["checksum_sha256"]:
            raise ValueError(f"API archive checksum mismatch for {path.name}")
        return row, json.loads(raw)
    raise ValueError(f"No local API reference for {source}")


def add(cells: Cells, year: str, period: str, value: str, notes: list[str]) -> None:
    if period == "M13" or int(year) < 1990:
        return
    if not re.fullmatch(r"M(0[1-9]|1[0-2])", period):
        raise ValueError(f"Invalid BLS period {period}")
    month = int(year) * 12 + int(period[1:]) - 1
    if month in cells:
        raise ValueError(f"Duplicate monthly observation for {year} {period}")
    if value != "-" and not re.fullmatch(r"-?\d+(?:\.\d+)?", value):
        raise ValueError(f"Invalid BLS value {value!r}")
    codes = tuple(sorted(n.strip() for n in notes if n.strip()))
    cells[month] = (None if value == "-" else Decimal(value), codes)


def api_cells(payload: dict, ids: set[str]) -> dict[str, Cells]:
    if sorted(payload["series_ids"]) != sorted(ids):
        raise ValueError("API series differ from the configured series")
    cells = {sid: {} for sid in ids}
    for response in payload["responses"]:
        if response["status"] != "REQUEST_SUCCEEDED":
            raise ValueError("Failed response in API archive")
        for series in response["Results"]["series"]:
            for item in series["data"]:
                notes = [n.get("code", "") for n in item.get("footnotes", [])]
                add(cells[series["seriesID"]], item["year"], item["period"], item["value"], notes)
    return cells


def bulk_cells(paths: list[Path], ids: set[str]) -> tuple[dict[str, Cells], str]:
    cells = {sid: {} for sid in ids}
    hashes = []
    for path in paths:
        with path.open("rb") as stream:
            hashes.append(hashlib.file_digest(stream, "sha256").hexdigest())
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.reader(stream, delimiter="\t")
            if [c.strip() for c in next(rows, [])] != HEADER:
                raise ValueError(f"Invalid BLS header in {path.name}")
            for row in rows:
                if len(row) != len(HEADER):
                    raise ValueError(f"Invalid row in {path.name} at line {rows.line_num}")
                sid = row[0].strip()
                if sid in ids:
                    _, year, period, value, notes = (c.strip() for c in row)
                    add(cells[sid], year, period, value, notes.split(","))
    return cells, "|".join(hashes)


def compare(sid: str, api: Cells, bulk: Cells, cutoff: date) -> dict:
    first = 2007 if sid.endswith("0500000003") else 1990
    last = cutoff.year * 12 + cutoff.month - 1
    # Demand a full API reference, even if the same month is absent on both sides.
    if not api or api.keys() != set(range(first * 12, last + 1)):
        raise ValueError(f"Incomplete or unexpected API history for {sid}")
    overlap = api.keys() & bulk.keys()
    missing = len(api.keys() - bulk.keys())
    later = sum(m > last for m in bulk)
    unexpected = len(bulk.keys() - api.keys()) - later
    nulls = numeric = missingness = footnotes = 0
    mismatches = missing + unexpected
    for m in overlap:
        a, b = api[m][0], bulk[m][0]
        nulls += a is None and b is None
        missingness += (a is None) != (b is None)
        numeric += a is not None and b is not None and a != b
        footnotes += api[m][1] != bulk[m][1]
        mismatches += api[m] != bulk[m]
    return {
        "series_id": sid, "first_month": f"{first}-01", "last_month": cutoff.strftime("%Y-%m"),
        "compared_cells": len(overlap), "matched_nulls": nulls, "missing_keys": missing,
        "unexpected_keys": unexpected, "later_bulk_cells": later,
        "numeric_mismatches": numeric, "missingness_mismatches": missingness,
        "footnote_mismatches": footnotes, "mismatches": mismatches,
        "status": "mismatch" if mismatches else "matched",
    }


def verify(root: Path, bulk_dir: Path) -> list[dict]:
    sources = yaml.safe_load((root / "config/sources.yaml").read_text(encoding="utf-8"))["sources"]
    configured = {s["source_id"]: set(s["series_ids"]) for s in sources if s["source_id"] in FILES}
    results = []
    for source, names in FILES.items():
        record, payload = api_reference(root, source)
        ids = configured[source]
        if not ids:
            raise ValueError(f"No series configured for {source}")
        api = api_cells(payload, ids)
        bulk, hashes = bulk_cells([bulk_dir / name for name in names], ids)
        for sid in sorted(ids):
            results.append({
                "source_id": source,
                **compare(sid, api[sid], bulk[sid], date.fromisoformat(record["response_latest_observation"])),
                "api_retrieved_at": record["retrieved_at"], "api_filename": record["source_filename"],
                "api_sha256": record["checksum_sha256"], "bulk_files": "|".join(names),
                "bulk_sha256": hashes,
            })
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bulk-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        results = verify(ROOT, args.bulk_dir)
    except (OSError, KeyError, TypeError, ValueError, csv.Error, yaml.YAMLError) as exc:
        print(f"BLS comparison failed. {exc}", file=sys.stderr)
        return 1
    output = ROOT / "output/qa/bls_bulk_api_comparison.csv"
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(results[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(results)
    compared = sum(row["compared_cells"] for row in results)
    matched = sum(row["status"] == "matched" for row in results)
    print(f"Compared {compared:,} monthly cells. {matched} of {len(results)} series matched.")
    return int(matched != len(results))


if __name__ == "__main__":
    raise SystemExit(main())
