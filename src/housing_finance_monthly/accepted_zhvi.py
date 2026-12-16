"""Assemble California finance HPI points without revising accepted county history."""
from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from src.cleaning.zillow import _validate_append_frame
from src.cleaning.zillow_history import load_accepted_zillow_history
from src.common.config import load_config
from src.common.finance_checkpoint import _inside
from src.common.io import sha256_file
from src.geography.comparable_counties import COMPARABLE_COUNTY_FIPS
from src.housing_finance_monthly.sources import CALIFORNIA_COUNTY_FIPS, read_all_ca_zillow_zhvi
from src.validation.retained_sources import _signature

SOURCE = "zillow_county_zhvi"
KEY = ["county_fips", "month"]


def _accepted(root: Path, cutoff: pd.Timestamp | None) -> tuple[pd.DataFrame, dict]:
    config = load_config(root)
    history, _ = load_accepted_zillow_history(config, SOURCE)
    _validate_append_frame(history, SOURCE, "finance history")
    if not history.geo_id.eq("COUNTY_" + history.county_fips).all():
        raise ValueError("Accepted ZHVI county identifiers disagree")
    # Pin a checksum for the matching clean file in the build manifest. Values
    # and individual source identities come from the published DuckDB facts.
    clean = root / "data/clean/zillow_county_zhvi.parquet"
    with duckdb.connect(str(root / config.pipeline["database_path"]), read_only=True) as con:
        if _signature(con, "analytics.fact_housing_observation WHERE source_id=?", [SOURCE]) != _signature(
            con, "read_parquet(?)", [str(clean)]
        ):
            raise ValueError("Accepted county ZHVI differs from the clean working file")
    dates = pd.to_datetime(history.retrieved_at, utc=True, format="mixed", errors="raise")
    if dates.isna().any():
        raise ValueError("Missing accepted ZHVI retrieval dates")
    history = history.assign(retrieved_at=dates).rename(columns={"observation_date": "month", "value": "zhvi"})
    if cutoff is not None:
        history = history.loc[dates.le(cutoff) & history.month.le(cutoff.tz_convert(None))]
    if not set(COMPARABLE_COUNTY_FIPS).issubset(history.county_fips):
        raise ValueError("Incomplete accepted county ZHVI coverage at the requested cutoff")
    history = history[KEY + ["source_observation_date", "zhvi", "source_id", "source_filename",
                            "source_vintage", "retrieved_at", "checksum_sha256", "quality_flag"]].copy()
    history["source_frequency"] = "monthly"
    history["release_date"] = pd.NaT
    history["source_release_dates"] = SOURCE + "=unavailable"
    return history, {"source_id": SOURCE, "relative_path": clean.relative_to(root).as_posix(),
                     "checksum_sha256": sha256_file(clean), "_point_provenance": True}


def load_finance_zhvi(root: Path, cutoff: pd.Timestamp | None) -> tuple[pd.DataFrame, dict]:
    """Use the accepted panel as-is and replay archived additions only outside it.

    The statewide finance universe includes 50 counties outside the general
    panel. For these, use the first local verified snapshot and append only
    later months per county, including published nulls. Never fill gaps in the
    accepted panel or pull observations past its approved end date.
    """
    history, record = _accepted(root, cutoff)
    assets = {"zillow": record}
    supplemental = set(CALIFORNIA_COUNTY_FIPS) - set(history.county_fips)
    pieces = [history]
    if supplemental:
        manifest = pd.read_csv(root / "metadata/raw_file_manifest.csv", dtype=str)
        rows = manifest.loc[manifest.source_id.eq(SOURCE) & manifest.ingestion_status.eq("downloaded")].copy()
        rows["_date"] = pd.to_datetime(rows.retrieved_at, utc=True, format="mixed", errors="raise")
        if rows._date.isna().any():
            raise ValueError("Missing statewide ZHVI retrieval dates")
        if cutoff is not None:
            rows = rows.loc[rows._date.le(cutoff)]
        rows = rows.sort_values(["_date", "source_filename"]).drop_duplicates("checksum_sha256")
        endpoints = {}
        for row in rows.to_dict("records"):
            path = _inside(root, root / row["relative_path"])
            if path.name != row["source_filename"] or sha256_file(path) != row["checksum_sha256"]:
                raise ValueError(f"Invalid statewide ZHVI archive identity: {path.name}")
            frame = read_all_ca_zillow_zhvi(path, source_metadata={
                "source_vintage": row["data_vintage"], "retrieved_at": row["_date"],
                "checksum_sha256": row["checksum_sha256"],
            })
            mask = frame.county_fips.isin(supplemental) & frame.month.le(history.month.max())
            if endpoints:
                mask &= frame.month.gt(frame.county_fips.map(endpoints))
            additions = frame.loc[mask].copy()
            if additions.empty:
                continue
            endpoints.update(additions.groupby("county_fips").month.max().to_dict())
            pieces.append(additions)
            assets[f"zillow_statewide_{len(assets)}"] = row
            if len(endpoints) == len(supplemental) and min(endpoints.values()) >= history.month.max():
                break
        if len(endpoints) != len(supplemental) or min(endpoints.values()) < history.month.max():
            raise ValueError("Statewide Zillow archives do not cover the accepted county endpoint")
    combined = pd.concat(pieces, ignore_index=True)
    if (set(combined.county_fips) != set(CALIFORNIA_COUNTY_FIPS) or combined.duplicated(KEY).any()
            or combined.zhvi.dropna().le(0).any()):
        raise ValueError("Invalid statewide county-month ZHVI panel")
    combined["accepted_monthly_history"] = True
    return combined.sort_values(KEY).reset_index(drop=True), assets
