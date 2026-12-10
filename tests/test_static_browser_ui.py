"""Test static-viewer data semantics with small, explicitly synthetic fixtures.

These are browser-side transformations exercised through the actual JS exports,
not fixture observations offered as project data or deployment verification.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
import shutil
import subprocess

import pytest


NODE = shutil.which("node")
MODULE = Path(__file__).resolve().parents[1] / "scripts/static_browser/app.js"
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is needed for static-viewer semantic tests")


def run_js(body: str, fixture: dict | None = None):
    """Call the real pure exports without creating a DOM or a web server."""
    script = (
        f"import * as ui from {json.dumps(MODULE.as_uri())};\n"
        "import {readFileSync} from 'node:fs';\n"
        "const input = JSON.parse(readFileSync(0, 'utf8'));\n"
        f"const result = (() => {{\n{body}\n}})();\n"
        "process.stdout.write(JSON.stringify(result));\n"
    )
    result = subprocess.run(
        [NODE, "--input-type=module", "--eval", script],
        input=json.dumps(fixture or {}), text=True, encoding="utf-8",
        capture_output=True, timeout=20, check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def postal_fixture():
    return {
        "dataset": {
            "id": "zip-monthly", "date_column": "date",
            "geo_id_column": "postal_zip", "geography_type": "postal_zip",
            "columns": ["date", "postal_zip", "home_value", "rent", "note"],
            "context_columns": ["date", "postal_zip", "note"],
            "variables": [
                {"variable_id": "test_home_value", "table_column": "home_value"},
                {"variable_id": "test_rent", "table_column": "rent"},
            ],
        },
        "rows": [
            ["2026-01-31", "00123", 100.25, None, "fixture"],
            ["2026-02-28", "00123", 0, 20.5, "fixture"],
            ["2026-03-31", "00123", 110, 21, "fixture"],
            ["2026-02-28", "123", 999, 999, "different identifier"],
            ["2026-02-28", "00999", 500, 50, "different place"],
        ],
    }


def test_place_filter_retains_leading_zero_identity(postal_fixture):
    result = run_js(
        "return ui.csvLines(ui.selectData(input.dataset, input.rows, {place: '00123'}));",
        postal_fixture,
    )
    records = list(csv.DictReader(io.StringIO("\n".join(result))))
    assert len(records) == 3
    assert {row["postal_zip"] for row in records} == {"00123"}
    assert {row["home_value"] for row in records} == {"100.25", "0", "110"}


def test_null_value_exports_blank_and_real_zero_is_preserved(postal_fixture):
    result = run_js(
        "return ui.csvLines(ui.selectData(input.dataset, input.rows, {place: '00123'}));",
        postal_fixture,
    )
    records = list(csv.DictReader(io.StringIO("\n".join(result))))
    assert records[0]["rent"] == ""
    assert records[1]["home_value"] == "0"
    assert records[1]["rent"] == "20.5"


def test_date_bounds_are_inclusive_and_reverse_range_is_rejected(postal_fixture):
    result = run_js(
        """
        const selected = ui.selectData(input.dataset, input.rows, {
          place: '00123', start: '2026-01-31', end: '2026-02-28'
        });
        let rejected = false;
        try { ui.selectData(input.dataset, input.rows, {start: '2026-03-31', end: '2026-01-31'}); }
        catch { rejected = true; }
        return {csv: ui.csvLines(selected), rejected};
        """,
        postal_fixture,
    )
    records = list(csv.DictReader(io.StringIO("\n".join(result["csv"]))))
    assert [row["date"] for row in records] == ["2026-01-31", "2026-02-28"]
    assert result["rejected"] is True


def test_variable_projection_keeps_requested_measures_and_context(postal_fixture):
    result = run_js(
        """
        return {
          single: ui.csvLines(ui.selectData(input.dataset, input.rows, {variableIds: ['test_rent']})),
          multiple: ui.csvLines(ui.selectData(input.dataset, input.rows, {variableIds: ['test_rent', 'test_home_value']}))
        };
        """,
        postal_fixture,
    )
    single = list(csv.reader(io.StringIO("\n".join(result["single"]))))
    multiple = list(csv.reader(io.StringIO("\n".join(result["multiple"]))))
    assert single[0] == ["date", "postal_zip", "rent", "note"]
    assert multiple[0] == ["date", "postal_zip", "home_value", "rent", "note"]
    assert single[1] == ["2026-01-31", "00123", "", "fixture"]
    assert multiple[1] == ["2026-01-31", "00123", "100.25", "", "fixture"]


def test_nine_constructions_keeps_missing_applicable_measure_not_other_row_types():
    fixture = {
        "dataset": {
            "id": "nine-constructions", "date_column": "date", "geo_id_column": "geo_id",
            "geography_column": "geography_type",
            "columns": ["date", "geo_id", "geography_type", "row_type", "applicable_variable_ids", "test_price", "test_regime"],
            "context_columns": ["date", "geo_id", "geography_type", "row_type", "applicable_variable_ids"],
            "variables": [
                {"variable_id": "test_price", "table_column": "test_price"},
                {"variable_id": "test_regime", "table_column": "test_regime"},
            ],
        },
        "rows": [
            ["2026-03-31", "ZIP_00123", "postal_zip", "zip_monthly", "test_price", None, None],
            ["2026-03-31", "ZIP_00123", "postal_zip", "zip_regime_quarterly", "test_regime", None, 2],
            ["2026-03-31", "COUNTY_00037", "county", "county_monthly", "test_price", 100, None],
        ],
    }
    result = run_js(
        "return ui.csvLines(ui.selectData(input.dataset, input.rows, {variableIds: ['test_price'], geography: 'postal_zip'}));",
        fixture,
    )
    records = list(csv.DictReader(io.StringIO("\n".join(result))))
    assert len(records) == 1
    assert records[0]["row_type"] == "zip_monthly"
    assert records[0]["test_price"] == ""
    assert records[0]["applicable_variable_ids"] == "test_price"


def test_csv_round_trips_commas_quotes_newlines_and_unicode(postal_fixture):
    notes = ['comma, inside', 'quoted "word"', "two\nlines", "two\r\nlines", "café"]
    postal_fixture["rows"] = [["2026-01-31", "00123", 1, None, note] for note in notes]
    lines = run_js("return ui.csvLines(ui.selectData(input.dataset, input.rows));", postal_fixture)
    records = list(csv.DictReader(io.StringIO("\r\n".join(lines), newline="")))
    assert [row["note"] for row in records] == notes
    assert all(row["postal_zip"] == "00123" and row["rent"] == "" for row in records)


def test_series_rejects_duplicate_dates_instead_of_aggregating(postal_fixture):
    postal_fixture["rows"].append(["2026-01-31", "00123", 200, 30, "duplicate fixture"])
    result = run_js(
        """
        try {
          ui.seriesPoints(input.dataset, input.rows, {place: '00123', variable: input.dataset.variables[0]});
          return {rejected: false};
        } catch (error) { return {rejected: true, message: error.message}; }
        """,
        postal_fixture,
    )
    assert result["rejected"] is True
    assert "multiple rows on the same date" in result["message"]


def test_series_preserves_nulls_missing_periods_and_frequency_boundaries(postal_fixture):
    postal_fixture["rows"] = [
        ["2026-04-30", "00123", 120, 30, "fixture"],
        ["2026-01-31", "00123", None, None, "fixture"],
        ["2026-02-28", "00123", 0, 20, "fixture"],
    ]
    result = run_js(
        """
        const points = ui.seriesPoints(input.dataset, input.rows, {place: '00123', variable: input.dataset.variables[0]});
        return {
          points,
          adjacent: ui.hasPeriodGap(points[0], points[1]),
          missingMonth: ui.hasPeriodGap(points[1], points[2]),
          adjacentQuarter: ui.hasPeriodGap({date:'2025-12-31', frequency:'quarterly'}, {date:'2026-03-31', frequency:'quarterly'}),
          missingQuarter: ui.hasPeriodGap({date:'2025-09-30', frequency:'quarterly'}, {date:'2026-03-31', frequency:'quarterly'}),
          changedFrequency: ui.hasPeriodGap({date:'2025-12-31', frequency:'monthly'}, {date:'2026-03-31', frequency:'quarterly'})
        };
        """,
        postal_fixture,
    )
    assert [point["date"] for point in result["points"]] == ["2026-01-31", "2026-02-28", "2026-04-30"]
    assert [point["value"] for point in result["points"]] == [None, 0, 120]
    assert result["adjacent"] is False
    assert result["missingMonth"] is True
    assert result["adjacentQuarter"] is False
    assert result["missingQuarter"] is True
    assert result["changedFrequency"] is True
