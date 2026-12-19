"""Zillow wide CSV cleaning."""

from __future__ import annotations

import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

import pandas as pd

from src.cleaning.common import OBSERVATION_COLUMNS, finalize, metadata_fields, month_end
from src.common.io import sha256_file
from src.geography.comparable_counties import (
    COMPARABLE_COUNTY_FIPS,
    comparable_county_fips,
)

DATE_COLUMN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ZILLOW_APPEND_TRANSFORMATION_ID = "zillow_preserve_history_append_new_months_v1"
ZILLOW_HISTORY_TRANSFORMATION_ID = "zillow_latest_verified_history_v1"
ZILLOW_SOURCE_IDS = frozenset({
    "zillow_county_zhvi", "zillow_zip_zhvi",
    "zillow_county_zori_smoothed_sa", "zillow_zip_zori_smoothed_sa",
})
_SERIES_KEYS = ["source_id", "variable_id", "geo_id"]
_OBSERVATION_KEYS = [*_SERIES_KEYS, "observation_date"]


def _validate_new_geographies(
    accepted_history: pd.DataFrame,
    incoming: pd.DataFrame,
    approved_geo_ids: set[str] | None,
) -> None:
    """Require new geographies to be registered when a live registry is supplied."""
    if approved_geo_ids is None:
        return
    new_geographies = set(incoming["geo_id"].astype(str)) - set(accepted_history["geo_id"].astype(str))
    unregistered = sorted(new_geographies - approved_geo_ids)
    if unregistered:
        raise ValueError(f"Zillow incoming new geographies outside approved live registry: {unregistered}")


def validate_zillow_frame(frame: pd.DataFrame, source_id: str, label: str) -> None:
    """Check the active Zillow observation contract and source provenance."""
    missing = set(OBSERVATION_COLUMNS) - set(frame.columns)
    if missing:
        raise ValueError(f"Zillow {label} missing observation columns: {sorted(missing)}")
    if frame.empty:
        return
    expected_variable = "zori_smoothed_sa" if "_zori_" in source_id else "zhvi"
    expected = {
        "source_id": source_id,
        "variable_id": expected_variable,
        "unit": "USD/month" if expected_variable == "zori_smoothed_sa" else "USD",
        "provider": "Zillow Research",
        "native_frequency": "monthly",
        "final_frequency": "monthly",
        "is_seasonally_adjusted": True,
        "is_imputed": False,
        "is_interpolated": False,
    }
    for column, value in expected.items():
        if not frame[column].notna().all() or not frame[column].eq(value).all():
            raise ValueError(f"Zillow {label} incompatible {column}; expected {value!r}")
    geo_pattern = r"ZIP_\d{5}" if "_zip_" in source_id else r"COUNTY_\d{5}"
    if not frame["geo_id"].astype("string").str.fullmatch(geo_pattern).fillna(False).all():
        raise ValueError(f"Zillow {label} invalid geography identifiers")
    for column in ("source_vintage", "retrieved_at", "source_filename", "checksum_sha256", "transformation_id"):
        if frame[column].isna().any() or frame[column].astype(str).str.strip().eq("").any():
            raise ValueError(f"Zillow {label} missing provenance: {column}")
    if not frame["checksum_sha256"].astype("string").str.fullmatch(r"[0-9a-fA-F]{64}").fillna(False).all():
        raise ValueError(f"Zillow {label} invalid checksum_sha256")
    dates = pd.to_datetime(frame["observation_date"], errors="coerce")
    if dates.isna().any() or not dates.eq(month_end(dates)).all():
        raise ValueError(f"Zillow {label} observation dates must be valid month ends")
    if frame.assign(observation_date=dates).duplicated(_OBSERVATION_KEYS).any():
        raise ValueError(f"Zillow {label} duplicate observation keys")
    for column, expected_dates in (
        ("source_observation_date", dates),
        ("period_end", dates),
        ("period_start", dates.dt.to_period("M").dt.start_time),
    ):
        actual = pd.to_datetime(frame[column], errors="coerce")
        if actual.isna().any() or not actual.eq(expected_dates).all():
            raise ValueError(f"Zillow {label} incompatible {column}")
    numeric = pd.to_numeric(frame["value"], errors="coerce")
    if (frame["value"].notna() & numeric.isna()).any():
        raise ValueError(f"Zillow {label} contains nonnumeric values")
    if numeric.isin([float("inf"), float("-inf")]).any():
        raise ValueError(f"Zillow {label} contains nonfinite values")


@dataclass(frozen=True)
class ZillowHistoryGuards:
    minimum_geography_share: float = 0.90
    minimum_nonmissing_share: float = 0.90
    maximum_start_shift_months: int = 12
    maximum_lost_values_per_geography: int = 36

    def __post_init__(self) -> None:
        for share in (self.minimum_geography_share, self.minimum_nonmissing_share):
            if not 0 < share <= 1:
                raise ValueError("Zillow history coverage shares must be in (0, 1]")
        for count in (self.maximum_start_shift_months, self.maximum_lost_values_per_geography):
            if not isinstance(count, int) or count < 0:
                raise ValueError("Zillow history loss limits must be nonnegative integers")


def _history_diagnostics(
    accepted: pd.DataFrame, incoming: pd.DataFrame, guards: ZillowHistoryGuards,
) -> dict[str, object]:
    """Measure changes against old keys only. Never splice older rents into the release."""
    source = incoming.iloc[0]
    for key in ("source_filename", "source_vintage", "retrieved_at", "checksum_sha256"):
        if incoming[key].nunique() != 1:
            raise ValueError(f"Zillow release mixes {key} values")
    prior_retrieval = pd.to_datetime(accepted.retrieved_at, utc=True, format="mixed").max()
    retrieval = pd.to_datetime(source.retrieved_at, utc=True)
    if retrieval < prior_retrieval:
        raise ValueError("Zillow incoming archive predates the accepted release")
    old_dates = pd.to_datetime(accepted.observation_date)
    dates = incoming.observation_date.dt.to_period("M")
    prior_start, prior_end = old_dates.min(), old_dates.max()
    start, end = incoming.observation_date.min(), incoming.observation_date.max()
    if end < prior_end:
        raise ValueError("Zillow latest observation regressed")
    if end.to_period("M") > retrieval.tz_localize(None).to_period("M"):
        raise ValueError("Zillow observation month is after retrieval")
    if start > prior_start + pd.offsets.MonthEnd(guards.maximum_start_shift_months):
        raise ValueError("Zillow release lost too many early months")
    old_geos = set(accepted.geo_id)
    geos = set(incoming.geo_id)
    if len(old_geos & geos) < guards.minimum_geography_share * len(old_geos):
        raise ValueError("Zillow release lost too many geographies")
    months = pd.period_range(dates.min(), dates.max(), freq="M")
    # Duplicate keys are already rejected, so the full grid proves that each
    # series includes every calendar month, including explicit provider nulls.
    if len(incoming) != len(months) * len(geos):
        raise ValueError("Zillow release has missing calendar months")
    if incoming.groupby("observation_date").value.count().eq(0).any():
        raise ValueError("Zillow release has a calendar month without any values")
    if incoming.value.le(0).any():
        raise ValueError("Zillow rent and home values must be positive when present")

    prior = accepted.assign(observation_date=old_dates).set_index(_OBSERVATION_KEYS).value
    latest = incoming.set_index(_OBSERVATION_KEYS).value
    overlap = latest.reindex(prior.index)
    lost = prior.notna() & overlap.isna()
    remaining = int(prior.count() - lost.sum())
    if remaining < guards.minimum_nonmissing_share * prior.count():
        raise ValueError("Zillow release lost too many prior nonmissing values")
    loss_by_geo = lost[lost].groupby(level="geo_id").size()
    excessive = loss_by_geo[loss_by_geo.index.isin(geos) &
                            (loss_by_geo > guards.maximum_lost_values_per_geography)]
    if not excessive.empty:
        raise ValueError(f"Zillow per-geography loss exceeds limit: {excessive.to_dict()}")
    # New columns have no prior keys. A sparse release could otherwise pass
    # the overall history check on the strength of years of unchanged data.
    baseline = set(accepted.loc[old_dates.eq(prior_end) & accepted.value.notna(), "geo_id"])
    recent = incoming.loc[incoming.observation_date.ge(prior_end)]
    coverage = (recent.geo_id.isin(baseline) & recent.value.notna()).groupby(recent.observation_date).sum()
    sparse = coverage[coverage < guards.minimum_nonmissing_share * len(baseline)]
    if not sparse.empty:
        raise ValueError(f"Zillow incomplete recent month coverage: {sparse.to_dict()}")
    shared = prior.index.isin(latest.index)
    revised = prior.notna() & overlap.notna() & prior.ne(overlap)
    return {
        "strategy": "latest_verified_history",
        "transformation_id": ZILLOW_HISTORY_TRANSFORMATION_ID,
        "source_id": source.source_id,
        "source_filename": source.source_filename,
        "checksum_sha256": source.checksum_sha256,
        "source_vintage": source.source_vintage,
        "retrieved_at": source.retrieved_at,
        "prior_rows": len(accepted), "incoming_rows": len(incoming),
        "prior_nonmissing": int(prior.count()), "incoming_nonmissing": int(latest.count()),
        "prior_source_start": prior_start.date().isoformat(),
        "incoming_source_start": start.date().isoformat(),
        "prior_source_endpoint": prior_end.date().isoformat(),
        "incoming_source_endpoint": end.date().isoformat(),
        "new_geographies": sorted(geos - old_geos),
        "missing_incoming_geographies": sorted(old_geos - geos),
        "lost_nonmissing_by_geography": loss_by_geo.to_dict(),
        "overlapping_value_revisions": int(revised.sum()),
        "overlapping_revised_to_null": int((lost & shared).sum()),
        "overlapping_revised_from_null": int((prior.isna() & overlap.notna()).sum()),
        "omitted_prior_keys": int((~shared).sum()),
        "added_keys": len(incoming) - int(shared.sum()),
        "guards": asdict(guards),
    }


def merge_zillow_append_only(
    accepted_history: pd.DataFrame,
    incoming: pd.DataFrame,
    *,
    source_id: str,
    approved_geo_ids: set[str] | None = None,
) -> tuple[pd.DataFrame, dict[str, object]]:
    """Keep accepted rows and append genuinely later observations with lineage.

    Existing series use their own accepted calendar endpoint, including null-valued
    rows. A newly registered geography may only add dates after the source-wide
    accepted endpoint. Historical revisions, backfills and geography disappearances
    never change the accepted rows. The caller supplies the live geography registry
    to validate newly appearing geographies before they can be accepted.
    """
    if source_id not in ZILLOW_SOURCE_IDS:
        raise ValueError(f"Unsupported Zillow append source: {source_id}")
    validate_zillow_frame(accepted_history, source_id, "accepted history")
    validate_zillow_frame(incoming, source_id, "incoming history")
    _validate_new_geographies(accepted_history, incoming, approved_geo_ids)
    if set(accepted_history.columns) != set(incoming.columns):
        raise ValueError("Zillow append frames must have matching observation columns")
    old = accepted_history.copy(deep=True)
    new = incoming.loc[:, old.columns].copy(deep=True)
    old_keys = old.assign(observation_date=pd.to_datetime(old["observation_date"]))
    new_keys = new.assign(observation_date=pd.to_datetime(new["observation_date"]))
    old_geos = set(old["geo_id"].astype(str))
    incoming_geos = set(new["geo_id"].astype(str))
    if old.empty:
        additions = new.copy()
        ignored = new.iloc[0:0]
        overlap = pd.DataFrame(columns=["value_old", "value_new"])
        source_endpoint = pd.NaT
    else:
        source_endpoint = old_keys["observation_date"].max()
        endpoints = old_keys.groupby(_SERIES_KEYS, dropna=False)["observation_date"].max()
        candidate_series = pd.MultiIndex.from_frame(new_keys[_SERIES_KEYS])
        cutoffs = pd.Series(endpoints.reindex(candidate_series).to_numpy(), index=new.index)
        cutoffs = pd.to_datetime(cutoffs).fillna(source_endpoint)
        append_mask = new_keys["observation_date"].gt(cutoffs)
        additions = new.loc[append_mask].copy()
        ignored = new.loc[~append_mask]
        overlap = old_keys[_OBSERVATION_KEYS + ["value"]].merge(
            new_keys[_OBSERVATION_KEYS + ["value"]], on=_OBSERVATION_KEYS,
            how="inner", suffixes=("_old", "_new"), validate="one_to_one",
        )
    # This ID describes only newly accepted rows. Existing transformation lineage
    # remains byte-for-byte as represented in the accepted frame's cell values.
    additions["transformation_id"] = ZILLOW_APPEND_TRANSFORMATION_ID
    changed = ~(
        overlap["value_old"].eq(overlap["value_new"]).fillna(False)
        | (overlap["value_old"].isna() & overlap["value_new"].isna())
    )
    merged = pd.concat([old, additions], ignore_index=True)
    validate_zillow_frame(merged, source_id, "merged history")
    diagnostics: dict[str, object] = {
        "strategy": "append_only",
        "transformation_id": ZILLOW_APPEND_TRANSFORMATION_ID,
        "initial_load": old.empty,
        "accepted_rows_preserved": len(old),
        "incoming_rows": len(new),
        "appended_rows": len(additions),
        "appended_nonmissing": int(additions["value"].notna().sum()),
        "overlapping_rows_ignored": len(overlap),
        "overlapping_value_revisions_ignored": int(changed.sum()),
        "historical_incoming_rows_ignored": len(ignored) - len(overlap),
        "prior_source_endpoint": source_endpoint.isoformat() if pd.notna(source_endpoint) else "",
        "new_geographies": sorted(incoming_geos - old_geos),
        "missing_incoming_geographies_retained": sorted(old_geos - incoming_geos),
        "appended_rows_by_geography": {str(k): int(v) for k, v in additions.groupby("geo_id").size().items()},
    }
    return merged, diagnostics


def _la_rows(path: Path, geography: str) -> pd.DataFrame:
    """Select eight comparison counties or LA postal ZIPs from a national file."""

    selected: list[pd.DataFrame] = []
    for chunk in pd.read_csv(path, chunksize=2500, low_memory=False, dtype={"RegionName": "string"}):
        if geography == "county":
            name = chunk.get("RegionName", pd.Series(index=chunk.index, dtype=str))
            state = chunk.get(
                "StateName",
                chunk.get("State", pd.Series(index=chunk.index, dtype=str)),
            )
            county_fips = name.map(comparable_county_fips)
            mask = county_fips.notna()
            mask &= state.astype(str).str.strip().isin({"CA", "California"})
        else:
            county = chunk.get(
                "CountyName", pd.Series(index=chunk.index, dtype=str)
            )
            state = chunk.get(
                "StateName",
                chunk.get("State", pd.Series(index=chunk.index, dtype=str)),
            )
            mask = county.astype(str).str.strip().eq("Los Angeles County")
            mask &= state.astype(str).str.strip().isin({"CA", "California"})
        if mask.any():
            piece = chunk.loc[mask].copy()
            if geography == "county":
                piece["_county_fips"] = county_fips.loc[mask].astype("string")
            selected.append(piece)
    return pd.concat(selected, ignore_index=True) if selected else pd.DataFrame()


def clean_zillow(
    path: Path,
    record: dict[str, str],
    source_id: str,
    output_path: Path,
    *,
    accepted_history: pd.DataFrame | None = None,
    update_strategy: str = "replace",
    approved_geo_ids: set[str] | None = None,
    history_guards: ZillowHistoryGuards = ZillowHistoryGuards(),
) -> pd.DataFrame:
    if update_strategy not in {"replace", "append_only", "latest_verified_history"}:
        raise ValueError(f"Unsupported Zillow update strategy: {update_strategy}")
    if update_strategy != "replace" and accepted_history is None:
        raise ValueError(f"Zillow {update_strategy} requires accepted history from the live database")
    if update_strategy == "latest_verified_history":
        if source_id not in ZILLOW_SOURCE_IDS or accepted_history.empty:
            raise ValueError(f"Zillow history validation needs an accepted active source: {source_id}")
        if path.name != record["source_filename"] or sha256_file(path) != record["checksum_sha256"]:
            raise ValueError("Zillow source filename or checksum does not match the archive manifest")
    geography = "zip" if "_zip_" in source_id else "county"
    if "_zori_" in source_id:
        if not source_id.endswith("_zori_smoothed_sa"):
            raise ValueError(f"Unsupported inactive Zillow ZORI source: {source_id}")
        variable_id = "zori_smoothed_sa"
    else:
        variable_id = "zhvi"
    source = _la_rows(path, geography)
    if source.empty:
        scope = "configured comparison counties" if geography == "county" else "Los Angeles County ZIPs"
        raise ValueError(f"No {scope} found in {path.name}")
    if update_strategy == "latest_verified_history":
        if "RegionType" not in source or not source.RegionType.eq(geography).fillna(False).all():
            raise ValueError(f"Expected Zillow RegionType {geography}")
        if any(re.fullmatch(r"\d{4}-\d{2}-\d{2}\.\d+", str(c)) for c in source.columns):
            raise ValueError("Zillow release has duplicate calendar columns")
    if geography == "county":
        observed_counties = set(source["_county_fips"].dropna().astype(str))
        missing_counties = sorted(set(COMPARABLE_COUNTY_FIPS) - observed_counties)
        if missing_counties:
            raise ValueError(
                "Zillow source is missing configured comparison counties: "
                f"{missing_counties}"
            )
        if source["_county_fips"].duplicated().any():
            raise ValueError("Zillow source has duplicate comparison-county rows")
    date_columns = [column for column in source.columns if DATE_COLUMN.match(str(column))]
    if not date_columns:
        raise ValueError(f"Zillow schema change: no ISO date columns in {path.name}")
    id_columns = [column for column in source.columns if column not in date_columns]
    long = source.melt(
        id_vars=id_columns,
        value_vars=date_columns,
        var_name="source_observation_date",
        value_name="value",
    )
    long["source_observation_date"] = pd.to_datetime(long["source_observation_date"])
    long["observation_date"] = month_end(long["source_observation_date"])
    long["period_start"] = long["observation_date"].dt.to_period("M").dt.start_time
    long["period_end"] = long["observation_date"]
    if geography == "county":
        long["county_fips"] = long["_county_fips"].astype("string")
        long["state_fips"] = "06"
        long["geo_id"] = "COUNTY_" + long["county_fips"]
    else:
        postal_zip = (
            long["RegionName"]
            .astype(str)
            .str.replace(r"\.0$", "", regex=True)
            .str.zfill(5)
        )
        long["geo_id"] = "ZIP_" + postal_zip
    long["variable_id"] = variable_id
    long["unit"] = "USD" if variable_id == "zhvi" else "USD/month"
    long["provider"] = "Zillow Research"
    long["native_frequency"] = "monthly"
    long["final_frequency"] = "monthly"
    for key, value in metadata_fields(record).items():
        long[key] = value
    long["transformation_id"] = (
        f"{source_id}_comparable_county_wide_to_long_v1"
        if geography == "county"
        else f"{source_id}_wide_to_long_v1"
    )
    long["is_imputed"] = False
    long["is_interpolated"] = False
    long["is_seasonally_adjusted"] = variable_id in {
        "zhvi",
        "zori_smoothed_sa",
    }
    long["quality_flag"] = None
    if update_strategy == "replace":
        return finalize(long, output_path)
    # Reject malformed values before finalize's ordinary numeric normalization
    # could coerce them to missing values.
    validate_zillow_frame(accepted_history, source_id, "accepted history")
    validate_zillow_frame(long.reindex(columns=OBSERVATION_COLUMNS), source_id, "incoming history")
    # Check registration before even writing the normalized staging file.
    _validate_new_geographies(accepted_history, long, approved_geo_ids)
    # Stage both normalization and merge validation away from the active output.
    # A malformed new vintage must not replace the accepted clean file.
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".zillow_clean_", dir=output_path.parent) as staging:
        staged = Path(staging)
        if update_strategy == "latest_verified_history":
            long["transformation_id"] = ZILLOW_HISTORY_TRANSFORMATION_ID
            candidate = staged / "latest.parquet"
            incoming = finalize(long, candidate)
            diagnostics = _history_diagnostics(accepted_history, incoming, history_guards)
            diagnostics["clean_checksum_sha256"] = sha256_file(candidate)
            candidate.replace(output_path)
            incoming.attrs["history_diagnostics"] = diagnostics
            return incoming
        incoming = finalize(long, staged / "incoming.parquet")
        merged, diagnostics = merge_zillow_append_only(
            accepted_history, incoming, source_id=source_id,
            approved_geo_ids=approved_geo_ids,
        )
        merged.to_parquet(staged / "merged.parquet", index=False)
        (staged / "merged.parquet").replace(output_path)
    merged.attrs["append_diagnostics"] = diagnostics
    return merged
