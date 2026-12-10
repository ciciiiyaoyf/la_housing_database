"""Full-catalog static filtering uses native keys and scans one file at a time."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest


NODE = shutil.which("node")
MODULE = Path(__file__).resolve().parents[1] / "scripts/static_browser/app.js"
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is needed for static-viewer semantic tests")


def run_js(body, fixture):
    script = (
        f"import * as ui from {json.dumps(MODULE.as_uri())};\n"
        "import {readFileSync} from 'node:fs';\n"
        "const input=JSON.parse(readFileSync(0,'utf8'));\n"
        f"const result=await (async()=>{{{body}}})();\n"
        "process.stdout.write(JSON.stringify(result));"
    )
    result = subprocess.run([NODE, "--input-type=module", "--eval", script], input=json.dumps(fixture), text=True, encoding="utf-8", capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def long_data():
    return {
        "dataset": {
            "id": "synthetic-main", "kind": "observations", "date_column": "observation_date",
            "geo_id_column": "geo_id", "geography_type": "mixed", "variable_id_column": "variable_id",
            "frequency_column": "final_frequency", "default_frequency": "mixed",
            "columns": ["observation_date", "geo_id", "variable_id", "value", "final_frequency", "source_id", "source_vintage"],
            "context_columns": ["observation_date", "geo_id", "variable_id", "final_frequency", "source_id", "source_vintage"],
            "variables": [{"variable_id": "fixture_a", "table_column": "value"}, {"variable_id": "fixture_b", "table_column": "value"}],
            "place_options": [{"value": "ZIP_00123", "geography": "postal_zip"}, {"value": "COUNTY_00037", "geography": "county"}],
            "parts": [],
        },
        "rows": [
            ["2026-01-31", "ZIP_00123", "fixture_a", None, "monthly", "source_a", "old"],
            ["2026-02-28", "ZIP_00123", "fixture_a", 0, "monthly", "source_a", "new"],
            ["2026-02-28", "ZIP_00123", "fixture_b", 42, "monthly", "source_b", "new"],
            ["2026-02-28", "COUNTY_00037", "fixture_a", 17, "monthly", "source_a", "new"],
        ],
    }


def test_long_variables_filter_rows_not_shared_value_column(long_data):
    result = run_js("return ui.selectData(input.dataset,input.rows,{variableIds:['fixture_a'],geography:'postal_zip'});", long_data)
    assert [row[3] for row in result["rows"]] == [None, 0]
    assert result["columns"] == long_data["dataset"]["columns"]
    assert all(row[2] == "fixture_a" and row[1] == "ZIP_00123" for row in result["rows"])


def test_long_source_vintage_and_inclusive_date_filters(long_data):
    result = run_js("return ui.selectData(input.dataset,input.rows,{variableIds:['fixture_a'],place:'ZIP_00123',start:'2026-02-28',end:'2026-02-28',selectors:{source_id:'source_a',source_vintage:'new'}}).rows;", long_data)
    assert result == [long_data["rows"][1]]


def test_scenario_row_key_groups_intersect_without_dropping_missing_values():
    data = {
        "dataset": {
            "id": "homebuying-scenarios", "kind": "table", "date_column": "date", "geo_id_column": "geo_id", "geography_type": "county",
            "columns": ["date", "geo_id", "down_payment_variable_id", "closing_cost_variable_id", "down_payment_amount", "closing_cost_amount"],
            "context_columns": ["date", "geo_id", "down_payment_variable_id", "closing_cost_variable_id"],
            "variables": [
                {"variable_id": "down10", "table_column": "down_payment_amount", "row_identifier_column": "down_payment_variable_id", "row_identifier_value": "down10"},
                {"variable_id": "down20", "table_column": "down_payment_amount", "row_identifier_column": "down_payment_variable_id", "row_identifier_value": "down20"},
                {"variable_id": "close3", "table_column": "closing_cost_amount", "row_identifier_column": "closing_cost_variable_id", "row_identifier_value": "close3"},
                {"variable_id": "close5", "table_column": "closing_cost_amount", "row_identifier_column": "closing_cost_variable_id", "row_identifier_value": "close5"},
            ],
        },
        "rows": [["2026-01-31", "COUNTY_00037", "down10", "close3", None, 3], ["2026-01-31", "COUNTY_00037", "down20", "close3", 20, 3], ["2026-01-31", "COUNTY_00037", "down10", "close5", 10, 5]],
    }
    result = run_js("return {one:ui.selectData(input.dataset,input.rows,{variableIds:['down10','close3']}).rows, alternatives:ui.selectData(input.dataset,input.rows,{variableIds:['down10','down20','close3']}).rows};", data)
    assert result["one"] == [data["rows"][0]]
    assert result["alternatives"] == data["rows"][:2]


def test_record_fields_keep_native_period_text_and_zero_without_variable_ids():
    data = {
        "dataset": {"id": "synthetic-evidence", "kind": "records", "date_column": "", "geo_id_column": "geography_label", "geography_type": "provider_label", "columns": ["report_id", "geography_label", "period_label", "value", "reported_value"], "context_columns": ["report_id", "geography_label"], "fields": [{"name": name} for name in ["report_id", "geography_label", "period_label", "value", "reported_value"]], "variables": []},
        "rows": [["fixture-report", "SPA Unknown", "FY2025 cumulative", None, "suppressed"], ["fixture-report", "SPA Unknown", "Quarter label unresolved", 0, "0"]],
    }
    result = run_js("return ui.selectData(input.dataset,input.rows,{fieldNames:['period_label','value'],place:'SPA Unknown'});", data)
    assert result["columns"] == ["report_id", "geography_label", "period_label", "value"]
    assert result["rows"] == data["rows"]
    assert result["variables"] == []


def test_part_indexes_skip_only_known_nonmatches(long_data):
    long_data["dataset"]["parts"] = [
        {"path": "match", "variable_ids": ["fixture_a"], "geo_ids": ["ZIP_00123"], "min_date": "2026-01-31", "max_date": "2026-02-28", "selector_values": {"source_vintage": ["new"]}},
        {"path": "wrong-variable", "variable_ids": ["fixture_b"]},
        {"path": "wrong-place", "geo_ids": ["COUNTY_00037"]},
        {"path": "wrong-period", "max_date": "2025-12-31"},
        {"path": "wrong-vintage", "selector_values": {"source_vintage": ["old"]}},
        {"path": "unknown-indexes"},
    ]
    result = run_js("return ui.matchingParts(input.dataset,{variableIds:['fixture_a'],place:'ZIP_00123',start:'2026-01-01',selectors:{source_vintage:'new'}}).map(part=>part.path);", long_data)
    assert result == ["match", "unknown-indexes"]


def test_scanner_is_lazy_and_fetches_no_unrequested_second_part(long_data):
    long_data["dataset"]["parts"] = [{"path": "first"}, {"path": "second"}]
    result = run_js("""
      const requested=[];
      for await (const batch of ui.scanSelection(input.dataset,{variableIds:['fixture_a']},async part=>{requested.push(part.path);return {rows:input.rows};})) {
        if (batch.rows.length) break;
      }
      return requested;
    """, long_data)
    assert result == ["first"]


def test_native_series_frequency_and_vintage_duplicates_are_not_combined(long_data):
    long_data["rows"] = [["2025-12-31", "ZIP_00123", "fixture_a", 1, "annual", "source_a", "old"], ["2026-12-31", "ZIP_00123", "fixture_a", 2, "annual", "source_a", "new"]]
    result = run_js("""
      const points=ui.seriesPoints(input.dataset,input.rows,{place:'ZIP_00123',variable:input.dataset.variables[0]});
      return {frequency:points[0].frequency,gap:ui.hasPeriodGap(points[0],points[1]),weeklyGap:ui.hasPeriodGap({date:'2026-01-03',frequency:'weekly'},{date:'2026-01-10',frequency:'weekly'}),unknownGap:ui.hasPeriodGap({date:'2025-12-31',frequency:'native'},{date:'2026-12-31',frequency:'native'})};
    """, long_data)
    assert result == {"frequency": "annual", "gap": False, "weeklyGap": False, "unknownGap": True}


def test_mixed_geography_measure_columns_follow_actual_metadata():
    data = {"dataset": {"id": "synthetic-mixed", "columns": ["date", "geo_id", "metro_value", "division_value"], "context_columns": ["date", "geo_id"], "geo_id_column": "geo_id", "date_column": "date", "geography_type": "mixed", "place_options": [{"value": "METRO_001", "geography": "metro"}], "variables": [{"variable_id": "metro_value", "table_column": "metro_value", "geographies": ["metro"]}, {"variable_id": "division_value", "table_column": "division_value", "geographies": ["metro_division"]}]}, "rows": [["2026-03-31", "METRO_001", 1, 2]]}
    result = run_js("return ui.selectData(input.dataset,input.rows,{geography:'metro'}).columns;", data)
    assert result == ["date", "geo_id", "metro_value"]
