"""Authorized macro estimates remain isolated, provenance-bound and date-gated."""
from pathlib import Path
import json

import duckdb
import numpy as np
import pandas as pd
import pytest

from src.forecasting.interpolation import (
    COUNTIES, PAIRS, prepare_layer, load_layer, overlay_panel, read_config,
    validate_existing_layer,
)


@pytest.fixture
def source_database(tmp_path):
    """Synthetic source fixture only; never changes the working project DB."""
    database = tmp_path / "fixture.duckdb"
    rows, manifests = [], []
    for idx, (geography, variable) in enumerate(PAIRS):
        source = "fixture_" + geography
        provenance = dict(source_id=source, source_vintage="fixture_v1", retrieved_at="2026-12-10T00:00:00Z",
                          source_filename=source + ".csv", checksum_sha256=(str(idx)*64))
        manifests.append({**provenance, "data_vintage": provenance["source_vintage"], "relative_path": "raw/" + source + ".csv"})
        left, right = (345.865, 345.65) if variable.startswith("cpi") else (5.9, 5.5)
        for date, value in [("2025-09-30", left), ("2025-10-31", np.nan), ("2025-11-30", right)]:
            rows.append(dict(geo_id=geography, variable_id=variable, observation_date=pd.Timestamp(date), value=value,
                             is_imputed=False, is_interpolated=False, **provenance))
    observed = pd.DataFrame(rows)
    manifest = pd.DataFrame(manifests).drop(columns="source_vintage")
    geography = pd.DataFrame([{"county_fips": "06037", "postal_zip": "00123"}, {"county_fips": "06037", "postal_zip": "90001"}])
    with duckdb.connect(str(database)) as c:
        for name in ["analytics", "raw", "metadata"]:
            c.execute("CREATE SCHEMA " + name)
        c.register("observed_fixture", observed)
        c.execute("CREATE TABLE analytics.fact_housing_observation AS SELECT * FROM observed_fixture")
        c.register("manifest_fixture", manifest)
        c.execute("CREATE TABLE raw.file_manifest AS SELECT * FROM manifest_fixture")
        c.register("geography_fixture", geography)
        c.execute("CREATE TABLE metadata.geography AS SELECT * FROM geography_fixture")
    return database


def panel():
    return pd.DataFrame({"p": [100., np.nan, 102.], "u": [5.9, np.nan, 5.5], "cu": [5.9, np.nan, 5.5],
                         "c": [345.865, np.nan, 345.65]}, index=pd.period_range("2025-09", "2025-11", freq="M"))


def identity(database):
    with duckdb.connect(str(database), read_only=True) as c:
        return c.execute("SELECT count(*), bit_xor(hash(f)) FROM analytics.fact_housing_observation f").fetchone()


def test_persisted_layer_preserves_originals_and_every_anchor_lineage(source_database, tmp_path):
    before = identity(source_database)
    layer = prepare_layer(source_database, tmp_path / "audit", project_root=tmp_path)
    assert identity(source_database) == before
    assert len(layer) == 9 and layer.original_value.isna().all()
    assert layer.is_imputed.all() and layer.is_interpolated.all()
    assert layer.loc[layer.variable_id.eq("unemployment_rate"), "imputed_value"].eq(5.7).all()
    assert layer.loc[layer.variable_id.eq("cpi_u_all_items_la_nsa"), "imputed_value"].iloc[0] == pytest.approx(345.7575)
    for label in ["original", "left", "right"]:
        assert layer[f"{label}_checksum_sha256"].str.len().eq(64).all()
        assert layer[f"{label}_archive_path"].notna().all()
    manifest = json.loads((tmp_path / "audit/interpolation_layer_manifest.json").read_text())
    assert manifest["configuration"]["output_directory"] == "audit"
    assert manifest["canonical_facts_unchanged"]
    assert manifest["canonical_fact_hash_before"] == manifest["canonical_fact_hash_after"]
    assert (tmp_path / "audit/interpolation_variable_dictionary.csv").exists()
    assert (tmp_path / "audit/interpolation_transformation_log.csv").exists()
    loaded = load_layer(source_database)
    assert loaded.layer_fingerprint.tolist() == layer.sort_values(["geo_id", "variable_id"]).layer_fingerprint.tolist()
    assert loaded.attrs["validated_against_live_duckdb"]


def test_source_revision_invalidates_existing_layer(source_database, tmp_path):
    prepare_layer(source_database, tmp_path / "audit")
    with duckdb.connect(str(source_database)) as c:
        c.execute("UPDATE analytics.fact_housing_observation SET value=6.1 WHERE geo_id='COUNTY_06037' AND observation_date=DATE '2025-09-30'")
    with pytest.raises(ValueError, match="stale"):
        load_layer(source_database)


def test_provenance_revision_alone_invalidates_layer(source_database, tmp_path):
    prepare_layer(source_database, tmp_path / "audit")
    with duckdb.connect(str(source_database)) as c:
        c.execute("UPDATE analytics.fact_housing_observation SET source_vintage='fixture_v2' WHERE geo_id='COUNTY_06037'")
        c.execute("UPDATE raw.file_manifest SET data_vintage='fixture_v2' WHERE source_id='fixture_COUNTY_06037'")
    with pytest.raises(ValueError, match="stale"):
        load_layer(source_database)


def test_official_target_is_never_overwritten_and_failed_rebuild_is_atomic(source_database, tmp_path):
    initial = prepare_layer(source_database, tmp_path / "audit")
    with duckdb.connect(str(source_database)) as c:
        c.execute("UPDATE analytics.fact_housing_observation SET value=5.8 WHERE geo_id='COUNTY_06037' AND observation_date=DATE '2025-10-31'")
    with pytest.raises(ValueError, match="Official target now nonmissing"):
        prepare_layer(source_database, tmp_path / "retry")
    with duckdb.connect(str(source_database), read_only=True) as c:
        assert c.execute("SELECT value FROM analytics.fact_housing_observation WHERE geo_id='COUNTY_06037' AND observation_date=DATE '2025-10-31'").fetchone()[0] == 5.8
        stored = c.execute("SELECT DISTINCT layer_fingerprint FROM analytics.forecast_input_imputations").fetchone()[0]
    assert stored == initial.layer_fingerprint.iloc[0]


@pytest.mark.parametrize("sql,reason", [
    ("UPDATE analytics.fact_housing_observation SET value=NULL WHERE geo_id='COUNTY_06037' AND observation_date=DATE '2025-09-30'", "anchor"),
    ("UPDATE analytics.fact_housing_observation SET value=101 WHERE geo_id='COUNTY_06037' AND observation_date=DATE '2025-09-30'", "0-100"),
    ("UPDATE analytics.fact_housing_observation SET value=0 WHERE geo_id='METRO_31080' AND observation_date=DATE '2025-09-30'", "Nonpositive CPI"),
    ("INSERT INTO analytics.fact_housing_observation SELECT * FROM analytics.fact_housing_observation WHERE geo_id='COUNTY_06037' AND observation_date=DATE '2025-09-30'", "Duplicate"),
    ("UPDATE analytics.fact_housing_observation SET is_imputed=TRUE WHERE geo_id='COUNTY_06037' AND observation_date=DATE '2025-09-30'", "prefilled"),
    ("DELETE FROM raw.file_manifest WHERE source_id='fixture_COUNTY_06037'", "provenance"),
])
def test_invalid_sources_stop_layer_preparation(source_database, tmp_path, sql, reason):
    with duckdb.connect(str(source_database)) as c:
        c.execute(sql)
    with pytest.raises(ValueError, match=reason):
        prepare_layer(source_database, tmp_path / "audit")
    with duckdb.connect(str(source_database), read_only=True) as c:
        assert c.execute("SELECT count(*) FROM information_schema.tables WHERE table_name='forecast_input_imputations'").fetchone()[0] == 0


def test_overlay_is_copied_narrow_and_never_looks_ahead(source_database, tmp_path):
    layer = prepare_layer(source_database, tmp_path / "audit")
    original = panel()
    for origin in ["2025-09", "2025-10"]:
        filled, audit = overlay_panel(original, "COUNTY_06037", {"u": "unemployment_rate", "c": "cpi_u_all_items_la_nsa"}, origin, layer)
        pd.testing.assert_frame_equal(filled, original)
        assert audit.empty
    filled, audit = overlay_panel(original, "COUNTY_06037", {"u": "unemployment_rate", "c": "cpi_u_all_items_la_nsa", "p": "zhvi"}, "2025-11", layer)
    assert len(audit) == 2 and audit.scenario.eq("linear").all()
    assert filled.loc["2025-10", "u"] == pytest.approx(5.7)
    assert pd.isna(filled.loc["2025-10", "p"])
    assert pd.isna(original.loc["2025-10", "u"])
    assert audit.source_geo_id.tolist() == ["COUNTY_06037", "METRO_31080"]


def test_zip_shared_geography_is_explicit_and_other_county_cpi_is_not_filled(source_database, tmp_path):
    layer = prepare_layer(source_database, tmp_path / "audit")
    filled, audit = overlay_panel(panel(), "ZIP_00123", {"cu": "unemployment_rate", "c": "cpi_u_all_items_la_nsa"}, "2026-10", layer)
    assert audit.model_geo_id.eq("ZIP_00123").all()
    assert set(audit.source_geo_id) == {"COUNTY_06037", "METRO_31080"}
    assert filled.loc["2025-10", "cu"] == pytest.approx(5.7)
    with pytest.raises(ValueError, match="Unapproved ZIP"):
        overlay_panel(panel(), "ZIP_99999", {"cu": "unemployment_rate"}, "2026-10", layer)
    filled, audit = overlay_panel(panel(), "COUNTY_06001", {"u": "unemployment_rate", "c": "cpi_u_all_items_la_nsa"}, "2026-10", layer)
    assert len(audit) == 1 and pd.isna(filled.loc["2025-10", "c"])


def test_no_nonmissing_overwrite_no_changed_anchor_and_no_forged_layer(source_database, tmp_path):
    layer = prepare_layer(source_database, tmp_path / "audit")
    changed = panel()
    changed.loc["2025-10", "u"] = 5.8
    with pytest.raises(ValueError, match="overwrite"):
        overlay_panel(changed, "COUNTY_06037", {"u": "unemployment_rate"}, "2026-10", layer)
    changed = panel()
    changed.loc["2025-09", "u"] = 6.0
    with pytest.raises(ValueError, match="anchor disagrees"):
        overlay_panel(changed, "COUNTY_06037", {"u": "unemployment_rate"}, "2026-10", layer)
    forged = layer.copy()
    forged.loc[0, "imputed_value"] += .1
    with pytest.raises(ValueError, match="midpoint"):
        overlay_panel(panel(), "COUNTY_06037", {"u": "unemployment_rate"}, "2026-10", forged)


def test_sensitivity_values_are_labeled_and_never_mutate_persisted_midpoint(source_database, tmp_path):
    layer = prepare_layer(source_database, tmp_path / "audit")
    for scenario, expected in [("left_anchor", 5.9), ("right_anchor", 5.5)]:
        filled, audit = overlay_panel(panel(), "COUNTY_06037", {"u": "unemployment_rate"}, "2026-10", layer, scenario=scenario)
        assert filled.loc["2025-10", "u"] == expected
        assert audit.sensitivity_only.all() and audit.scenario.eq(scenario).all()
    assert load_layer(source_database).query("variable_id == 'unemployment_rate'").imputed_value.eq(5.7).all()


def test_optional_qa_detects_absence_then_stale_layer(source_database, tmp_path):
    assert validate_existing_layer(source_database) == {"present": False, "status": "not_prepared", "cells": 0}
    prepare_layer(source_database, tmp_path / "audit")
    assert validate_existing_layer(source_database)["cells"] == 9
    with duckdb.connect(str(source_database)) as c:
        c.execute("UPDATE analytics.forecast_input_imputations SET left_source_filename='tampered.csv' WHERE geo_id='COUNTY_06037'")
    with pytest.raises(ValueError, match="fingerprint"):
        validate_existing_layer(source_database)


def test_configuration_cannot_expand_to_housing_or_other_months():
    config = read_config()
    config["missing_month"] = "2026-01"
    with pytest.raises(ValueError, match="nine-cell scope"):
        read_config(config)


def test_configuration_cannot_claim_an_ignored_lag_change():
    config = read_config()
    config["lag"] = 6
    with pytest.raises(ValueError, match="authorized dated model"):
        read_config(config)
