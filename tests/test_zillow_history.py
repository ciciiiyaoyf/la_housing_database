from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd
import pytest

from src.cleaning.common import OBSERVATION_COLUMNS
from src.cleaning.zillow_history import (
    ZILLOW_APPEND_SOURCES,
    load_accepted_zillow_history,
    zillow_history_policy,
)
from src.common.config import ProjectConfig


SOURCE = "zillow_zip_zhvi"


def _config(root: Path, **pipeline) -> ProjectConfig:
    return ProjectConfig(
        root=root, verified_at="test", sources=(),
        pipeline={"database_path": "data/test.duckdb", **pipeline},
        variables=(), geographies=(), crosswalk_version="test",
    )


def _observations(source_id=SOURCE) -> pd.DataFrame:
    rows = []
    for date, value, vintage in [
        ("2026-08-31", None, "accepted-old"),
        ("2026-09-30", 123.0, "accepted-new"),
    ]:
        row = {column: None for column in OBSERVATION_COLUMNS}
        row.update(
            observation_date=pd.Timestamp(date),
            source_observation_date=pd.Timestamp(date),
            period_start=pd.Timestamp(date).to_period("M").start_time,
            period_end=pd.Timestamp(date),
            source_id=source_id,
            geo_id="ZIP_90001" if "_zip_" in source_id else "COUNTY_06037",
            variable_id="zori_smoothed_sa" if "_zori_" in source_id else "zhvi",
            value=value, source_vintage=vintage, source_filename=vintage + ".csv",
            checksum_sha256=("a" if vintage == "accepted-old" else "b") * 64,
            retrieved_at="2026-10-01T00:00:00Z", transformation_id=vintage + "_transform",
        )
        rows.append(row)
    return pd.DataFrame(rows, columns=OBSERVATION_COLUMNS)


def _create_live_database(config: ProjectConfig, observations: pd.DataFrame) -> Path:
    database = config.root / config.pipeline["database_path"]
    database.parent.mkdir(parents=True, exist_ok=True)
    geographies = pd.DataFrame([
        ("ZIP_90001", "postal_zip", "06037", "06"),
        ("ZIP_90003", "postal_zip", "06037", "06"),
        ("ZCTA_90001", "zcta", "06037", "06"),
        ("ZIP_92602", "postal_zip", "06059", "06"),
        ("COUNTY_06037", "county", "06037", "06"),
        ("COUNTY_06059", "county", "06059", "06"),
        ("COUNTY_32003", "county", "32003", "32"),
    ], columns=["geo_id", "geo_type", "county_fips", "state_fips"])
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE SCHEMA analytics")
        connection.execute("CREATE SCHEMA metadata")
        connection.register("fixture_observations", observations)
        connection.register("fixture_geographies", geographies)
        connection.execute("CREATE TABLE analytics.fact_housing_observation AS SELECT * FROM fixture_observations")
        connection.execute("CREATE TABLE metadata.geography AS SELECT * FROM fixture_geographies")
    return database


def test_missing_live_database_does_not_create_one_or_use_stale_clean(tmp_path):
    config = _config(tmp_path)
    clean_path = tmp_path / "data" / "clean" / f"{SOURCE}.parquet"
    clean_path.parent.mkdir(parents=True)
    _observations().to_parquet(clean_path, index=False)
    with pytest.raises(FileNotFoundError, match="requires the existing accepted DuckDB"):
        load_accepted_zillow_history(config, SOURCE)
    assert not (tmp_path / config.pipeline["database_path"]).exists()


def test_empty_source_requires_explicit_bootstrap(tmp_path):
    config = _config(tmp_path)
    _create_live_database(config, _observations("zillow_zip_zori_smoothed_sa"))
    with pytest.raises(ValueError, match="explicit initial source bootstrap"):
        load_accepted_zillow_history(config, SOURCE)


def test_live_values_and_lineage_override_stale_clean_without_mutating_database(tmp_path, monkeypatch):
    config = _config(tmp_path)
    expected = _observations()
    other_source = _observations("zillow_zip_zori_smoothed_sa")
    database = _create_live_database(config, pd.concat([expected.iloc[::-1], other_source], ignore_index=True))
    before = database.read_bytes()
    stale = expected.copy()
    stale["value"] = 999.0
    stale["source_filename"] = "stale-clean.csv"
    clean_path = tmp_path / "data" / "clean" / f"{SOURCE}.parquet"
    clean_path.parent.mkdir()
    stale.to_parquet(clean_path, index=False)
    actual_connect = duckdb.connect
    connection_options = []

    def capture_connect(*args, **kwargs):
        connection_options.append(kwargs)
        return actual_connect(*args, **kwargs)

    monkeypatch.setattr("src.cleaning.zillow_history.duckdb.connect", capture_connect)
    accepted, approved = load_accepted_zillow_history(config, SOURCE)
    assert connection_options == [{"read_only": True}]
    assert list(accepted.columns) == OBSERVATION_COLUMNS
    assert accepted["source_id"].eq(SOURCE).all()
    assert accepted["observation_date"].tolist() == expected["observation_date"].tolist()
    assert pd.isna(accepted.iloc[0]["value"])
    assert accepted.iloc[1]["value"] == 123.0
    for column in ("source_vintage", "source_filename", "retrieved_at", "checksum_sha256", "transformation_id"):
        assert accepted[column].tolist() == expected[column].tolist()
    assert approved == {"ZIP_90001", "ZIP_90003"}
    assert database.read_bytes() == before


def test_county_registry_excludes_postal_zip_zcta_and_non_california_counties(tmp_path):
    config = _config(tmp_path)
    source_id = "zillow_county_zhvi"
    _create_live_database(config, _observations(source_id))
    accepted, approved = load_accepted_zillow_history(config, source_id)
    assert len(accepted) == 2
    assert approved == {"COUNTY_06037", "COUNTY_06059"}


@pytest.mark.parametrize("source_id", ["zillow_zip_zori_nsa", "redfin_zip_monthly", "zillow_unknown"])
def test_loader_refuses_unsupported_or_inactive_source_before_opening_database(tmp_path, source_id):
    with pytest.raises(ValueError, match="Not an active Zillow source"):
        load_accepted_zillow_history(_config(tmp_path), source_id)


def test_absent_history_policy_preserves_legacy_replace_default(tmp_path):
    assert zillow_history_policy(_config(tmp_path), SOURCE) == "replace"


@pytest.mark.parametrize("source_id", sorted(ZILLOW_APPEND_SOURCES))
def test_append_policy_accepts_each_active_zillow_source(tmp_path, source_id):
    config = _config(tmp_path, source_history_update_policies={source_id: "append_only"})
    assert zillow_history_policy(config, source_id) == "append_only"
    assert zillow_history_policy(config, "redfin_zip_monthly") == "replace"


@pytest.mark.parametrize("policies", [None, [], "append_only"])
def test_policy_configuration_requires_mapping(tmp_path, policies):
    config = _config(tmp_path, source_history_update_policies=policies)
    with pytest.raises(ValueError, match="must be a mapping"):
        zillow_history_policy(config, SOURCE)


@pytest.mark.parametrize("policies", [
    {SOURCE: "replace"},
    {SOURCE: "append"},
    {"redfin_zip_monthly": "append_only"},
    {"zillow_zip_zori_nsa": "append_only"},
    {SOURCE: "append_only", "misspelled_source": "append_only"},
])
def test_policy_configuration_rejects_unsupported_strategy_or_source_anywhere(tmp_path, policies):
    config = _config(tmp_path, source_history_update_policies=policies)
    with pytest.raises(ValueError, match="Unsupported source history update policy"):
        zillow_history_policy(config, SOURCE)
