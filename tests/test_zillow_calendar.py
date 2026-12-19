"""Calendar boundary checks for ZIP growth and county year-end comparisons."""

import numpy as np
import pandas as pd
import pytest

from src.harmonization.build import _calculated_zip_growth, _calculated_zip_yoy, _slow_frequency_panels
from src.validation.qa import _county_year_end_zhvi_failures


@pytest.mark.parametrize("field", ["zhvi", "zori"])
def test_zip_growth_matches_calendar_ends_and_preserves_gaps(field):
    frame = pd.DataFrame({
        "postal_zip": ["90001"] * 6 + ["90002"],
        "date": pd.to_datetime([
            "2023-02-28", "2024-02-29", "2024-03-31",
            "2024-04-30", "2024-05-31", "2024-07-31", "2024-03-31",
        ]),
        field: [100.0, 120.0, 132.0, 150.0, 165.0, 170.0, 200.0],
    })
    mom = _calculated_zip_growth(frame, field, 1)
    assert mom[2] == pytest.approx(0.10)
    assert mom[4] == pytest.approx(0.10)
    assert mom[[0, 1, 5, 6]].isna().all()
    yoy = _calculated_zip_growth(frame, field, 12)
    assert yoy[1] == pytest.approx(0.20)
    assert yoy.count() == 1


def test_redfin_zip_yoy_handles_leap_month_and_excludes_zero_denominators():
    panel = pd.DataFrame({
        "postal_zip": ["90001", "90001", "90002", "90002"],
        "date": pd.to_datetime(["2023-02-28", "2024-02-29"] * 2),
        "active_listings": [100, 115, 0, 2],
    })
    yoy = _calculated_zip_yoy(panel, "active_listings")
    assert yoy[1] == pytest.approx(15.0)
    assert yoy.count() == 1


def test_year_end_requires_observed_december_and_consecutive_years():
    monthly = pd.DataFrame({
        "date": pd.to_datetime([
            "2019-12-31", "2021-12-31", "2022-12-31", "2023-11-30", "2023-12-31",
        ]),
        "zhvi": [80.0, 100.0, 120.0, 130.0, np.nan],
        "homes_sold": [1, 3, 4, 5, 6],
    })
    annual_facts = pd.DataFrame({
        "geo_id": "COUNTY_06037", "final_frequency": "annual",
        "observation_date": pd.to_datetime(["2021-12-31", "2022-12-31", "2023-12-31"]),
        "variable_id": "fhfa_hpi_la_county_all_transactions_nsa_annual",
        "value": [100.0, 110.0, 125.0], "source_vintage": "2024-06-01",
        "retrieved_at": "2024-06-01T12:00:00Z",
    })
    annual = _slow_frequency_panels(annual_facts, monthly)["county_annual"]
    annual = annual.assign(date=annual.year_end, geo_id="COUNTY_06037")
    by_year = annual.set_index(annual.date.dt.year)
    assert pd.isna(by_year.loc[2021, "zhvi_growth_yoy_year_end"])
    assert by_year.loc[2022, "zhvi_growth_yoy_year_end"] == pytest.approx(0.20)
    assert by_year.loc[2022, "fhfa_vs_zhvi_growth_gap_yoy"] == pytest.approx(-0.10)
    assert by_year.loc[2023, [
        "zhvi_year_end", "zhvi_growth_yoy_year_end", "fhfa_vs_zhvi_growth_gap_yoy",
    ]].isna().all()
    assert _county_year_end_zhvi_failures(monthly, annual).empty
    annual.loc[annual.date.dt.year.eq(2023), "zhvi_year_end"] = 130.0
    failures = _county_year_end_zhvi_failures(monthly, annual)
    assert failures.variable.tolist() == ["zhvi_year_end"]
