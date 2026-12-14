"""Verify explicitly pinned historical monthly county permits in accepted DuckDB."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import hashlib
import json
import re

import duckdb
import pandas as pd

from src.cleaning.common import OBSERVATION_COLUMNS
from src.common.config import ProjectConfig


_SOURCE = "census_bps_county"
_MEASURES = {"permits_1_unit", "permits_2_to_4_units", "permits_5_plus_units", "permits_total"}
_IDENTITY = ["source_vintage", "retrieved_at", "source_filename"]
_DATES = ("observation_date", "source_observation_date", "period_start", "period_end")


def county_month_observations_sha256(frame: pd.DataFrame) -> str:
    """Hash ordered observation content independently of the archive retrieval event.

    Canonical JSON keeps every observation column except the three event fields.
    The fact table stores reported units as decimal text and the clean table as
    integers. Both representations must encode the exact same whole-unit counts.
    """
    if len(frame) != 4 or set(frame["variable_id"]) != _MEASURES:
        raise ValueError("Expected four distinct monthly county BPS measures")
    columns = [name for name in OBSERVATION_COLUMNS if name not in _IDENTITY]
    records = frame[columns].sort_values("variable_id").to_dict("records")
    for row in records:
        for field in _DATES:
            row[field] = pd.Timestamp(row[field]).isoformat()
        for field in ("value", "reported_value"):
            try:
                number = Decimal(str(row[field]))
            except InvalidOperation as exc:
                raise ValueError(f"Invalid monthly county BPS {field}") from exc
            if not number.is_finite() or not 0 <= number < 2**63 or number != number.to_integral_value():
                raise ValueError(f"Invalid monthly county BPS {field}")
            row[field] = int(number)
    content = json.dumps(records, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def load_accepted_county_month(config: ProjectConfig, period: str) -> pd.DataFrame:
    """Return the original clean rows only when both stored copies and lineage agree."""
    if not isinstance(period, str) or not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", period):
        raise ValueError("County BPS retention requires a YYYY-MM period")
    try:
        pin = config.pipeline["census_bps"]["retained_county_months"][period]
        checksum, digest = pin["checksum_sha256"], pin["observations_sha256"]
        database = config.root / config.pipeline["database_path"]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"County BPS retention not configured for {period}") from exc
    if not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in (checksum, digest)):
        raise ValueError(f"Invalid county BPS retention hashes for {period}")
    if not database.is_file():
        raise ValueError("Accepted DuckDB database is missing")
    try:
        month = pd.Period(period, freq="M")
        first, last = month.start_time, month.end_time.normalize()
        with duckdb.connect(str(database), read_only=True) as con:
            stored = {row[0] for row in con.execute(
                "SELECT table_schema || '.' || table_name FROM information_schema.tables "
                "WHERE table_catalog=current_database() AND table_type='BASE TABLE'"
            ).fetchall()}
            if not {"clean.census_bps_county", "analytics.fact_housing_observation", "raw.file_manifest"} <= stored:
                raise ValueError("Accepted county BPS verification requires stored clean, fact and manifest tables")
            frames = []
            for table in ("clean.census_bps_county", "analytics.fact_housing_observation"):
                query = (f"SELECT {', '.join(OBSERVATION_COLUMNS)} FROM {table} "
                         "WHERE observation_date >= ? AND observation_date < ?")
                params = [first.date(), (last + pd.Timedelta(days=1)).date()]
                if table.startswith("analytics."):
                    query += " AND source_id = ?"
                    params.append(_SOURCE)
                frame = con.execute(query + " ORDER BY variable_id", params).df()
                if county_month_observations_sha256(frame) != digest:
                    raise ValueError(f"County BPS {period} observations differ from approved hash in {table}")
                frames.append(frame)
            clean, fact = frames
            expected = {
                "source_id": _SOURCE, "checksum_sha256": checksum, "geo_id": "COUNTY_06037",
                "county_fips": "06037", "state_fips": "06", "unit": "units",
                "period_start": first, "source_observation_date": first,
                "period_end": last, "observation_date": last,
            }
            if any(not clean[field].eq(value).fillna(False).all() for field, value in expected.items()):
                raise ValueError(f"County BPS {period} source, period or geography mismatch")
            identity = clean[_IDENTITY].drop_duplicates()
            if len(identity) != 1 or not clean[_IDENTITY].equals(fact[_IDENTITY]):
                raise ValueError(f"Inconsistent county BPS {period} archive identity")
            vintage, retrieved, filename = identity.iloc[0]
            if (not isinstance(filename, str) or not filename.strip()
                    or pd.isna(pd.Timestamp(vintage)) or pd.isna(pd.Timestamp(retrieved))):
                raise ValueError(f"Incomplete county BPS {period} archive identity")
            matches = con.execute(
                "SELECT archive_period, ingestion_status FROM raw.file_manifest "
                "WHERE source_id=? AND data_vintage=? AND retrieved_at=? "
                "AND source_filename=? AND checksum_sha256=?",
                [_SOURCE, vintage, retrieved, filename, checksum],
            ).fetchall()
            if (len(matches) != 1 or matches[0][0] != period
                    or matches[0][1] not in {"downloaded", "recovered_after_interrupted_batch",
                                            "retained_from_accepted_database"}):
                raise ValueError(f"Missing or ambiguous accepted county BPS {period} manifest identity")
            # Restore the nullable string representation used by common.finalize.
            # DuckDB's Python None and pandas' NA differ under exact comparison.
            clean["provider_last_updated"] = clean["provider_last_updated"].astype("string")
            return clean
    except (duckdb.Error, OSError, TypeError, OverflowError) as exc:
        raise ValueError(f"Cannot verify accepted county BPS {period} in DuckDB") from exc
