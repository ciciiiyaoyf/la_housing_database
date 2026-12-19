"""Current finance ratios use one verified statewide ZHVI release."""
from types import SimpleNamespace

import duckdb
import pandas as pd
import pytest

from src.cleaning.common import OBSERVATION_COLUMNS
from src.common.io import sha256_file
from src.geography.comparable_counties import COMPARABLE_COUNTY_FIPS
from src.housing_finance_monthly import accepted_zhvi
from src.housing_finance_monthly.pipeline import (
    _asset_lineage_rows, _completed_pmms_rates, _inclusive_cutoff, _manifest_asset,
)
from src.housing_finance_monthly.realtime import (
    NoEligibleVintageError, deterministic_vintage_id, select_latest_eligible_snapshot,
)
from src.housing_finance_monthly.sources import CALIFORNIA_COUNTY_NAME_TO_FIPS


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    config = SimpleNamespace(root=tmp_path, pipeline={"database_path": "test.duckdb"})
    monkeypatch.setattr(accepted_zhvi, "load_config", lambda root: config)
    for path in ["data/clean", "data/raw", "metadata"]:
        (tmp_path / path).mkdir(parents=True)
    records, rows = [], []
    for i, (date, received) in enumerate([("2026-01-31", "2026-02-05"), ("2026-02-28", "2026-03-05")]):
        path = tmp_path / f"data/raw/provider{i}.csv"
        raw = pd.DataFrame({"RegionName": list(CALIFORNIA_COUNTY_NAME_TO_FIPS), "StateName": "CA"})
        raw["2026-01-31"] = 999 if i else 100
        if i:
            raw[date] = 120
            raw.loc[raw.RegionName.isin(["Orange County", "Alpine County"]), "2026-01-31"] = None
        raw.to_csv(path, index=False)
        source = dict(source_id=accepted_zhvi.SOURCE, retrieved_at=received + "T11:00:00+00:00",
                      source_filename=path.name, checksum_sha256=sha256_file(path))
        records.append(dict(source, data_vintage=received, ingestion_status="downloaded",
                            relative_path=path.relative_to(tmp_path).as_posix()))
    # The main refresh has accepted the second release for its eight counties.
    for name, county in CALIFORNIA_COUNTY_NAME_TO_FIPS.items():
        if county not in COMPARABLE_COUNTY_FIPS:
            continue
        for date in ("2026-01-31", "2026-02-28"):
            point = pd.Timestamp(date)
            value = raw.loc[raw.RegionName.eq(name), date].item()
            rows.append(dict(source, observation_date=point, source_observation_date=point,
                             period_end=point, period_start=point.replace(day=1), variable_id="zhvi",
                             county_fips=county, state_fips="06", geo_id="COUNTY_" + county, value=value,
                             provider="Zillow Research", source_vintage=received, unit="USD",
                             native_frequency="monthly", final_frequency="monthly", is_imputed=False,
                             is_interpolated=False, is_seasonally_adjusted=True, transformation_id="fixture"))
    pd.DataFrame(records).to_csv(tmp_path / "metadata/raw_file_manifest.csv", index=False)
    clean = tmp_path / "data/clean/zillow_county_zhvi.parquet"
    pd.DataFrame(rows, columns=OBSERVATION_COLUMNS).to_parquet(clean, index=False)
    with duckdb.connect(str(tmp_path / "test.duckdb")) as con:
        con.execute("CREATE SCHEMA analytics")
        con.execute("CREATE SCHEMA metadata")
        con.execute("CREATE TABLE analytics.fact_housing_observation AS SELECT * FROM read_parquet(?)", [str(clean)])
        con.execute("""CREATE TABLE metadata.geography AS SELECT DISTINCT geo_id, state_fips, 'county' geo_type
                       FROM analytics.fact_housing_observation""")
    return tmp_path


def test_statewide_release_revises_both_groups_and_keeps_latest_nulls(workspace):
    history, assets = accepted_zhvi.load_finance_zhvi(workspace, None)
    assert len(history) == 116
    assert set(assets) == {"zillow"}
    assert assets["zillow"]["source_filename"] == "provider1.csv"
    assert assets["zillow"]["_clean_checksum_sha256"] == sha256_file(
        workspace / "data/clean/zillow_county_zhvi.parquet"
    )
    assert history.source_filename.eq("provider1.csv").all()
    for county in ["06037", "06009"]:
        assert history.loc[history.county_fips.eq(county), "zhvi"].tolist() == [999.0, 120.0]
    for county in ["06059", "06003"]:
        assert history.loc[history.county_fips.eq(county), "zhvi"].isna().sum() == 1


def test_c_excludes_later_releases_and_uses_one_eligible_vintage(workspace):
    cutoff = _inclusive_cutoff("2026-02-28")
    with pytest.raises(ValueError, match="retrieved after"):
        accepted_zhvi.load_finance_zhvi(workspace, cutoff)
    latest = _inclusive_cutoff("2026-03-05")
    history, _ = accepted_zhvi.load_finance_zhvi(workspace, latest)
    with pytest.raises(NoEligibleVintageError):
        select_latest_eligible_snapshot(history, cutoff)
    assert len(select_latest_eligible_snapshot(history, latest)) == 116
    before = deterministic_vintage_id(latest, history)
    history["checksum_sha256"] = "f" * 64
    assert deterministic_vintage_id(latest, history) != before
    assert deterministic_vintage_id(latest, history.sample(frac=1)) == deterministic_vintage_id(latest, history)


def test_lineage_resolves_anchor_and_target_from_same_file(workspace):
    history, assets = accepted_zhvi.load_finance_zhvi(workspace, None)
    requests = [
        dict(lineage_id="a" * 64, database_version="C", information_cutoff_date="2026-03-05",
             county_fips="06037", month=pd.Timestamp("2026-02-28"), variable_id="scenario",
             estimate_variant="central", input_role="zillow_hpi_" + role, reference_date=date,
             source_geography="county 06037", parameter_geography="county HPI ratio")
        for role, date in [("anchor", "2026-01-31"), ("target", "2026-02-28")]
    ]
    result = _asset_lineage_rows(requests, frame=history, record=assets["zillow"], source_frequency="monthly")
    assert result.source_filename.tolist() == ["provider1.csv", "provider1.csv"]
    assert result.retrieved_at.dt.month.tolist() == [3, 3]
    requests[1]["reference_date"] = "2025-12-31"
    with pytest.raises(ValueError, match="Missing county ZHVI point"):
        _asset_lineage_rows(requests, frame=history, record=assets["zillow"], source_frequency="monthly")


def test_refuse_mismatched_working_file(workspace):
    with duckdb.connect(str(workspace / "test.duckdb")) as con:
        con.execute("UPDATE analytics.fact_housing_observation SET value=123 WHERE county_fips='06037'")
    with pytest.raises(ValueError, match="clean working file"):
        accepted_zhvi.load_finance_zhvi(workspace, None)


@pytest.mark.parametrize(
    ("edit", "error"),
    [
        ("source_filename='provider0.csv'", "one accepted release"),
        ("value=100", "differs from the statewide release"),
        ("value=NULL", "differs from the statewide release"),
    ],
)
def test_refuse_mixed_or_divergent_history_even_if_clean_agrees(workspace, edit, error):
    with duckdb.connect(str(workspace / "test.duckdb")) as con:
        con.execute(f"UPDATE analytics.fact_housing_observation SET {edit} WHERE county_fips='06037'")
        frame = con.execute("SELECT * FROM analytics.fact_housing_observation").df()
    frame.to_parquet(workspace / "data/clean/zillow_county_zhvi.parquet", index=False)
    with pytest.raises(ValueError, match=error):
        accepted_zhvi.load_finance_zhvi(workspace, None)


def test_later_unaccepted_manifest_entry_cannot_change_supplemental_counties(workspace):
    path = workspace / "metadata/raw_file_manifest.csv"
    records = pd.read_csv(path, dtype=str)
    future = records.iloc[[0]].assign(retrieved_at="2026-03-15T12:30:00+00:00")
    pd.concat([records, future], ignore_index=True).to_csv(path, index=False)
    history, _ = accepted_zhvi.load_finance_zhvi(workspace, None)
    assert history.source_filename.eq("provider1.csv").all()


def test_newer_unaccepted_archive_is_not_used_for_single_snapshot_sources(workspace):
    path = workspace / "data/raw/provider0.csv"
    selected, _ = _manifest_asset(
        workspace, accepted_zhvi.SOURCE,
        accepted_identity=(path.name, sha256_file(path), "2026-02-05T11:00:00+00:00"),
    )
    assert selected == path


def test_c_excludes_partial_month_pmms_even_after_its_month_end():
    medians = pd.DataFrame({
        "variable_id": ["mortgage_rate_30y_monthly_median"] * 2 + ["mortgage_rate_30y_weekly"],
        "retrieved_at": ["2026-12-14T12:00:00Z"] * 3,
        "period_end": ["2026-11-30", "2026-12-31", "2026-12-10"],
    })
    medians["observation_date"] = medians.period_end
    for date in ["2026-12-16", "2026-12-31"]:
        result = _completed_pmms_rates(medians, _inclusive_cutoff(date))
        assert result.period_end.tolist() == ["2026-11-30"]
    with pytest.raises(FileNotFoundError, match="No completed monthly"):
        _completed_pmms_rates(medians, _inclusive_cutoff("2026-12-13"))
    medians.loc[0, "period_end"] = "2026-11-29"
    with pytest.raises(ValueError, match="invalid period end"):
        _completed_pmms_rates(medians, _inclusive_cutoff("2026-12-31"))
