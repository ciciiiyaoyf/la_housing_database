"""Official BLS California time-series files for CES and county LAUS."""

from __future__ import annotations

import calendar
import hashlib
import json
import logging
import math
import re
from datetime import date
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import requests

from src.common.config import SourceConfig
from src.geography.comparable_counties import COMPARABLE_LAUS_SERIES_IDS, PRIMARY_LAUS_SERIES_IDS

METHOD = "official_bls_bulk"
LAUS = "bls_laus_la_county"
CES = "bls_ces_ca_la_industry_earnings"
# BLS splits California CES at 1996 and 2005. The current file alone omits
# fifteen years of employment data. LAUS is published in a single state file.
FILES = {
    LAUS: ("la.data.11.California",),
    CES: ("sm.data.5a.California", "sm.data.5b.California", "sm.data.5c.California"),
}
HEADER = [b"series_id", b"year", b"period", b"value", b"footnote_codes"]


def request_contract(source: SourceConfig, start_date: str | None, end_date: str | None) -> dict[str, str]:
    """Preserve the public API's inclusive year selection and same-day cache scope."""
    start = int((start_date or source.selected_start_date or "1990")[:4])
    end = int(end_date[:4]) if end_date else date.today().year
    if end < start:
        raise ValueError("BLS end year precedes start year")
    return {
        "retrieval_method": METHOD,
        "request_series_ids": "|".join(source.series_ids),
        "request_start_year": str(start),
        "request_end_year": str(end),
    }


def _url(name: str) -> str:
    return f"https://download.bls.gov/pub/time.series/{name[:2]}/{name}"


def _collect(raw, name: str, series: dict, first: int, last: int) -> None:
    if [field.strip() for field in raw.readline().split(b"\t")] != HEADER:
        raise ValueError(f"Invalid BLS header in {name}")
    selected = {key.encode("ascii") for key in series}
    found = set()
    for line in raw:
        if line.partition(b"\t")[0].strip() not in selected:
            continue
        fields = [v.strip() for v in line.decode("ascii").split("\t")]
        if len(fields) != 5:
            raise ValueError(f"Malformed BLS row in {name}")
        sid, year, period, value, flags = fields
        if period == "M13":  # annual average
            continue
        if not re.fullmatch(r"[0-9]{4}", year) or not re.fullmatch(r"M(0[1-9]|1[0-2])", period):
            raise ValueError(f"Invalid BLS month for {sid} in {name}")
        found.add(sid)
        if not first <= int(year) <= last:
            continue
        month = int(year) * 12 + int(period[1:]) - 1
        if month in series[sid]:
            raise ValueError(f"Duplicate BLS observation for {sid} {year} {period}")
        if value != "-" and (not value or not math.isfinite(float(value))):
            raise ValueError(f"Invalid BLS value for {sid} {year} {period}")
        notes = []
        for code in filter(None, (s.strip() for s in flags.split(","))):
            note = {"code": code}
            if code == "P":
                note["text"] = "Preliminary"
            notes.append(note)
        series[sid][month] = dict(year=year, period=period, value=value, footnotes=notes)
    if not found:
        raise ValueError(f"No configured BLS series in {name}")


def _laus_la_leads(series: dict, latest: int) -> bool:
    """The LA model-based release can precede the seven peer counties by one month."""
    if set(series) != set(COMPARABLE_LAUS_SERIES_IDS):
        return False
    for sid, rows in series.items():
        end = latest if sid in PRIMARY_LAUS_SERIES_IDS else latest - 1
        if not rows or max(rows) != end:
            return False
        # Every county must have all four preliminary measures at its endpoint.
        point = rows[end]
        if point["value"] == "-" or not any(note["code"] == "P" for note in point["footnotes"]):
            return False
    return True


def read_series(path: Path, source_id: str, series_ids: tuple[str, ...]) -> list[dict]:
    """Verify member provenance and parse monthly rows without synthesizing API responses."""
    series = {sid: {} for sid in series_ids}
    with ZipFile(path) as archive:
        names = FILES[source_id]
        if sorted(archive.namelist()) != sorted((*names, "manifest.json")):
            raise ValueError(f"Unexpected or missing BLS archive members for {source_id}")
        manifest = json.loads(archive.read("manifest.json"))
        if (manifest["source_id"] != source_id
                or sorted(manifest["request_series_ids"].split("|")) != sorted(series_ids)
                or set(manifest["files"]) != set(names)):
            raise ValueError(f"BLS archive does not match configured series for {source_id}")
        first, last = int(manifest["request_start_year"]), int(manifest["request_end_year"])
        for name in names:
            info = manifest["files"][name]
            with archive.open(name) as raw:
                if info["url"] != _url(name) or hashlib.file_digest(raw, "sha256").hexdigest() != info["sha256"]:
                    raise ValueError(f"BLS file identity or checksum mismatch for {name}")
            with archive.open(name) as raw:
                _collect(raw, name, series, first, last)
    # A published '-' is a real provider row. Require an uninterrupted
    # calendar up to each release endpoint, without inventing the next month.
    latest = max((max(rows) for rows in series.values() if rows), default=-1)
    la_leads = source_id == LAUS and _laus_la_leads(series, latest)
    result = []
    for sid, rows in series.items():
        start = max(first, 2007 if source_id == CES and sid.endswith("0500000003") else 1990)
        end = latest - 1 if la_leads and sid not in PRIMARY_LAUS_SERIES_IDS else latest
        if not rows or not any(item["value"] != "-" for item in rows.values()):
            raise ValueError(f"Missing numeric monthly observations for {sid}")
        if min(rows) != start * 12 or max(rows) != end or len(rows) != end - start * 12 + 1:
            raise ValueError(f"Incomplete BLS monthly coverage for {sid} from {start}-01 "
                             f"through {end // 12}-{end % 12 + 1:02d}")
        result.append({"seriesID": sid, "data": [rows[key] for key in sorted(rows)]})
    if la_leads:
        logging.getLogger("la_housing.download").info(
            "BLS LAUS preliminary estimates through %d-%02d in LA County and %d-%02d in the seven peers.",
            latest // 12, latest % 12 + 1, (latest - 1) // 12, (latest - 1) % 12 + 1,
        )
    return result


def download(source: SourceConfig, path: Path, contract: dict, *, timeout: int, user_agent: str) -> dict:
    """Bundle unchanged provider bytes and a reproducible member manifest."""
    names = FILES[source.source_id]
    members = {}
    with ZipFile(path, "x") as archive:
        for name in names:
            url = _url(name)
            if url != source.download_url and url != source.download_url + name:
                raise ValueError(f"Unexpected BLS bulk URL for {name}")
            digest = hashlib.sha256()
            with requests.get(url, stream=True, timeout=timeout, headers={"User-Agent": user_agent}) as response:
                response.raise_for_status()
                entry = ZipInfo(name)
                entry.compress_type = ZIP_DEFLATED
                with archive.open(entry, "w") as out:
                    for block in response.iter_content(chunk_size=1024 * 1024):
                        out.write(block)
                        digest.update(block)
                members[name] = {
                    "url": url, "sha256": digest.hexdigest(),
                    "last_modified": response.headers.get("Last-Modified"),
                }
        manifest = dict(contract, source_id=source.source_id, files=members)
        archive.writestr(ZipInfo("manifest.json"), json.dumps(manifest, sort_keys=True))
    parsed = read_series(path, source.source_id, source.series_ids)
    numeric = [(int(row["year"]), int(row["period"][1:]))
               for item in parsed for row in item["data"] if row["value"] != "-"]
    year, month = max(numeric)
    return {
        **contract,
        "original_filename": "|".join(names),
        "source_member_manifest": json.dumps(members, sort_keys=True),
        "response_latest_observation": date(year, month, calendar.monthrange(year, month)[1]).isoformat(),
        "response_observation_count": str(len(numeric)),
    }
