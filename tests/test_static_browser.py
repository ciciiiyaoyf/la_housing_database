"""Static publication preserves data and refuses scope drift before publishing."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path

import duckdb
import pandas as pd
import pytest
import yaml

from src.common.config import load_config
from src.reporting import static_browser


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    config = load_config()
    monkeypatch.setattr(static_browser, "load_config", lambda root: config)
    (tmp_path / "scripts/static_browser").mkdir(parents=True)
    for name in ("index.html", "app.js", "style.css"):
        (tmp_path / "scripts/static_browser" / name).write_text("fixture asset", encoding="utf-8")
    (tmp_path / "config").mkdir()
    settings = {"schema_version": 1, "datasets": [{
        "id": "county-monthly", "geography_type": "county",
        "variable_ids": ["zhvi", "zori_smoothed_sa"],
        "provenance_source_ids": ["zillow_county_zhvi", "zillow_county_zori_smoothed_sa"],
    }]}
    path = tmp_path / "config/static_browser.yaml"
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    database = tmp_path / "fixture.duckdb"
    with duckdb.connect(str(database)) as con:
        con.execute("CREATE SCHEMA metadata")
        con.execute("CREATE SCHEMA analytics")
        definitions = pd.DataFrame(config.variables)
        con.register("definitions", definitions)
        con.execute("CREATE TABLE metadata.variable_dictionary AS SELECT * FROM definitions")
        con.execute("CREATE TABLE analytics.county_monthly_panel (date DATE, county_fips VARCHAR, zhvi DOUBLE, zori DOUBLE, latest_source_vintage VARCHAR)")
        con.executemany("INSERT INTO analytics.county_monthly_panel VALUES (?, ?, ?, ?, ?)", [
            [datetime(2026, 1, 31), "00037", 0.0, None, "2026-02"],
            [datetime(2026, 2, 28), "00037", 123.45678901234567, 2100.5, "2026-03"],
        ])
        con.execute("CREATE TABLE analytics.fact_housing_observation (source_id VARCHAR, source_vintage VARCHAR, retrieved_at VARCHAR, source_filename VARCHAR, checksum_sha256 VARCHAR, geo_id VARCHAR, provider VARCHAR)")
        con.executemany("INSERT INTO analytics.fact_housing_observation VALUES (?, ?, ?, ?, ?, ?, ?)", [
            [source, "2026-03", "2026-03-01T00:00:00Z", filename, checksum, "COUNTY_00037", "Zillow Research"]
            for source, filename, checksum in [("zillow_county_zhvi", "county_zhvi.csv", "a" * 64), ("zillow_county_zori_smoothed_sa", "county_zori.csv", "b" * 64)]
        ])
    return tmp_path, database, path, settings


def test_export_preserves_values_nulls_identifiers_and_provenance(workspace):
    root, database, _, _ = workspace
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    site = static_browser.build_static_browser(root=root, database=database, max_part_bytes=1024)
    manifest = json.loads((site / "manifest.json").read_text(encoding="utf-8"))
    dataset = manifest["datasets"][0]
    assert dataset["row_count"] == 2
    assert dataset["min_date"] == "2026-01-31"
    assert dataset["max_date"] == "2026-02-28"
    rows = []
    for part in dataset["parts"]:
        compressed = (site / part["path"]).read_bytes()
        assert hashlib.sha256(compressed).hexdigest() == part["sha256"]
        payload = gzip.decompress(compressed)
        assert len(payload) <= 1024
        data = json.loads(payload)
        assert len(data["rows"]) == part["row_count"]
        rows.extend(dict(zip(data["columns"], row)) for row in data["rows"])
    assert rows[0]["county_fips"] == "00037"
    assert rows[0]["zhvi"] == 0.0
    assert rows[0]["zori"] is None
    assert rows[1]["zhvi"] == 123.45678901234567
    with (site / dataset["provenance_path"]).open(encoding="utf-8", newline="") as handle:
        provenance = list(csv.DictReader(handle))
    assert {row["geo_id"] for row in provenance} == {"COUNTY_00037"}
    assert {row["checksum_sha256"] for row in provenance} == {"a" * 64, "b" * 64}
    with (site / dataset["definitions_path"]).open(encoding="utf-8", newline="") as handle:
        definitions = list(csv.DictReader(handle))
    assert {row["delivery_transformation_id"] for row in definitions} == {static_browser.TRANSFORMATION_ID}
    assert "unit" in definitions[0] and "definition" in definitions[0]
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    for entry in manifest["files"]:
        assert hashlib.sha256((site / entry["path"]).read_bytes()).hexdigest() == entry["sha256"]
    assert not list(site.rglob("*.duckdb"))


@pytest.mark.parametrize("mutation", ["dataset", "variable", "source"])
def test_publication_rejects_unapproved_or_restricted_scope(workspace, mutation):
    root, database, config_path, settings = workspace
    if mutation == "dataset":
        settings["datasets"][0]["id"] = "unreviewed-dataset"
    elif mutation == "variable":
        settings["datasets"][0]["variable_ids"].append("us_baa_10y_spread_daily")
    else:
        settings["datasets"][0]["provenance_source_ids"].append("hud_usps_ncwm_quarterly")
    config_path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    with pytest.raises(ValueError, match="[Uu]napproved|restricted"):
        static_browser.build_static_browser(root=root, database=database)
    assert not (root / "output").exists()


def test_new_variable_requires_explicit_review(workspace):
    root, database, _, _ = workspace
    with duckdb.connect(str(database)) as con:
        con.execute("ALTER TABLE analytics.county_monthly_panel ADD COLUMN permits_total DOUBLE")
    with pytest.raises(ValueError, match="variable allowlist changed"):
        static_browser.build_static_browser(root=root, database=database)
    assert not list((root / "output").rglob("manifest.json"))


def test_output_is_contained_and_cannot_replace_existing_build(workspace):
    root, database, _, _ = workspace
    with pytest.raises(ValueError, match="new child"):
        static_browser.build_static_browser(root=root, database=database, output=root / "data/raw")
    output = root / "output/public_browser/fixed"
    static_browser.build_static_browser(root=root, database=database, output=output)
    marker = output / "site/manifest.json"
    original = marker.read_bytes()
    with pytest.raises(FileExistsError):
        static_browser.build_static_browser(root=root, database=database, output=output)
    assert marker.read_bytes() == original


def test_chunks_split_by_bytes_and_fail_for_nonfinite_values(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    with duckdb.connect() as con:
        cursor = con.execute("SELECT range AS n, repeat('é', 80) AS label FROM range(20)")
        parts, count, _, _ = static_browser._write_parts(cursor, site, "test", ["n", "label"], 1024)
        assert len(parts) > 1 and count == 20
        assert all(part["uncompressed_bytes"] <= 1024 for part in parts)
        cursor = con.execute("SELECT 'NaN'::DOUBLE AS bad")
        with pytest.raises(ValueError, match="Non-finite"):
            static_browser._write_parts(cursor, site, "bad", ["bad"], 1024)


def test_public_long_rows_are_partitioned_and_restricted_rows_are_excluded(workspace):
    root, database, path, settings = workspace
    with duckdb.connect(str(database)) as con:
        for definition in ("observation_date DATE", "variable_id VARCHAR", "value DOUBLE"):
            con.execute(f"ALTER TABLE analytics.fact_housing_observation ADD COLUMN {definition}")
        con.execute("UPDATE analytics.fact_housing_observation SET observation_date = DATE '2026-01-31', variable_id = CASE WHEN source_id = 'zillow_county_zhvi' THEN 'zhvi' ELSE 'zori_smoothed_sa' END, value = CASE WHEN source_id = 'zillow_county_zhvi' THEN 0 ELSE NULL END")
        con.execute("INSERT INTO analytics.fact_housing_observation (observation_date, variable_id, value, source_id, geo_id) VALUES (DATE '2026-01-31', 'usps_active_residential_addresses', 999, 'hud_usps_ncwm_quarterly', 'COUNTY_00037')")
        con.execute("ALTER TABLE analytics.fact_housing_observation ALTER retrieved_at TYPE TIMESTAMPTZ USING retrieved_at::TIMESTAMPTZ")
        con.execute("UPDATE analytics.fact_housing_observation SET retrieved_at = TIMESTAMPTZ '2026-03-01 00:00:00+05:30' WHERE source_id = 'zillow_county_zhvi'")
    settings["schema_version"] = 2
    settings["datasets"][0].update({"id": "main", "kind": "observations", "excluded_variable_ids": ["usps_active_residential_addresses"]})
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    site = static_browser.build_static_browser(root=root, database=database)
    manifest = json.loads((site / "manifest.json").read_text(encoding="utf-8"))
    dataset = manifest["datasets"][0]
    assert manifest["schema_version"] == 2
    assert dataset["date_column"] == "observation_date"
    assert dataset["variable_id_column"] == "variable_id"
    assert dataset["row_count"] == 2
    assert len(dataset["parts"]) == 2
    assert {tuple(part["variable_ids"]) for part in dataset["parts"]} == {("zhvi",), ("zori_smoothed_sa",)}
    assert dataset["place_options"] == [{"value": "COUNTY_00037", "label": "COUNTY_00037", "geography": "county"}]
    data = json.loads(gzip.decompress((site / dataset["parts"][0]["path"]).read_bytes()))
    row = dict(zip(data["columns"], data["rows"][0]))
    assert row["retrieved_at"] == "2026-02-28 18:30:00+00"
    assert row["value"] == 0.0
    assert all(not static_browser._blocked(variable["variable_id"]) for variable in dataset["variables"])
    assert "source_vintage" in {selector["column"] for selector in dataset["selectors"]}
    assert static_browser._json_value(datetime(2026, 3, 1, tzinfo=timezone.utc)) == "2026-03-01T00:00:00+00:00"


def test_native_records_keep_field_dictionary_without_invented_dates_or_ids(workspace):
    root, database, path, settings = workspace
    with duckdb.connect(str(database)) as con:
        con.execute("CREATE SCHEMA raw")
        con.execute("CREATE TABLE raw.hsh_quarterly_reports AS SELECT 'hsh_county_quarterly_reports' source_id, 'report-A' report_id, '2026' source_vintage, '2026-03-01T00:00:00Z' retrieved_at, 'report.pdf' source_filename, repeat('c',64) checksum_sha256, 'https://homeless.lacounty.gov/quarterly-reports/' source_report_page_url, 0 selected_flow_count")
        con.execute("CREATE TABLE metadata.hsh_quarterly_report_dictionary AS SELECT 'raw.hsh_quarterly_reports' table_name, 'report_id' field_name, 'VARCHAR' data_type, 'Existing source association identifier.' description, NULL::INTEGER reporting_year")
        columns = [row[0] for row in con.execute("DESCRIBE raw.hsh_quarterly_reports").fetchall()]
    settings["datasets"] = [{"id": "hsh-report-index", "kind": "records", "geography_type": "", "variable_ids": [], "columns": columns, "excluded_columns": [], "provenance_source_ids": ["hsh_county_quarterly_reports"]}]
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    site = static_browser.build_static_browser(root=root, database=database)
    dataset = json.loads((site / "manifest.json").read_text(encoding="utf-8"))["datasets"][0]
    assert dataset["kind"] == "records"
    assert dataset["variables"] == []
    assert dataset["date_column"] == dataset["geo_id_column"] == ""
    assert dataset["geography_options"] == []
    assert dataset["min_date"] is None
    assert {field["name"] for field in dataset["fields"]} == set(columns)
    with (site / dataset["definitions_path"]).open(encoding="utf-8", newline="") as handle:
        definitions = list(csv.DictReader(handle))
    assert definitions[0]["description"] == "Existing source association identifier."
    assert definitions[0]["reporting_year"] == ""
    with duckdb.connect(str(database)) as con:
        con.execute("ALTER TABLE raw.hsh_quarterly_reports ADD COLUMN unexpected_field VARCHAR")
    with pytest.raises(ValueError, match="field allowlist changed"):
        static_browser.build_static_browser(root=root, database=database)


@pytest.fixture
def chart_coverage_fixture():
    """Synthetic chart keys and values, never publication observations."""
    columns = ["date", "geo_id", "geography_type", "row_type", "applicable_variable_ids",
               "unemployment", "momentum", "share", "transition", "regime_id", "from_regime_id", "to_regime_id"]
    dataset = {
        "id": "nine-constructions", "columns": columns, "geo_id_column": "geo_id",
        "date_column": "date", "geography_column": "geography_type", "geography_type": "mixed",
        "variables": [{"variable_id": f"fixture_{name}", "table_column": name}
                      for name in ("unemployment", "momentum", "share", "transition")],
    }

    def row(**values):
        return [values.get(column) for column in columns]

    return dataset, row


def test_chart_availability_uses_actual_applicability_places_and_numeric_values(chart_coverage_fixture):
    dataset, row = chart_coverage_fixture
    county = {"geo_id": "COUNTY_00037", "geography_type": "county", "row_type": "county_monthly",
              "applicable_variable_ids": "fixture_unemployment"}
    rows = [row(**county, date=f"2026-{month:02d}-01", unemployment=value)
            for month, value in enumerate((0, None, False, "3.500000000000000001", 2.5), start=1)]
    rows.append(row(**{**county, "geo_id": "COUNTY_00001"}, date="2026-01-01", unemployment=None))
    for row_type in ("zip_monthly", "zip_regime_quarterly"):
        rows.append(row(geo_id="ZIP_00123", geography_type="postal_zip", row_type=row_type,
                        applicable_variable_ids="fixture_momentum", date="2026-03-31",
                        momentum=1, unemployment=999))
    before = json.dumps(rows)
    result = static_browser.build_chart_series(dataset, (rows[:3], rows[3:]))
    assert json.dumps(rows) == before
    assert result == static_browser.build_chart_series(dataset, (list(reversed(rows)),))
    unemployment = [item for item in result if item["variable_id"] == "fixture_unemployment"]
    assert {item["place"] for item in unemployment} == {"COUNTY_00001", "COUNTY_00037"}
    available = next(item for item in unemployment if item["place"] == "COUNTY_00037")
    assert available == {
        "variable_id": "fixture_unemployment", "place": "COUNTY_00037", "geography": "county",
        "row_type": "county_monthly", "selectors": {}, "row_count": 5, "numeric_count": 2,
        "min_date": "2026-01-01", "max_date": "2026-05-01",
    }
    missing = next(item for item in unemployment if item["place"] == "COUNTY_00001")
    assert (missing["row_count"], missing["numeric_count"], missing["min_date"], missing["max_date"]) == (1, 0, None, None)
    momentum = [item for item in result if item["variable_id"] == "fixture_momentum"]
    assert {item["row_type"] for item in momentum} == {"zip_monthly", "zip_regime_quarterly"}
    assert {item["place"] for item in momentum} == {"ZIP_00123"}
    assert all(item["numeric_count"] == 1 and item["selectors"] == {} for item in momentum)


def test_chart_availability_keeps_regime_and_transition_series_separate(chart_coverage_fixture):
    dataset, row = chart_coverage_fixture
    base = {"geo_id": "COUNTY_00037", "geography_type": "county", "date": "2026-03-31"}
    rows = [row(**base, row_type="zip_regime_summary_quarterly", applicable_variable_ids="fixture_share",
                share=value, regime_id=regime) for regime, value in ((0, 0), (1, 100))]
    rows.append(row(**{**base, "date": "2026-06-30"}, row_type="zip_regime_summary_quarterly",
                    applicable_variable_ids="fixture_share", regime_id=0, share=None))
    rows.extend(row(**base, row_type="zip_regime_transition_quarterly", applicable_variable_ids="fixture_transition",
                    transition=value, from_regime_id=source, to_regime_id=target)
                for source, target, value in ((0, 1, 25), (1, 0, 75)))
    result = static_browser.build_chart_series(dataset, (rows,))
    assert len(result) == 4
    share = [item for item in result if item["variable_id"] == "fixture_share"]
    assert [item["selectors"] for item in share] == [{"regime_id": "0"}, {"regime_id": "1"}]
    assert share[0]["row_count"] == 2 and share[0]["numeric_count"] == 1
    assert share[0]["min_date"] == share[0]["max_date"] == "2026-03-31"
    transition = [item for item in result if item["variable_id"] == "fixture_transition"]
    assert [item["selectors"] for item in transition] == [
        {"from_regime_id": "0", "to_regime_id": "1"}, {"from_regime_id": "1", "to_regime_id": "0"}]
    assert all(item["geography"] == "county" for item in result)


def test_chart_availability_refuses_unapproved_contracts(workspace, chart_coverage_fixture):
    _, _, path, settings = workspace
    settings["datasets"][0]["include_chart_series"] = True
    settings["datasets"][0]["chart_series_dictionary_path"] = static_browser.CHART_SERIES_DICTIONARY_PATH
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    with pytest.raises(ValueError, match="only for nine-constructions"):
        static_browser._load_export_config(path)
    settings["datasets"][0]["id"] = "nine-constructions"
    settings["datasets"][0]["chart_series_dictionary_path"] = "../unreviewed.csv"
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    with pytest.raises(ValueError, match="approved field dictionary"):
        static_browser._load_export_config(path)
    dataset, row = chart_coverage_fixture
    with pytest.raises(ValueError, match="unapproved row type"):
        static_browser.build_chart_series(dataset, ([row(row_type="new_row_type")],))


def test_export_includes_opted_in_chart_catalog_dictionary_and_log(workspace, monkeypatch):
    root, database, path, settings = workspace
    settings["datasets"][0].update({
        "id": "nine-constructions", "include_chart_series": True,
        "chart_series_dictionary_path": static_browser.CHART_SERIES_DICTIONARY_PATH,
    })
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    dictionary = root / static_browser.CHART_SERIES_DICTIONARY_PATH
    dictionary.parent.mkdir()
    dictionary.write_text("field,definition\nnumeric_count,Finite native JSON numbers\n", encoding="utf-8")
    selected_query = static_browser._selected_query

    def synthetic_nine_query(connection, entry):
        sql, parameters, metadata = selected_query(connection, {**entry, "id": "county-monthly"})
        return (f"SELECT q.*, 'county_monthly' AS row_type, 'zhvi|zori_smoothed_sa' AS applicable_variable_ids FROM ({sql}) q",
                parameters, metadata)

    monkeypatch.setattr(static_browser, "_selected_query", synthetic_nine_query)
    site = static_browser.build_static_browser(root=root, database=database)
    dataset = json.loads((site / "manifest.json").read_text(encoding="utf-8"))["datasets"][0]
    assert {row["variable_id"]: row["numeric_count"] for row in dataset["chart_series"]} == {"zhvi": 2, "zori_smoothed_sa": 1}
    assert all(row["place"] == "00037" for row in dataset["chart_series"])
    assert (site / static_browser.CHART_SERIES_DICTIONARY_PATH).read_bytes() == dictionary.read_bytes()
    assert {"path": static_browser.CHART_SERIES_DICTIONARY_PATH, "label": "Chart availability definitions"} in dataset["metadata_paths"]
    with (site / "transformation_log.csv").open(encoding="utf-8", newline="") as handle:
        log = next(csv.DictReader(handle))
    assert "Chart availability groups applicable unchanged rows" in log["description"]
