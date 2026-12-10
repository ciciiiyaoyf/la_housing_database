"""Read complete revised county histories from official Redfin CSV bundles.

The bundle retains the provider bytes and a checksummed provenance manifest.
This adapter selects explicitly not-seasonally-adjusted calendar-month rows;
it never appends successor rows to an earlier provider methodology.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import warnings
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import numpy as np
import pandas as pd
import duckdb

from src.cleaning.common import finalize, metadata_fields
from src.common.config import ProjectConfig
from src.geography.comparable_counties import COMPARABLE_COUNTY_FIPS, comparable_county_fips


SCHEMA_VERSION = "redfin_county_public_monthly_v2"
PUBLIC_BASE = "https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center/"
BUNDLE_MEMBERS = frozenset({"housing_market.csv", "price_drops.csv", "index.json", "manifest.json"})
PAYLOAD_MEMBERS = BUNDLE_MEMBERS - {"manifest.json"}
COMMON_FIELDS = (
    "LAST UPDATED", "FREQUENCY", "PERIOD BEGIN", "PERIOD END",
    "REGION TYPE", "REGION NAME", "IS SEASONALLY ADJUSTED",
)
# (provider column, accepted variable, unit, divisor). INVENTORY is deliberately
# distinct from ACTIVE LISTINGS, which remains raw-only in this county adapter.
MEMBER_METRICS = {
    "housing_market.csv": (
        ("MEDIAN SALE PRICE NSA ($)", "median_sale_price", "USD", 1),
        ("HOMES SOLD", "homes_sold", "count", 1),
        ("INVENTORY", "active_inventory", "count", 1),
        ("NEW LISTINGS", "new_listings", "count", 1),
        ("PENDING SALES", "pending_sales", "count", 1),
        ("MONTHS OF SUPPLY", "months_of_supply", "months", 1),
        ("MEDIAN DAYS ON MARKET (DAYS)", "days_on_market", "days", 1),
        ("AVERAGE SALE TO LIST RATIO (%)", "sale_to_list_ratio", "ratio", 100),
    ),
    "price_drops.csv": (
        ("PERCENT ACTIVE WITH PRICE DROPS (%)", "price_drop_share", "proportion", 100),
    ),
}
BOOL_FLAGS = {"false": False, "0": False, "no": False, "true": True, "1": True, "yes": True}


def _digest(stream) -> str:
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1048576), b""):
        digest.update(block)
    return digest.hexdigest()


def _validate_container(archive: zipfile.ZipFile) -> dict:
    names = archive.namelist()
    if len(names) != len(set(names)) or set(names) != BUNDLE_MEMBERS:
        raise ValueError("County Redfin bundle must contain exactly four unique approved members")
    if any(info.flag_bits & 1 for info in archive.infolist()):
        raise ValueError("Encrypted county source members are not supported")
    manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Unreviewed county bundle schema_version")
    members = manifest.get("members")
    if not isinstance(members, dict) or set(members) != PAYLOAD_MEMBERS:
        raise ValueError("County bundle manifest must describe every payload member exactly")
    for name, details in members.items():
        if not isinstance(details, dict):
            raise ValueError("Invalid county bundle member metadata")
        expected = details.get("checksum_sha256", "")
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
            raise ValueError(f"Invalid source checksum for {name}")
        with archive.open(name) as stream:
            if _digest(stream) != expected.lower():
                raise ValueError(f"County source member checksum mismatch: {name}")
        filename = details.get("source_filename")
        if not isinstance(filename, str) or not filename or "/" in filename or "\\" in filename:
            raise ValueError(f"Missing or invalid original source filename: {name}")
        url = urlsplit(str(details.get("download_url", "")))
        if url.scheme != "https" or url.hostname != "redfin-public-data.s3.us-west-2.amazonaws.com":
            raise ValueError(f"Non-approved county provider URL: {name}")
        timestamp = pd.to_datetime(details.get("retrieved_at"), errors="coerce", utc=True)
        if pd.isna(timestamp):
            raise ValueError(f"Missing source retrieval timestamp: {name}")
    index = json.loads(archive.read("index.json").decode("utf-8-sig"))
    if not isinstance(index, dict):
        raise ValueError("Invalid provider index JSON")
    expected_urls = {"index.json": PUBLIC_BASE+"index.json"}
    for product, member in [("housing_market", "housing_market.csv"), ("price_drops", "price_drops.csv")]:
        try:
            relative = index[product]["monthly"]["county"]["all"]
        except (KeyError, TypeError) as exc:
            raise ValueError(f"Archived provider index lacks {product}.monthly.county.all") from exc
        if not isinstance(relative, str):
            raise ValueError("Archived county index path must be a string")
        parsed = urlsplit(relative)
        if (parsed.scheme or parsed.netloc or parsed.query or parsed.fragment
                or not relative.startswith(product+"/monthly/") or not relative.endswith(".csv")
                or any(part in {"", ".", ".."} for part in relative.split("/"))
                or any(ch in relative for ch in ("%", "\\", ":"))
                or any(ch.isspace() for ch in relative)):
            raise ValueError("Archived county index path is outside the reviewed product")
        expected_urls[member] = PUBLIC_BASE+relative
    for name, expected_url in expected_urls.items():
        if members[name]["download_url"] != expected_url:
            raise ValueError(f"County member URL differs from archived provider index: {name}")
        if members[name]["source_filename"] != PurePosixPath(urlsplit(expected_url).path).name:
            raise ValueError(f"County source filename differs from published basename: {name}")
    return manifest


def _date(series: pd.Series, field: str) -> pd.Series:
    parsed = pd.to_datetime(series.str.strip(), format="%Y-%m-%d", errors="coerce")
    if parsed.isna().any():
        raise ValueError(f"Malformed county date in {field}")
    return parsed


def _numeric(series: pd.Series, field: str) -> pd.Series:
    raw = series.str.strip()
    missing = raw.isin({"", "NA"})
    values = pd.to_numeric(raw.where(~missing), errors="coerce")
    if ((values.isna() & ~missing) | (values.notna() & ~np.isfinite(values))).any():
        raise ValueError(f"Malformed or nonfinite county numeric value in {field}")
    return values.astype(float)


def _read_selected(archive: zipfile.ZipFile, member: str) -> tuple[pd.DataFrame, dict]:
    required = set(COMMON_FIELDS) | {row[0] for row in MEMBER_METRICS[member]}
    selected = []
    total_rows = 0
    updates = set()
    with archive.open(member) as stream, io.TextIOWrapper(stream, encoding="utf-8-sig", newline="") as text:
        header = next(csv.reader(text), None)
        if header is None or len(header) != len(set(header)):
            raise ValueError(f"Empty or duplicated county CSV headers: {member}")
        if not required.issubset(header):
            raise ValueError(f"Missing county source columns in {member}: {sorted(required-set(header))}")
        # Extra published metrics remain raw-only. Duplicate or malformed CSV
        # structure fails instead of silently moving an unexpected field to an index.
        with warnings.catch_warnings():
            warnings.simplefilter("error", pd.errors.ParserWarning)
            for chunk in pd.read_csv(text, names=header, header=None, index_col=False,
                                     dtype=str, na_filter=False, chunksize=50000,
                                     on_bad_lines="error", low_memory=False):
                total_rows += len(chunk)
                if not chunk["FREQUENCY"].str.strip().str.casefold().eq("monthly").all():
                    raise ValueError(f"Non-monthly frequency in county source: {member}")
                if not chunk["REGION TYPE"].str.strip().str.casefold().eq("county").all():
                    raise ValueError(f"Non-county geography in county source: {member}")
                flags = chunk["IS SEASONALLY ADJUSTED"].str.strip().str.casefold()
                if not flags.isin(BOOL_FLAGS).all():
                    raise ValueError(f"Missing or malformed seasonal-adjustment flag: {member}")
                chunk["_sa"] = flags.map(BOOL_FLAGS)
                chunk["_begin"] = _date(chunk["PERIOD BEGIN"], "PERIOD BEGIN")
                chunk["_end"] = _date(chunk["PERIOD END"], "PERIOD END")
                update = _date(chunk["LAST UPDATED"], "LAST UPDATED")
                if not (chunk._begin.dt.is_month_start & chunk._end.dt.is_month_end &
                        chunk._begin.dt.to_period("M").eq(chunk._end.dt.to_period("M"))).all():
                    raise ValueError(f"County rows must be single calendar months: {member}")
                if (update < chunk._end).any():
                    raise ValueError(f"County period ends after LAST UPDATED: {member}")
                updates.update(update.dt.strftime("%Y-%m-%d").unique())
                for field, _, _, _ in MEMBER_METRICS[member]:
                    chunk[field] = _numeric(chunk[field], field)
                names = chunk["REGION NAME"].str.strip()
                california = names.str.contains(r",\s*(?:CA|California)\s*$", case=False, regex=True)
                fips = names.map(comparable_county_fips)
                chosen = california & fips.notna() & ~chunk._sa
                if chosen.any():
                    part = chunk.loc[chosen, ["_begin", "_end", *[m[0] for m in MEMBER_METRICS[member]]]].copy()
                    part["county_fips"] = fips.loc[chosen]
                    selected.append(part)
    if len(updates) != 1:
        raise ValueError(f"County source must have one consistent LAST UPDATED date: {member}")
    if not selected:
        raise ValueError(f"No explicitly NSA comparison-county rows: {member}")
    frame = pd.concat(selected, ignore_index=True)
    if set(frame.county_fips) != set(COMPARABLE_COUNTY_FIPS):
        raise ValueError(f"County source does not contain all eight comparison counties: {member}")
    if frame.duplicated(["county_fips", "_end"]).any():
        raise ValueError(f"Duplicate NSA county/month keys: {member}")
    for _, group in frame.groupby("county_fips"):
        expected = pd.period_range(group._end.min(), group._end.max(), freq="M")
        if len(group) != len(expected):
            raise ValueError(f"Missing county calendar rows: {member}")
    return frame, {"national_rows": total_rows, "provider_last_updated": next(iter(updates))}


def _load(path: Path) -> tuple[pd.DataFrame, dict]:
    try:
        with zipfile.ZipFile(path) as archive:
            _validate_container(archive)
            tracker, tracker_meta = _read_selected(archive, "housing_market.csv")
            drops, drops_meta = _read_selected(archive, "price_drops.csv")
    except (zipfile.BadZipFile, json.JSONDecodeError, UnicodeDecodeError, pd.errors.ParserError, pd.errors.ParserWarning) as exc:
        raise ValueError(f"Invalid Redfin county bundle: {type(exc).__name__}") from exc
    keys = ["county_fips", "_begin", "_end"]
    # These provider products have independent release schedules. Retain each
    # member's own history rather than truncating or fabricating an intersection.
    frames = {"housing_market.csv": (tracker, tracker_meta), "price_drops.csv": (drops, drops_meta)}
    rows = []
    for member, metrics in MEMBER_METRICS.items():
        wide, member_meta = frames[member]
        for field, variable_id, unit, divisor in metrics:
            part = wide[keys].copy()
            part["reported_value"] = wide[field]
            part["value"] = wide[field] / divisor
            part["provider_last_updated"] = member_meta["provider_last_updated"]
            part["variable_id"] = variable_id
            part["unit"] = unit
            part["transformation_id"] = f"{SCHEMA_VERSION}_{'percent_to_fraction' if divisor==100 else 'level'}_nsa_full_history"
            part["quality_flag"] = None
            part.loc[part.value.isna(), "quality_flag"] = "provider_reported_missing"
            if unit == "count":
                part.loc[part.value.lt(0), "quality_flag"] = "negative_provider_count_review"
            if variable_id == "price_drop_share":
                part.loc[part.value.notna() & ~part.value.between(0, 1), "quality_flag"] = "provider_percentage_outside_bounds_review"
            rows.append(part)
    long = pd.concat(rows, ignore_index=True)
    metadata = {
        "source_schema_version": SCHEMA_VERSION,
        "source_first_observation": str(long._end.min().date()),
        "source_latest_observation": str(long._end.max().date()),
        "provider_last_updated": max(tracker_meta["provider_last_updated"], drops_meta["provider_last_updated"]),
        "row_count": len(long),
        "selected_county_month_rows": len(tracker),
        "selected_price_drop_county_month_rows": len(drops),
        "selected_counties": len(COMPARABLE_COUNTY_FIPS),
        "national_tracker_rows": tracker_meta["national_rows"],
        "national_price_drops_rows": drops_meta["national_rows"],
        "member_coverage": {name: {"source_first_observation": str(frame._end.min().date()),
            "source_latest_observation": str(frame._end.max().date()),
            "provider_last_updated": info["provider_last_updated"],
            "selected_county_month_rows": len(frame)} for name, (frame, info) in frames.items()},
    }
    return long, metadata


def validate_county_bundle(path: Path) -> dict:
    """Validate provider files and return actual selected observation coverage."""
    _, metadata = _load(Path(path))
    return metadata


def load_accepted_redfin_county_history(config: ProjectConfig) -> pd.DataFrame | None:
    """Read the accepted county keys and values from the live database.

    Fresh provisioning may have no database or fact table yet. Other failures,
    including locks and incompatible schemas, must remain visible to the caller.
    """
    database = config.root / config.pipeline["database_path"]
    if not database.exists():
        return None
    with duckdb.connect(str(database), read_only=True) as connection:
        table_exists = connection.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'analytics' AND table_name = 'fact_housing_observation'"
        ).fetchone()[0]
        if not table_exists:
            return None
        return connection.execute(
            "SELECT geo_id, variable_id, observation_date, value "
            "FROM analytics.fact_housing_observation WHERE source_id = ? "
            "ORDER BY geo_id, variable_id, observation_date",
            ["redfin_county_monthly"],
        ).df()


def _require_accepted_observations(incoming: pd.DataFrame, accepted: pd.DataFrame) -> None:
    """Permit revised values, but never lose any previously observed county key."""
    keys = ["geo_id", "variable_id", "observation_date"]
    missing = set([*keys, "value"]) - set(accepted.columns)
    if missing:
        raise ValueError(f"Accepted Redfin county history lacks required columns: {sorted(missing)}")
    previous = accepted.loc[accepted.value.notna(), keys].copy()
    current = incoming.loc[incoming.value.notna(), keys].copy()
    for frame in (previous, current):
        frame["observation_date"] = pd.to_datetime(frame["observation_date"], errors="raise")
        if frame[keys].isna().any().any():
            raise ValueError("Nonmissing Redfin county observations require complete geography/date/variable keys")
    lost = pd.MultiIndex.from_frame(previous).difference(pd.MultiIndex.from_frame(current))
    if len(lost):
        examples = "; ".join(
            f"{geo_id}/{variable_id}/{date.date()}" for geo_id, variable_id, date in lost[:5]
        )
        raise ValueError(
            f"Redfin county successor loses {len(lost)} accepted nonmissing observations "
            f"(missing row or newly missing value): {examples}. "
            "Replacement stopped; revised values and additional dates are allowed, "
            "but older observations are never spliced into this vintage."
        )


def clean_redfin_county_bundle(
    path: Path, record: dict, output_path: Path, *, accepted_history: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Replace the active county series with one complete reviewed NSA vintage."""
    path = Path(path)
    if record.get("source_id") != "redfin_county_monthly":
        raise ValueError("County bundle requires the redfin_county_monthly source identity")
    with path.open("rb") as stream:
        actual_checksum = _digest(stream)
    if actual_checksum != record.get("checksum_sha256") or path.name != record.get("source_filename"):
        raise ValueError("County bundle does not match its archived file-manifest record")
    long, source = _load(path)
    if record.get("provider_last_updated") and str(record["provider_last_updated"]) != source["provider_last_updated"]:
        raise ValueError("County archive record and provider LAST UPDATED disagree")
    long["observation_date"] = long["_end"]
    long["source_observation_date"] = long["_end"]
    long["period_start"] = long["_begin"]
    long["period_end"] = long["_end"]
    long["geo_id"] = "COUNTY_" + long["county_fips"]
    long["state_fips"] = "06"
    long["provider"] = "Redfin Data Center"
    long["native_frequency"] = "monthly"
    long["final_frequency"] = "monthly"
    for key, value in metadata_fields(record).items():
        if key != "provider_last_updated":
            long[key] = value
    long["is_seasonally_adjusted"] = False
    long["is_imputed"] = False
    long["is_interpolated"] = False
    if accepted_history is not None:
        _require_accepted_observations(long, accepted_history)
    return finalize(long, output_path)
