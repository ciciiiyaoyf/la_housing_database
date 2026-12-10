import pandas as pd
import pytest

from src.cleaning.common import OBSERVATION_COLUMNS
from src.cleaning.zillow import (
    ZILLOW_APPEND_TRANSFORMATION_ID,
    clean_zillow,
    merge_zillow_append_only,
)


SOURCE = "zillow_zip_zhvi"


def observations(items, *, vintage="old", source_id=SOURCE):
    rows = []
    for geo, date, value in items:
        date = pd.Timestamp(date)
        row = {column: None for column in OBSERVATION_COLUMNS}
        row.update(
            observation_date=date, source_observation_date=date,
            period_start=date.to_period("M").start_time, period_end=date,
            geo_id=geo, variable_id="zhvi", value=value, reported_value=None,
            unit="USD", provider="Zillow Research", native_frequency="monthly",
            final_frequency="monthly", source_id=source_id,
            source_vintage="2026-09-22" if vintage == "old" else "2026-12-10",
            retrieved_at="2026-09-22T00:00:00+00:00" if vintage == "old" else "2026-12-10T00:00:00+00:00",
            source_filename=vintage + ".csv", checksum_sha256=("1" if vintage == "old" else "2") * 64,
            provider_last_updated="provider date " + vintage,
            transformation_id="old_transform" if vintage == "old" else "incoming_transform",
            is_imputed=False, is_interpolated=False, is_seasonally_adjusted=True,
            quality_flag=None,
        )
        rows.append(row)
    return pd.DataFrame(rows, columns=OBSERVATION_COLUMNS)


def test_append_keeps_absent_early_months_and_revised_overlap_unchanged():
    old = observations([
        ("ZIP_90001", "2000-01-31", 100.0),
        ("ZIP_90001", "2000-02-29", 101.0),
        ("ZIP_90001", "2026-07-31", None),
        ("ZIP_90001", "2026-08-31", 200.0),
    ])
    new = observations([
        ("ZIP_90001", "2000-03-31", 105.0),
        ("ZIP_90001", "2026-07-31", 199.0),
        ("ZIP_90001", "2026-08-31", 250.0),
        ("ZIP_90001", "2026-09-30", 201.0),
        ("ZIP_90001", "2026-10-31", None),
    ], vintage="new")
    before_old = old.copy(deep=True)
    before_new = new.copy(deep=True)
    result, audit = merge_zillow_append_only(old, new, source_id=SOURCE)
    pd.testing.assert_frame_equal(result.iloc[:len(old)], old, check_dtype=False)
    pd.testing.assert_frame_equal(old, before_old)
    pd.testing.assert_frame_equal(new, before_new)
    added = result.iloc[len(old):]
    assert added.observation_date.tolist() == [pd.Timestamp("2026-09-30"), pd.Timestamp("2026-10-31")]
    assert added.source_filename.eq("new.csv").all()
    assert added.checksum_sha256.eq("2" * 64).all()
    assert added.transformation_id.eq(ZILLOW_APPEND_TRANSFORMATION_ID).all()
    assert pd.isna(added.iloc[-1].value)
    assert audit["appended_rows"] == 2
    assert audit["appended_nonmissing"] == 1
    assert audit["overlapping_value_revisions_ignored"] == 2
    assert audit["historical_incoming_rows_ignored"] == 1


def test_missing_zip_retained_new_zip_only_after_source_endpoint():
    old = observations([
        ("ZIP_90001", "2026-07-31", 100.0),
        ("ZIP_90002", "2026-08-31", 200.0),
    ])
    new = observations([
        ("ZIP_90001", "2026-08-31", 101.0),
        ("ZIP_90001", "2026-09-30", 102.0),
        ("ZIP_90003", "2026-08-31", 300.0),
        ("ZIP_90003", "2026-09-30", 301.0),
    ], vintage="new")
    result, audit = merge_zillow_append_only(old, new, source_id=SOURCE)
    assert len(result) == 5
    pd.testing.assert_frame_equal(result.iloc[:2], old, check_dtype=False)
    assert result.loc[result.geo_id.eq("ZIP_90003"), "observation_date"].tolist() == [pd.Timestamp("2026-09-30")]
    assert audit["missing_incoming_geographies_retained"] == ["ZIP_90002"]
    assert audit["new_geographies"] == ["ZIP_90003"]
    assert audit["appended_rows_by_geography"] == {"ZIP_90001": 2, "ZIP_90003": 1}


def test_append_is_idempotent_without_changing_lineage():
    old = observations([("ZIP_90001", "2026-08-31", 100.0)])
    new = observations([("ZIP_90001", "2026-08-31", 500.0), ("ZIP_90001", "2026-09-30", 101.0)], vintage="new")
    first, _ = merge_zillow_append_only(old, new, source_id=SOURCE)
    second, audit = merge_zillow_append_only(first, new, source_id=SOURCE)
    pd.testing.assert_frame_equal(first, second)
    assert audit["appended_rows"] == 0


def test_new_geographies_require_live_registry_approval_when_supplied():
    old = observations([("ZIP_90001", "2026-08-31", 100.0)])
    new = observations([("ZIP_90003", "2026-09-30", 301.0)], vintage="new")
    with pytest.raises(ValueError, match="outside approved live registry"):
        merge_zillow_append_only(old, new, source_id=SOURCE, approved_geo_ids={"ZIP_90001"})
    result, audit = merge_zillow_append_only(old, new, source_id=SOURCE, approved_geo_ids={"ZIP_90001", "ZIP_90003"})
    assert len(result) == 2
    assert audit["new_geographies"] == ["ZIP_90003"]


@pytest.mark.parametrize("column,bad", [
    ("source_id", "zillow_zip_zori_smoothed_sa"),
    ("variable_id", "zori_smoothed_sa"),
    ("unit", "index"),
    ("native_frequency", "quarterly"),
    ("final_frequency", "annual"),
    ("is_seasonally_adjusted", False),
    ("is_interpolated", True),
    ("source_filename", None),
    ("checksum_sha256", "not-a-checksum"),
    ("geo_id", "ZCTA_90001"),
    ("observation_date", pd.Timestamp("2026-09-01")),
    ("period_end", pd.Timestamp("2026-08-31")),
    ("value", float("inf")),
])
def test_incompatible_incoming_rejected(column, bad):
    old = observations([("ZIP_90001", "2026-08-31", 100.0)])
    new = observations([("ZIP_90001", "2026-09-30", 101.0)], vintage="new")
    new.loc[0, column] = bad
    with pytest.raises(ValueError):
        merge_zillow_append_only(old, new, source_id=SOURCE)


@pytest.mark.parametrize("which", ["accepted", "incoming"])
def test_duplicate_keys_rejected(which):
    old = observations([("ZIP_90001", "2026-08-31", 100.0)])
    new = observations([("ZIP_90001", "2026-09-30", 101.0)], vintage="new")
    if which == "accepted": old = pd.concat([old, old], ignore_index=True)
    else: new = pd.concat([new, new], ignore_index=True)
    with pytest.raises(ValueError, match="duplicate observation keys"):
        merge_zillow_append_only(old, new, source_id=SOURCE)


def test_empty_baseline_is_explicit_initial_load():
    old = observations([])
    new = observations([("ZIP_90001", "2000-03-31", 100.0)], vintage="new")
    result, audit = merge_zillow_append_only(old, new, source_id=SOURCE)
    assert len(result) == 1
    assert audit["initial_load"] is True


def test_append_clean_atomic_failure_and_preserved_output(tmp_path):
    old = observations([("ZIP_90001", "2026-08-31", 100.0)])
    output = tmp_path / "accepted.parquet"
    old.to_parquet(output, index=False)
    before = output.read_bytes()
    raw = tmp_path / "zillow.csv"
    pd.DataFrame({"RegionName": ["90001"], "CountyName": ["Los Angeles County"], "StateName": ["CA"], "2026-09-30": [101.0]}).to_csv(raw, index=False)
    record = {"source_id": SOURCE, "data_vintage": "2026-12-10", "retrieved_at": "2026-12-10T00:00:00+00:00", "source_filename": raw.name, "checksum_sha256": "2" * 64}
    result = clean_zillow(raw, record, SOURCE, output, accepted_history=old, update_strategy="append_only")
    assert result.attrs["append_diagnostics"]["appended_rows"] == 1
    pd.testing.assert_frame_equal(result.iloc[:1], old, check_dtype=False)
    preserved_bytes = output.read_bytes()
    bad = old.copy()
    bad.loc[0, "unit"] = "index"
    with pytest.raises(ValueError, match="incompatible unit"):
        clean_zillow(raw, record, SOURCE, output, accepted_history=bad, update_strategy="append_only")
    assert output.read_bytes() == preserved_bytes
    assert before != preserved_bytes


def test_append_clean_requires_live_history(tmp_path):
    with pytest.raises(ValueError, match="requires accepted history"):
        clean_zillow(tmp_path / "not_read.csv", {}, SOURCE, tmp_path / "not_written.parquet", update_strategy="append_only")


@pytest.mark.parametrize("raw_value,expected", [
    (301.0, "outside approved live registry"),
    ("invalid measurement", "nonnumeric values"),
])
def test_invalid_incoming_rejected_before_any_output_write(tmp_path, monkeypatch, raw_value, expected):
    old = observations([("ZIP_90001", "2026-08-31", 100.0)])
    raw = tmp_path / "zillow.csv"
    pd.DataFrame({"RegionName": ["90003"], "CountyName": ["Los Angeles County"], "StateName": ["CA"], "2026-09-30": [raw_value]}).to_csv(raw, index=False)
    record = {"source_id": SOURCE, "data_vintage": "2026-12-10", "retrieved_at": "2026-12-10T00:00:00+00:00", "source_filename": raw.name, "checksum_sha256": "2" * 64}

    def must_not_write(*args, **kwargs):
        pytest.fail("Invalid incoming observation reached output normalization/write")

    monkeypatch.setattr("src.cleaning.zillow.finalize", must_not_write)
    output = tmp_path / "new_directory" / "accepted.parquet"
    with pytest.raises(ValueError, match=expected):
        clean_zillow(raw, record, SOURCE, output, accepted_history=old, update_strategy="append_only", approved_geo_ids={"ZIP_90001"})
    assert not output.parent.exists()
