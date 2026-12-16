"""Mixed-vintage county inputs must remain exact across integrated B and C builds."""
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
from src.housing_finance_monthly.realtime import deterministic_vintage_id, select_latest_eligible_snapshot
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
        raw.to_csv(path, index=False)
        source = dict(source_id=accepted_zhvi.SOURCE, retrieved_at=received + "T11:00:00+00:00",
                      source_filename=path.name, checksum_sha256=sha256_file(path))
        records.append(dict(source, data_vintage=received, ingestion_status="downloaded",
                            relative_path=path.relative_to(tmp_path).as_posix()))
        for county in COMPARABLE_COUNTY_FIPS:
            point = pd.Timestamp(date)
            # Different historical values in the database. Even a null is final.
            value = 90.0 if i == 0 else 120.0
            if county == "06059" and not i:
                value = None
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


def test_statewide_append_does_not_backfill_or_revise_panel(workspace):
    history, assets = accepted_zhvi.load_finance_zhvi(workspace, None)
    assert len(history) == 116
    assert len(assets) == 3  # accepted clean input and both statewide vintages
    assert history.loc[history.county_fips.eq("06037"), "zhvi"].tolist() == [90.0, 120.0]
    assert history.loc[history.county_fips.eq("06059"), "zhvi"].isna().sum() == 1
    assert history.loc[history.county_fips.eq("06003"), "zhvi"].tolist() == [100.0, 120.0]


def test_c_keeps_older_eligible_points_and_distinguishes_mixed_vintages(workspace):
    cutoff = _inclusive_cutoff("2026-02-28")
    early, records = accepted_zhvi.load_finance_zhvi(workspace, cutoff)
    assert len(early) == 58 and early.source_filename.eq("provider0.csv").all()
    assert len(records) == 2
    history, _ = accepted_zhvi.load_finance_zhvi(workspace, None)
    assert len(select_latest_eligible_snapshot(history, cutoff)) == 58
    latest = _inclusive_cutoff("2026-03-05")
    assert len(select_latest_eligible_snapshot(history, latest)) == 116
    before = deterministic_vintage_id(latest, history)
    history.loc[history.month.eq("2026-01-31"), "checksum_sha256"] = "f" * 64
    assert deterministic_vintage_id(latest, history) != before
    assert deterministic_vintage_id(latest, history.sample(frac=1)) == deterministic_vintage_id(latest, history)


def test_lineage_resolves_anchor_and_target_from_different_files(workspace):
    history, assets = accepted_zhvi.load_finance_zhvi(workspace, None)
    requests = [
        dict(lineage_id="a" * 64, database_version="C", information_cutoff_date="2026-03-05",
             county_fips="06037", month=pd.Timestamp("2026-02-28"), variable_id="scenario",
             estimate_variant="central", input_role="zillow_hpi_" + role, reference_date=date,
             source_geography="county 06037", parameter_geography="county HPI ratio")
        for role, date in [("anchor", "2026-01-31"), ("target", "2026-02-28")]
    ]
    result = _asset_lineage_rows(requests, frame=history, record=assets["zillow"], source_frequency="monthly")
    assert result.source_filename.tolist() == ["provider0.csv", "provider1.csv"]
    assert result.retrieved_at.dt.month.tolist() == [2, 3]
    requests[1]["reference_date"] = "2025-12-31"
    with pytest.raises(ValueError, match="Missing county ZHVI point"):
        _asset_lineage_rows(requests, frame=history, record=assets["zillow"], source_frequency="monthly")


def test_refuse_mismatched_working_file(workspace):
    with duckdb.connect(str(workspace / "test.duckdb")) as con:
        con.execute("UPDATE analytics.fact_housing_observation SET value=123 WHERE county_fips='06037'")
    with pytest.raises(ValueError, match="clean working file"):
        accepted_zhvi.load_finance_zhvi(workspace, None)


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
