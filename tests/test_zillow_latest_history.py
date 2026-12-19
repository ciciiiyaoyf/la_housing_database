"""Verify replacement of the full active Zillow history without touching live data."""

import json

import duckdb
import pandas as pd
import pytest

from src.cleaning.runner import clean_sources
from src.cleaning.zillow import (
    ZILLOW_HISTORY_TRANSFORMATION_ID, ZILLOW_SOURCE_IDS, ZillowHistoryGuards, clean_zillow,
)
from src.common.config import ProjectConfig, SourceConfig
from src.common.io import sha256_file
from src.geography.comparable_counties import COMPARABLE_COUNTIES
from src.refresh_sources import AcceptedSourceUnavailable, _require_retained_source


ZORI = "zillow_zip_zori_smoothed_sa"


def _wide(source_id, end="2026-08"):
    county = "_county_" in source_id
    names = [name for _, name in COMPARABLE_COUNTIES] if county else [
        str(90001 + k) for k in range(12)
    ]
    frame = pd.DataFrame({
        "RegionName": names, "StateName": "CA", "RegionType": "county" if county else "zip",
        "CountyName": "Los Angeles County",
    })
    for i, month in enumerate(pd.period_range("2025-09", end, freq="M")):
        frame[str(month.end_time.date())] = 1000.0 + i
    return frame


def _archive(path, frame, source_id, date):
    frame.to_csv(path, index=False)
    return {
        "source_id": source_id, "source_filename": path.name, "data_vintage": date,
        "retrieved_at": date + "T12:00:00Z", "checksum_sha256": sha256_file(path),
    }


def _old(root, source_id=ZORI):
    frame = _wide(source_id)
    frame.loc[1, "2026-07-31"] = None
    raw = root / "old.csv"
    record = _archive(raw, frame, source_id, "2026-09-22")
    return clean_zillow(raw, record, source_id, root / "old.parquet")


@pytest.mark.parametrize("source_id", sorted(ZILLOW_SOURCE_IDS))
def test_full_release_replaces_values_nulls_and_lineage_for_every_feed(tmp_path, source_id):
    old = _old(tmp_path, source_id)
    new = _wide(source_id, "2026-11")
    new.loc[0, "2026-08-31"] = 1100.0
    new.loc[2, "2026-06-30"] = None
    raw = tmp_path / "new.csv"
    record = _archive(raw, new, source_id, "2026-12-16")
    output = tmp_path / "clean.parquet"
    first = clean_zillow(raw, record, source_id, output, accepted_history=old,
                         update_strategy="latest_verified_history")
    audit = first.attrs["history_diagnostics"]
    assert audit["overlapping_value_revisions"] == 1
    assert audit["overlapping_revised_from_null"] == 1
    assert audit["overlapping_revised_to_null"] == 1
    assert audit["clean_checksum_sha256"] == sha256_file(output)
    assert first.source_filename.eq("new.csv").all()
    assert first.checksum_sha256.eq(record["checksum_sha256"]).all()
    assert first.transformation_id.eq(ZILLOW_HISTORY_TRANSFORMATION_ID).all()
    assert first.value.isna().sum() == 1
    assert first.loc[first.observation_date.eq("2026-08-31"), "value"].max() == 1100.0
    assert first.loc[first.observation_date.eq("2026-07-31"), "value"].notna().all()
    pd.testing.assert_frame_equal(pd.read_parquet(output), first.reset_index(drop=True))
    again = clean_zillow(raw, record, source_id, output, accepted_history=first,
                         update_strategy="latest_verified_history")
    pd.testing.assert_frame_equal(first, again)
    assert again.attrs["history_diagnostics"]["overlapping_value_revisions"] == 0


def test_runner_audits_omitted_zip_and_accepts_entire_new_zip_history(tmp_path, monkeypatch):
    old = _old(tmp_path)
    new = _wide(ZORI, "2026-11")
    new.loc[0, "RegionName"] = "90019"
    raw = tmp_path / "new.csv"
    record = _archive(raw, new, ZORI, "2026-12-16")
    config = ProjectConfig(
        root=tmp_path, verified_at="test", variables=(), geographies=(), crosswalk_version="test",
        sources=(SourceConfig(ZORI, "Zillow Research", "ZIP ZORI", "", "", "monthly", ("postal_zip",), "csv"),),
        pipeline={"source_history_update_policies": {ZORI: "latest_verified_history"}},
    )
    monkeypatch.setattr("src.cleaning.runner.raw_path_for_vintage", lambda *_: (raw, record))
    monkeypatch.setattr("src.cleaning.runner.load_accepted_zillow_history",
                        lambda *_: (old, set(old.geo_id) | {"ZIP_90019"}))
    with pytest.raises(ValueError, match="historical-vintage"):
        clean_sources(config, source_filter=ZORI, vintage="2026-08-01")
    (frame,), (event,) = clean_sources(config, source_filter=ZORI)
    assert "ZIP_90001" not in set(frame.geo_id)
    assert frame.geo_id.eq("ZIP_90019").sum() == 15
    assert event["transformation_id"] == ZILLOW_HISTORY_TRANSFORMATION_ID
    assert event["output_rows"] == len(frame)
    assert event["source_filename"] == record["source_filename"]
    assert event["checksum_sha256"] == record["checksum_sha256"]
    receipt = tmp_path / "output/coverage" / f"{ZORI}_latest_verified_history.json"
    audit = json.loads(receipt.read_text())
    assert audit["new_geographies"] == ["ZIP_90019"]
    assert audit["missing_incoming_geographies"] == ["ZIP_90001"]
    assert audit["lost_nonmissing_by_geography"] == {"ZIP_90001": 12}


@pytest.mark.parametrize("problem,message", [
    ("missing_column", "missing calendar months"),
    ("missing_geographies", "lost too many geographies"),
    ("null_month", "without any values"),
    ("null_history", "per-geography loss"),
    ("many_nulls", "prior nonmissing values"),
    ("older_endpoint", "latest observation regressed"),
    ("stale_file", "predates the accepted release"),
    ("bad_checksum", "checksum"),
    ("wrong_type", "RegionType"),
    ("unregistered", "outside approved live registry"),
    ("invalid_number", "nonnumeric values"),
    ("negative", "must be positive"),
    ("late_start", "lost too many early months"),
    ("sparse_revision", "incomplete recent month coverage"),
    ("sparse_new_month", "incomplete recent month coverage"),
    ("future_month", "after retrieval"),
])
def test_rejected_release_never_replaces_previous_parquet(tmp_path, problem, message):
    old = _old(tmp_path)
    new = _wide(ZORI)
    if problem == "missing_column":
        new = new.drop(columns="2026-05-31")
    elif problem == "missing_geographies":
        new = new.iloc[2:]
    elif problem == "null_month":
        new["2026-05-31"] = None
    elif problem == "null_history":
        new.loc[0, "2026-01-31":] = None
    elif problem == "many_nulls":
        new.loc[:4, "2026-01-31":] = None
    elif problem == "older_endpoint":
        new = new.drop(columns="2026-08-31")
    elif problem == "wrong_type":
        new.loc[0, "RegionType"] = "zcta"
    elif problem == "unregistered":
        new.loc[0, "RegionName"] = "90099"
    elif problem == "invalid_number":
        new["2026-08-31"] = "abc"
    elif problem == "negative":
        new.loc[0, "2026-08-31"] = -1
    elif problem == "late_start":
        new = new.drop(columns="2025-09-30")
    elif problem == "sparse_revision":
        new.loc[1:, "2026-08-31"] = None
    elif problem == "sparse_new_month":
        new = _wide(ZORI, "2026-11")
        new.loc[1:, "2026-09-30"] = None
    elif problem == "future_month":
        new = _wide(ZORI, "2027-01")
    raw = tmp_path / "new.csv"
    date = "2026-08-01" if problem == "stale_file" else "2026-12-16"
    record = _archive(raw, new, ZORI, date)
    if problem == "bad_checksum":
        record["checksum_sha256"] = "0" * 64
    output = tmp_path / "old.parquet"
    original = sha256_file(output)
    with pytest.raises(ValueError, match=message):
        clean_zillow(
            raw, record, ZORI, output, accepted_history=old, approved_geo_ids=set(old.geo_id),
            update_strategy="latest_verified_history",
            history_guards=ZillowHistoryGuards(maximum_lost_values_per_geography=5, maximum_start_shift_months=0),
        )
    assert sha256_file(output) == original


@pytest.mark.parametrize("column", ["value", "source_filename"])
def test_failure_retains_only_parquet_matching_accepted_duckdb(tmp_path, column):
    old = _old(tmp_path)
    config = ProjectConfig(
        root=tmp_path, verified_at="test", variables=(), geographies=(), crosswalk_version="test",
        sources=(), pipeline={"database_path": "accepted.duckdb",
                              "source_history_update_policies": {ZORI: "latest_verified_history"}},
    )
    with duckdb.connect(str(tmp_path / "accepted.duckdb")) as con:
        con.execute("CREATE SCHEMA analytics")
        con.execute("CREATE TABLE analytics.fact_housing_observation AS SELECT * FROM old")
    path = tmp_path / "data/clean" / f"{ZORI}.parquet"
    path.parent.mkdir(parents=True)
    old.to_parquet(path, index=False)
    _require_retained_source(config, ZORI)
    old.loc[0, column] = 9999 if column == "value" else "different.csv"
    old.to_parquet(path, index=False)
    with pytest.raises(AcceptedSourceUnavailable, match="differs from accepted DuckDB"):
        _require_retained_source(config, ZORI)
