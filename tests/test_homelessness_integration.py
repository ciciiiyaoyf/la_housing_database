from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd
import pytest

from src.cleaning.hdis import DATA_RESOURCE_ID, ROLLING_PERIOD
from src.common.config import ROOT, ProjectConfig, SourceConfig
from src.database.build import _register_homelessness_supplement_tables
from src.harmonization.build import _select_homelessness_sources
from src.reporting.static_browser import _load_export_config, _selected_query
from src.validation.homelessness import (
    HDIS_SOURCE, HUD_SOURCE, LAHSA_SOURCE, PERIODS, PIT_IDS,
    homelessness_supplement_failures,
)


TOTAL = "hud_pit_overall_homeless_annual"
UNSHELTERED = "hud_pit_unsheltered_homeless_annual"


def _row(source_id=HUD_SOURCE, *, year=2021, variable_id=UNSHELTERED,
         value=None, geo_id="COC_CA-600", vintage="2026-08-07", retrieved=None):
    return {
        "observation_date": pd.Timestamp(year, 12, 31),
        "geo_id": geo_id, "variable_id": variable_id, "value": value,
        "reported_value": value, "source_id": source_id,
        "source_vintage": vintage, "retrieved_at": retrieved or f"{vintage}T00:00:00+00:00",
        "source_filename": f"{source_id}.json", "checksum_sha256": "a" * 64,
        "county_fips": None, "state_fips": "06",
        "native_frequency": "annual_point_in_time", "final_frequency": "annual",
        "is_imputed": False, "is_interpolated": False,
    }


def _config(root: Path, source_ids=(HUD_SOURCE, LAHSA_SOURCE, HDIS_SOURCE)):
    return ProjectConfig(
        root=root, verified_at="2026-09-30",
        sources=tuple(SourceConfig(
            source_id=source_id, provider="Fixture official provider",
            dataset_name="Fixture PIT source", source_page_url="https://example.gov/pit",
            download_url="https://example.gov/pit.json", native_frequency="annual_point_in_time",
            geography_levels=("continuum_of_care",), file_format="json",
        ) for source_id in source_ids),
        pipeline={}, variables=tuple({"variable_id": item} for item in PIT_IDS),
        geographies=(), crosswalk_version="fixture",
    )


def _fixture_files(root: Path, *, rolling=False):
    interim = root / "data/interim"
    clean = root / "data/clean"
    interim.mkdir(parents=True)
    clean.mkdir(parents=True)
    metrics = ["M1a", "M1b", "M2", "M3", "M4", "M5", "M6", "PIT Count"]
    native_rows = []
    clean_rows = []
    for location, geo_level, geo_id in [
        ("CA-600 Los Angeles CoC", "coc", "COC_CA-600"),
        ("Los Angeles County", "county", "06037"),
        ("California", "state", "06"),
    ]:
        for metric in metrics:
            row = {
                "_id": len(native_rows) + 1, "Location": location, "Metric": metric,
                "native_geography_level": geo_level, "native_geo_id": geo_id,
                "source_resource_id": DATA_RESOURCE_ID, "provider_last_updated": "2026-08-04",
                **{field: _row(HDIS_SOURCE)[field] for field in (
                    "source_id", "source_vintage", "retrieved_at", "source_filename", "checksum_sha256",
                )},
            }
            for year, period in zip(range(2020, 2026), PERIODS, strict=True):
                row[period] = "0.5" if metric == "M5" else "10"
                if year == 2021 and metric in {"M1b", "PIT Count"}:
                    row[period] = "N/A"
                if rolling and metric == "M6" and year == 2025:
                    row[period] = ""
                if geo_level == "coc" and metric in {"M1b", "PIT Count"}:
                    clean_rows.append(_row(
                        HDIS_SOURCE, year=year, variable_id=TOTAL if metric == "PIT Count" else UNSHELTERED,
                        value=None if row[period] == "N/A" else 10,
                    ))
            if rolling:
                row[ROLLING_PERIOD] = {"M5": "0.4", "M6": "", "PIT Count": "N/A"}.get(metric, "11")
            native_rows.append(row)
    native = pd.DataFrame(native_rows)
    native.to_parquet(interim / "ca_hdis_system_performance_native.parquet", index=False)
    pd.DataFrame([{
        "column": column, "type": "text", "label": column, "description": "Fixture provider description",
    } for column in ("Location", "Metric", *PERIODS, *([ROLLING_PERIOD] if rolling else []))]).to_parquet(
        interim / "ca_hdis_system_performance_dictionary.parquet", index=False,
    )
    pd.DataFrame(clean_rows).to_parquet(clean / f"{HDIS_SOURCE}.parquet", index=False)
    hud = pd.DataFrame([_row()])
    lahsa = pd.DataFrame([_row(LAHSA_SOURCE, year=2026, variable_id=item, value=10) for item in sorted(PIT_IDS)])
    hud.to_parquet(clean / f"{HUD_SOURCE}.parquet", index=False)
    lahsa.to_parquet(clean / f"{LAHSA_SOURCE}.parquet", index=False)
    return pd.concat([hud, lahsa], ignore_index=True), native


def test_pit_priority_keeps_hud_null_and_ignores_later_lower_provider():
    frame = pd.DataFrame([
        _row(value=None),
        _row(LAHSA_SOURCE, value=222, vintage="2026-09-29"),
        _row(HDIS_SOURCE, value=333, vintage="2026-09-30"),
    ])
    selected = _select_homelessness_sources(frame)
    assert len(selected) == 1
    assert selected.iloc[0]["source_id"] == HUD_SOURCE
    assert pd.isna(selected.iloc[0]["value"])


def test_pit_latest_revision_applies_within_preferred_source_only():
    frame = pd.DataFrame([
        _row(value=100, vintage="2026-08-01"),
        _row(value=101, vintage="2026-08-07", retrieved="2026-08-07T01:00:00Z"),
        _row(value=102, vintage="2026-08-07", retrieved="2026-08-07T02:00:00Z"),
        _row(LAHSA_SOURCE, value=222, vintage="2026-09-29"),
    ])
    selected = _select_homelessness_sources(frame)
    assert selected.iloc[0]["value"] == 102
    assert selected.iloc[0]["source_id"] == HUD_SOURCE


def test_hdis_only_key_is_comparison_only_and_nonpit_rows_unchanged():
    other = _row("other_source", variable_id="existing_other_variable", value=12)
    hdis = _row(HDIS_SOURCE, geo_id="COC_CA-500", value=99)
    lahsa = _row(LAHSA_SOURCE, year=2026, value=44)
    selected = _select_homelessness_sources(pd.DataFrame([hdis, other, lahsa]))
    assert len(selected) == 2
    assert not selected["source_id"].eq(HDIS_SOURCE).any()
    assert selected.loc[selected["variable_id"].eq("existing_other_variable")].iloc[0].to_dict() == other
    assert selected.loc[selected["source_id"].eq(LAHSA_SOURCE), "value"].item() == 44


def test_pit_duplicate_revision_fails_instead_of_arbitrary_selection():
    with pytest.raises(ValueError, match="duplicate observation/revision"):
        _select_homelessness_sources(pd.DataFrame([_row(value=1), _row(value=2)]))


def test_homelessness_qa_checks_native_keys_nulls_and_no_broadcast(tmp_path):
    fact, native = _fixture_files(tmp_path)
    config = _config(tmp_path)
    assert homelessness_supplement_failures(config, fact).empty
    duplicate = pd.concat([native, native.iloc[[0]]], ignore_index=True)
    duplicate.to_parquet(tmp_path / "data/interim/ca_hdis_system_performance_native.parquet", index=False)
    failures = homelessness_supplement_failures(config, fact)
    assert "hdis_native_duplicate_or_empty_keys" in set(failures["failure_reason"])
    native.to_parquet(tmp_path / "data/interim/ca_hdis_system_performance_native.parquet", index=False)
    path = tmp_path / f"data/clean/{HDIS_SOURCE}.parquet"
    clean = pd.read_parquet(path)
    clean.loc[0, "geo_id"] = "COUNTY_06037"
    clean.loc[0, "county_fips"] = "06037"
    clean.loc[1, "variable_id"] = "invented_homelessness_variable"
    clean.to_parquet(path, index=False)
    failures = homelessness_supplement_failures(config, fact)
    assert {"homelessness_frequency_or_geography_mismatch", "homelessness_unapproved_variable_ids"}.issubset(set(failures["failure_reason"]))


def test_homelessness_qa_rejects_canonical_null_backfill_and_hdis_promotion(tmp_path):
    fact, _ = _fixture_files(tmp_path)
    config = _config(tmp_path)
    fact.loc[0, "value"] = 10
    failures = homelessness_supplement_failures(config, fact)
    assert "homelessness_canonical_selection_changed" in set(failures["failure_reason"])
    fact = pd.concat([fact, pd.DataFrame([_row(HDIS_SOURCE, geo_id="COC_CA-500", value=5)])], ignore_index=True)
    failures = homelessness_supplement_failures(config, fact)
    assert "hdis_reporting_year_promoted_to_canonical_pit" in set(failures["failure_reason"])


def test_homelessness_qa_accepts_fact_reported_text_but_rejects_invalid_counts(tmp_path):
    fact, _ = _fixture_files(tmp_path)
    fact["reported_value"] = fact["reported_value"].astype("string")
    config = _config(tmp_path)
    assert homelessness_supplement_failures(config, fact).empty
    fact.loc[1, "reported_value"] = "invalid_count"
    failures = homelessness_supplement_failures(config, fact)
    assert "homelessness_canonical_selection_changed" in set(failures["failure_reason"])


def test_hdis_native_rolling_period_requires_paired_dictionary_and_valid_tokens(tmp_path):
    fact, native = _fixture_files(tmp_path, rolling=True)
    config = _config(tmp_path)
    assert homelessness_supplement_failures(config, fact).empty
    path = tmp_path / f"data/interim/{HDIS_SOURCE}_native.parquet"
    native.drop(columns=ROLLING_PERIOD).to_parquet(path, index=False)
    failures = homelessness_supplement_failures(config, fact)
    assert "hdis_dictionary_missing_or_duplicate_fields" in set(failures["failure_reason"])
    native.loc[0, ROLLING_PERIOD] = "unexpected"
    native.to_parquet(path, index=False)
    failures = homelessness_supplement_failures(config, fact)
    assert "hdis_native_invalid_fields" in set(failures["failure_reason"])


@pytest.mark.parametrize("rolling", [False, True])
def test_hdis_native_tables_survive_database_schema_recreation(tmp_path, rolling):
    _, native = _fixture_files(tmp_path, rolling=rolling)
    config = _config(tmp_path)
    datasets = _load_export_config(ROOT / "config/static_browser.yaml")["datasets"]
    entry = next(item for item in datasets if item["id"] == "hdis-native")
    with duckdb.connect() as connection:
        for _ in range(2):
            for schema in ("raw", "metadata"):
                connection.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
                connection.execute(f"CREATE SCHEMA {schema}")
            counts = _register_homelessness_supplement_tables(connection, config)
            assert counts["raw.ca_hdis_system_performance"] == len(native)
            assert counts["metadata.ca_hdis_system_performance_dictionary"] == (9 if rolling else 8)
            sql, parameters, _ = _selected_query(connection, entry)
            exported = connection.execute(sql, parameters).df()
            assert (ROLLING_PERIOD in exported) == rolling
            if rolling:
                assert exported.loc[exported["Metric"].eq("M6"), ROLLING_PERIOD].eq("").all()
            mappings = connection.execute("SELECT * FROM metadata.homelessness_source_metric_mapping").df()
            assert len(mappings) == 8
            assert set(mappings["existing_variable_id"].dropna()) == {TOTAL, UNSHELTERED}
            assert mappings["existing_variable_id"].isna().sum() == 6
            assert connection.execute('SELECT "Jan 2021 - Dec 2021" FROM raw.ca_hdis_system_performance WHERE "Metric" = \'PIT Count\'').fetchone()[0] == "N/A"


def test_hdis_registration_requires_paired_sidecars(tmp_path):
    interim = tmp_path / "data/interim"
    interim.mkdir(parents=True)
    pd.DataFrame({"Metric": ["M1b"]}).to_parquet(interim / "ca_hdis_system_performance_native.parquet", index=False)
    with duckdb.connect() as connection, pytest.raises(FileNotFoundError, match="sidecars are incomplete"):
        _register_homelessness_supplement_tables(connection, _config(tmp_path))
