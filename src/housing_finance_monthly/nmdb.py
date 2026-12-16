"""Official quarterly FHFA state balances used only for Version B growth."""
from __future__ import annotations

from datetime import date, datetime, timezone
from html import unescape
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

import pandas as pd
import requests

from src.common.finance_checkpoint import _inside
from src.common.io import sha256_file
from src.housing_finance_monthly.sources import read_california_nmdb_upb


SOURCE = "fhfa_nmdb_ca_upb"
PAGE = "https://www.fhfa.gov/data/nmdb"
FILENAME = "nmdb-outstanding-mortgage-statistics-states-quarterly.zip"
URL = f"https://www.fhfa.gov/document/d/nmdb/{FILENAME}"
ARCHIVE = Path("data/raw/version_b") / SOURCE


def _release(html: str) -> tuple[str, str]:
    """Read the release date and end quarter from the outstanding states table."""
    tables = re.findall(r"<table\b.*?</table>", unescape(html).replace("\u200b", ""), re.I | re.S)
    matches = [table for table in tables if FILENAME in table]
    if len(matches) != 1:
        raise ValueError("Cannot identify the FHFA outstanding state quarterly table")
    rows = re.findall(r"<tr\b.*?</tr>", matches[0], re.I | re.S)
    state_rows = [row for row in rows if FILENAME in row]
    period = re.search(r"2013\s*Q1\s*[-–]\s*(\d{4})\s*Q([1-4])", matches[0])
    if len(state_rows) != 1 or not period:
        raise ValueError("Missing or ambiguous FHFA quarterly coverage")
    dates = re.findall(r"\b\d{1,2}/\d{1,2}/\d{4}\b", state_rows[0])
    if len(dates) != 1:
        raise ValueError("Missing or ambiguous FHFA release date")
    release = datetime.strptime(dates[0], "%m/%d/%Y").date()
    end = f"{period[1]}Q{period[2]}"
    if not pd.Period(end).end_time.date() <= release <= datetime.now(timezone.utc).date():
        raise ValueError("Inconsistent FHFA release date")
    return release.isoformat(), end


def _read(path: Path, record: dict) -> pd.DataFrame:
    retrieved = pd.Timestamp(record["retrieved_at"])
    if (path.name != record["source_filename"] or not record["data_vintage"]
            or pd.isna(retrieved) or retrieved.tzinfo is None
            or date.fromisoformat(record["release_date"]) > retrieved.date()):
        raise ValueError("Invalid NMDB source identity")
    if sha256_file(path) != record["checksum_sha256"]:
        raise ValueError(f"NMDB archive checksum mismatch: {path}")
    if path.suffix == ".zip":
        with ZipFile(path) as archive:
            if (archive.namelist() != [FILENAME.removesuffix(".zip") + ".csv"]
                    or archive.infolist()[0].file_size > 150_000_000):
                raise ValueError("Unexpected FHFA state quarterly ZIP contents")
            with archive.open(archive.infolist()[0]) as csv:
                columns = csv.readline(4096).decode("utf-8-sig").strip().split(",")
                if not {"SUPPRESSED", "FREQUENCY", "GEOLEVEL", "VALUE2"}.issubset(columns):
                    raise ValueError("Incomplete FHFA state quarterly CSV header")
    frame = read_california_nmdb_upb(
        path, source_metadata={**record, "source_vintage": record["data_vintage"]},
    )
    periods = frame["month"].dt.to_period("Q")
    expected = pd.period_range("2013Q1", record.get("last_quarter", periods.max()), freq="Q")
    if (not expected.equals(pd.PeriodIndex(periods))
            or periods.max().end_time.date() > date.fromisoformat(record["release_date"])):
        raise ValueError("Incomplete California NMDB quarterly coverage")
    return frame


def _records(root: Path) -> list[dict]:
    # The older manual archive remains read-only and may be absent on another Mac.
    records = []
    legacy = root / "metadata/version_a_raw_file_manifest.csv"
    if legacy.is_file():
        frame = pd.read_csv(legacy, dtype=str, keep_default_na=False)
        records.extend(frame.loc[frame["source_id"].eq(SOURCE)].to_dict("records"))
    for receipt in _inside(root, root / ARCHIVE).glob("*/receipt.json"):
        record = json.loads(receipt.read_text(encoding="utf8"))
        if (record["source_id"] != SOURCE or record["download_url"] != URL
                or record["last_quarter"] != record["data_vintage"]
                or receipt.parent.name != f"{record['release_date']}_{record['checksum_sha256'][:16]}"
                or root / record["relative_path"] != receipt.parent / FILENAME):
            raise ValueError(f"Invalid NMDB receipt: {receipt}")
        records.append(record)
    return sorted(records, key=lambda r: (r["release_date"], r["retrieved_at"]), reverse=True)


def load_nmdb(root: Path) -> tuple[pd.DataFrame, dict]:
    """Select the most recent usable archived release without network access."""
    root = root.resolve()
    errors = []
    try:
        records = _records(root)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise FileNotFoundError(f"Unreadable FHFA NMDB provenance: {exc}") from exc
    for record in records:
        try:
            path = _inside(root, root / record["relative_path"])
            return _read(path, record), record
        except (OSError, BadZipFile, ValueError, KeyError) as exc:
            errors.append(str(exc))
    raise FileNotFoundError("No usable archived California NMDB UPB. " + " ".join(errors))


def _fetch(url: str) -> bytes:
    response = requests.get(url, timeout=(10, 90), allow_redirects=False)
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError(f"Unexpected FHFA HTTP status {response.status_code}")
    return response.content


def refresh_nmdb(root: Path) -> str | None:
    """Validate before archiving. Report retention if FHFA cannot be updated."""
    root = root.resolve()
    try:
        release, end = _release(_fetch(PAGE).decode("utf8"))
        if any((r["release_date"] > release or r.get("last_quarter", "") > end)
               and (root / r["relative_path"]).is_file()
               for r in _records(root)):
            raise ValueError("FHFA lists an older release or quarter than the local archive")
        content = _fetch(URL)
        directory = _inside(root, root / ARCHIVE)
        directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=directory) as temp:
            stage = Path(temp) / "vintage"
            stage.mkdir()
            path = stage / FILENAME
            path.write_bytes(content)
            digest = sha256_file(path)
            target = directory / f"{release}_{digest[:16]}"
            if target.exists():
                existing = json.loads((target / "receipt.json").read_text(encoding="utf8"))
                if existing["checksum_sha256"] != digest or existing["last_quarter"] != end:
                    raise ValueError("Conflicting NMDB release evidence")
                _read(target / FILENAME, existing)
                return None
            record = {
                "source_id": SOURCE, "provider": "Federal Housing Finance Agency",
                "source_page_url": PAGE, "download_url": URL, "source_filename": FILENAME,
                "relative_path": (target / FILENAME).relative_to(root).as_posix(),
                "retrieved_at": datetime.now(timezone.utc).isoformat(), "release_date": release,
                "data_vintage": end, "last_quarter": end, "native_frequency": "quarterly",
                "source_geography": "California", "byte_size": len(content),
                "checksum_sha256": digest, "retrieval_method": "official_fhfa_state_quarterly_zip",
            }
            _read(path, record)
            (stage / "receipt.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf8")
            stage.rename(target)
    except (OSError, BadZipFile, ValueError, KeyError, TypeError) as exc:
        try:
            frame, record = load_nmdb(root)
        except FileNotFoundError as missing:
            raise FileNotFoundError(f"FHFA NMDB update failed ({exc}). {missing}") from exc
        return (f"{SOURCE}: {exc}. Using verified {record['release_date']} release "
                f"through {frame['month'].max():%Y-%m-%d}.")
    return None
