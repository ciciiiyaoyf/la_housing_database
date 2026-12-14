"""The local browser serves eligible rows even when restricted series coexist."""

import csv
import io
from urllib.error import HTTPError
from urllib.request import urlopen

import duckdb
import pytest

from src.reporting.query import query_observations, query_table
from test_data_browser import browser, read_json


@pytest.fixture
def mixed(browser):
    address, database = browser
    with duckdb.connect(str(database)) as con:
        con.execute("ALTER TABLE analytics.fact_housing_observation ADD COLUMN source_id VARCHAR")
        con.execute("""
            INSERT INTO analytics.fact_housing_observation
                (observation_date, geo_id, variable_id, value, source_id)
            VALUES
                ('2026-03-31', 'COUNTY_06001', 'usps_residential_vacancy_rate', 999, NULL),
                ('2026-03-31', 'COUNTY_06002', 'zori_smoothed_sa', 999, 'hud_usps_ncwm_quarterly'),
                ('2026-03-31', 'COUNTY_06003', 'us_baa_10y_spread_daily', 999, NULL),
                ('2026-03-31', 'COUNTY_06004', 'permits_total', 999, 'fred_baa10y'),
                ('2026-03-31', 'COUNTY_06005', 'permits_total', 999, 'other|hud_usps_ncwm_quarterly')
        """)
        con.execute("""
            CREATE TABLE analytics.macro_financial_monthly AS
            SELECT DATE '2026-03-31' AS date, 'US' AS geo_id,
                   4.0 AS us_federal_funds_rate_monthly,
                   999 AS us_baa_10y_spread_monthly_average,
                   999 AS us_baa_10y_spread_monthly_observation_count
        """)
    return address, database


def read_csv(url):
    with urlopen(url, timeout=15) as response:
        return list(csv.DictReader(io.StringIO(response.read().decode("utf-8"))))


def test_general_preview_csv_options_and_definitions_exclude_only_restricted_rows(mixed):
    address, database = mixed
    query = "?kind=observations&dataset=main"
    expected_ids = {"zori_smoothed_sa", "permits_total"}
    expected_places = {"COUNTY_06037", "ZIP_00501"}
    for field, expected in (("variable", expected_ids), ("geo-id", expected_places)):
        options = read_json(address + "/api/options" + query + "&field=" + field)["options"]
        assert {option["value"] for option in options} == expected
    preview = read_json(address + "/api/preview" + query)
    csv_rows = read_csv(address + "/api/download" + query)
    assert len(preview["rows"]) == len(csv_rows) == 3
    for rows in (preview["rows"], csv_rows):
        assert {row["variable_id"] for row in rows} == expected_ids
        assert {row["geo_id"] for row in rows} == expected_places
        assert sorted(float(row["value"]) for row in rows) == [12.0, 2100.0, 2150.0]
    definitions = read_csv(address + "/api/definitions" + query)
    assert {row["variable_id"] for row in definitions} == expected_ids
    selected = read_csv(address + "/api/download" + query + "&variable=zori_smoothed_sa")
    assert {row["geo_id"] for row in selected} == expected_places
    with duckdb.connect(str(database), read_only=True) as con:
        assert con.execute("SELECT count(*) FROM analytics.fact_housing_observation").fetchone() == (8,)
        with pytest.raises(ValueError, match="restricted HUD-USPS"):
            query_observations(con)


def test_macro_spreads_excluded_from_browser_only(mixed):
    address, database = mixed
    query = "?kind=table&dataset=macro-monthly"
    options = read_json(address + "/api/options" + query + "&field=variable")["options"]
    assert [row["value"] for row in options] == ["us_federal_funds_rate_monthly"]
    preview = read_json(address + "/api/preview" + query)
    csv_rows = read_csv(address + "/api/download" + query)
    assert set(preview["columns"]) == set(csv_rows[0]) == {"date", "geo_id", "us_federal_funds_rate_monthly"}
    assert float(csv_rows[0]["us_federal_funds_rate_monthly"]) == 4.0
    definitions = read_csv(address + "/api/definitions" + query)
    assert [row["variable_id"] for row in definitions] == ["us_federal_funds_rate_monthly"]
    with duckdb.connect(str(database), read_only=True) as con:
        frame, _ = query_table(con, dataset="macro-monthly")
        assert "us_baa_10y_spread_monthly_average" in frame.columns


def test_explicit_restricted_requests_fail_even_if_a_public_series_is_selected(mixed):
    address, _ = mixed
    for query in (
        "?kind=observations&dataset=main&variable=usps_residential_vacancy_rate&variable=permits_total",
        "?kind=observations&dataset=main&variable=us_baa_10y_spread_daily",
        "?kind=table&dataset=macro-monthly&variable=us_baa_10y_spread_monthly_average",
    ):
        for endpoint in ("preview", "download", "definitions"):
            with pytest.raises(HTTPError) as error:
                urlopen(address + "/api/" + endpoint + query, timeout=15)
            assert error.value.code == 400
