"""Use the same verified Zillow release for the entire California HPI panel."""
from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from src.cleaning.zillow import validate_zillow_frame
from src.cleaning.zillow_history import load_accepted_zillow_history
from src.common.config import load_config
from src.common.finance_checkpoint import _inside
from src.common.io import sha256_file
from src.geography.comparable_counties import COMPARABLE_COUNTY_FIPS
from src.housing_finance_monthly.sources import CALIFORNIA_COUNTY_FIPS, read_all_ca_zillow_zhvi
from src.validation.retained_sources import _signature

SOURCE = "zillow_county_zhvi"
KEY = ["county_fips", "month"]
IDENTITY = ["source_filename", "source_vintage", "checksum_sha256", "retrieved_at"]


def _accepted(root: Path, cutoff: pd.Timestamp | None) -> tuple[pd.DataFrame, dict]:
    config = load_config(root)
    history, _ = load_accepted_zillow_history(config, SOURCE)
    validate_zillow_frame(history, SOURCE, "finance history")
    if not history.geo_id.eq("COUNTY_" + history.county_fips).all():
        raise ValueError("Accepted ZHVI county identifiers disagree")
    if set(history.county_fips) != set(COMPARABLE_COUNTY_FIPS):
        raise ValueError("Incomplete comparison-county ZHVI coverage")
    if len(history[IDENTITY].drop_duplicates()) != 1:
        raise ValueError("County ZHVI requires one accepted release. Run the full system refresh first.")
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
    if cutoff is not None and dates.gt(cutoff).any():
        raise ValueError("The accepted county ZHVI release was retrieved after the requested cutoff")
    history = history.assign(retrieved_at=dates).rename(columns={"observation_date": "month", "value": "zhvi"})
    history = history[KEY + ["source_observation_date", "zhvi", "source_id", "source_filename",
                            "source_vintage", "retrieved_at", "checksum_sha256", "quality_flag"]].copy()
    history["source_frequency"] = "monthly"
    history["release_date"] = pd.NaT
    history["source_release_dates"] = SOURCE + "=unavailable"
    return history, {"_clean_path": clean.relative_to(root).as_posix(),
                     "_clean_checksum_sha256": sha256_file(clean), "_point_provenance": True}


def load_finance_zhvi(root: Path, cutoff: pd.Timestamp | None) -> tuple[pd.DataFrame, dict]:
    """Pin all 58 counties to the release that passed the main DuckDB refresh."""
    history, clean = _accepted(root, cutoff)
    snapshot = history.iloc[0]
    manifest = pd.read_csv(root / "metadata/raw_file_manifest.csv", dtype=str)
    # A later download can exist on disk even if it failed source or database QA.
    rows = manifest.loc[
        manifest.source_id.eq(SOURCE) & manifest.ingestion_status.eq("downloaded")
        & manifest.source_filename.eq(snapshot.source_filename)
        & manifest.checksum_sha256.eq(snapshot.checksum_sha256)
        & manifest.data_vintage.eq(snapshot.source_vintage)
    ]
    if (len(rows) != 1
            or pd.to_datetime(rows.iloc[0].retrieved_at, utc=True) != snapshot.retrieved_at):
        raise ValueError("Expected one verified statewide ZHVI archive matching the accepted release")
    record = rows.iloc[0].dropna().to_dict()
    path = _inside(root, root / record["relative_path"])
    if path.name != snapshot.source_filename or sha256_file(path) != snapshot.checksum_sha256:
        raise ValueError(f"Invalid statewide ZHVI archive identity: {path.name}")
    statewide = read_all_ca_zillow_zhvi(path, source_metadata=snapshot[IDENTITY].to_dict())
    if (set(statewide.county_fips) != set(CALIFORNIA_COUNTY_FIPS)
            or statewide.duplicated(KEY).any()
            or not statewide.source_observation_date.eq(statewide.month).all()):
        raise ValueError("Invalid statewide county-month ZHVI panel")
    # Compare the complete overlapping grid, including nulls and discontinued
    # months. An inner join alone would miss one-sided gaps.
    panel = statewide.county_fips.isin(COMPARABLE_COUNTY_FIPS)
    match = history[KEY + ["zhvi"]].merge(
        statewide.loc[panel, KEY + ["zhvi"]], on=KEY, how="outer", validate="1:1", indicator=True,
    )
    equal = match.zhvi_x.eq(match.zhvi_y) | (match.zhvi_x.isna() & match.zhvi_y.isna())
    if not (match["_merge"].eq("both") & equal.fillna(False)).all():
        raise ValueError("Accepted county ZHVI differs from the statewide release")
    combined = pd.concat([history, statewide.loc[~panel]], ignore_index=True)
    if cutoff is not None:
        combined = combined.loc[combined.month.le(cutoff.tz_convert(None))]
        if combined.empty:
            raise ValueError("No ZHVI observations at the requested cutoff")
    return combined.sort_values(KEY).reset_index(drop=True), {"zillow": {**record, **clean}}
