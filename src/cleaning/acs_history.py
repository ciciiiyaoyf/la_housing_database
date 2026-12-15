"""Verify accepted ACS observations before merging a new Summary File vintage."""

from pathlib import Path
import re

import duckdb
import pandas as pd

from src.cleaning.common import OBSERVATION_COLUMNS

KEY = ["observation_date", "geo_id", "variable_id"]


def _read_history(database: Path, source_id: str) -> pd.DataFrame:
    """Require matching physical clean/fact observations with unique original lineage."""
    if not database.is_file() or not re.fullmatch(r"census_acs_5year_b\d{5}", source_id):
        raise ValueError(f"Missing accepted ACS database or invalid source {source_id}")
    with duckdb.connect(str(database), read_only=True) as con:
        stored = {row[0] for row in con.execute(
            "SELECT table_schema || '.' || table_name FROM information_schema.tables "
            "WHERE table_catalog=current_database() AND table_type='BASE TABLE'"
        ).fetchall()}
        table = f"clean.{source_id}"
        if not {table, "analytics.fact_housing_observation", "raw.file_manifest"} <= stored:
            raise ValueError(f"Accepted ACS history requires stored clean, fact and manifest tables for {source_id}")
        # The combined fact stores reported_value as text. Compare it numerically
        # and reject nonnumeric values rather than converting those to nulls.
        fields = ", ".join(
            f'CAST("{col}" AS DOUBLE) AS "{col}"' if col in {"value", "reported_value"}
            else f'"{col}"' for col in OBSERVATION_COLUMNS
        )
        clean = con.execute(f"SELECT {fields} FROM {table} ORDER BY ALL").df()
        facts = con.execute(
            f"SELECT {fields} FROM analytics.fact_housing_observation WHERE source_id=? ORDER BY ALL",
            [source_id],
        ).df()
        if clean.empty or not clean.source_id.eq(source_id).all() or clean.duplicated(KEY).any():
            raise ValueError(f"Invalid or duplicate accepted ACS history for {source_id}")
        try:
            pd.testing.assert_frame_equal(clean, facts, check_dtype=False, check_exact=True)
        except AssertionError as exc:
            raise ValueError(f"Accepted clean and fact rows differ for {source_id}") from exc
        bad_origins = con.execute(f"""
            WITH origins AS (
                SELECT DISTINCT source_id, source_vintage AS data_vintage, retrieved_at,
                                source_filename, checksum_sha256 FROM {table}
            )
            SELECT o.source_filename FROM origins o LEFT JOIN raw.file_manifest m
                USING (source_id, data_vintage, retrieved_at, source_filename, checksum_sha256)
            GROUP BY o.source_filename, o.source_id, o.data_vintage, o.retrieved_at, o.checksum_sha256
            HAVING count(m.source_id) <> 1 OR trim(o.source_filename) = ''
                OR trim(o.data_vintage) = '' OR try_cast(o.retrieved_at AS TIMESTAMPTZ) IS NULL
                OR NOT regexp_full_match(o.checksum_sha256, '[a-fA-F0-9]{{64}}')
        """).fetchall()
        if bad_origins:
            raise ValueError(f"Missing or ambiguous accepted ACS provenance for {source_id}")
    return clean


def merge_accepted_history(
    database: Path, source_id: str, fresh: pd.DataFrame, start: int, end: int,
) -> tuple[pd.DataFrame, int]:
    """Retain the original rows and append only after exact overlap verification."""
    accepted = _read_history(database, source_id)
    latest = accepted.observation_date.max().year
    if latest > end:
        raise ValueError(f"{source_id} requested end {end} precedes accepted vintage {latest}")
    accepted = accepted.loc[accepted.observation_date.dt.year >= start]
    first = fresh.observation_date.min().year
    if first > latest and not (first == 2022 and latest == 2021):
        raise ValueError(f"No ACS Summary File overlap with accepted {source_id} through {latest}")
    overlap = fresh.loc[fresh.observation_date.dt.year <= latest]
    reference = accepted.loc[accepted.observation_date.dt.year >= first]
    fields = ["value", "reported_value", "unit", "quality_flag", "period_start", "period_end"]
    try:
        pd.testing.assert_frame_equal(
            reference.set_index(KEY)[fields].sort_index(),
            overlap.set_index(KEY)[fields].sort_index(),
            check_dtype=False, check_exact=True,
        )
    except AssertionError as exc:
        raise ValueError(
            f"ACS Summary File differs from accepted {source_id} in {first}-{latest}. "
            "Review geography, values, missing cells and vintage definitions."
        ) from exc
    additions = fresh.loc[fresh.observation_date.dt.year > latest]
    merged = pd.concat([accepted, additions], ignore_index=True) if len(additions) else accepted
    return merged, len(overlap)
