"""ZIP refresh uses new live inputs, fixed dates, and no archived forecasts."""
import json

import duckdb
import numpy as np
import pandas as pd

from src.forecasting.final_zip import (
    ALIASES, competitive_specifications, refit_history, run_zip,
)


def synthetic_panel():
    """Synthetic fixture only; never interpreted as provider observations."""
    rng = np.random.default_rng(19761)
    dates = pd.period_range("2015-01", "2026-12", freq="M")
    panel = pd.DataFrame(index=dates)
    for index, variable in enumerate(ALIASES):
        if variable in {"m", "cu"}:
            panel[variable] = 4 + rng.normal(0, .15, len(dates)).cumsum()
        else:
            growth = rng.normal(.1, .4, len(dates))
            for t in range(1, len(growth)):
                growth[t] += .35 * growth[t - 1]
            panel[variable] = (100 + index * 20) * np.exp(np.cumsum(growth) / 100)
    return panel


def test_fixed_competitive_contract_excludes_financing_expansion():
    specifications = competitive_specifications()
    assert len(specifications) == 9
    assert {s["family"] for s in specifications} == {"M1", "M2", "M3", "M4", "M8"}
    assert next(s for s in specifications if s["family"] == "M4")["variables"] == ["p", "ci", "cs", "cn"]


def test_refit_uses_new_values_and_cannot_leak_later_observations():
    specification = [s for s in competitive_specifications() if s["spec_id"] == "M1_shared_county_price_only"]
    panel = synthetic_panel()
    initial, failures, _ = refit_history({"ZIP_00123": panel}, specification,
        validation=["2020-12"], retrospective=[])
    assert failures.empty
    later = panel.copy()
    later.loc[later.index > pd.Period("2020-12"), "ci"] *= 2
    repeated, _, _ = refit_history({"ZIP_00123": later}, specification,
        validation=["2020-12"], retrospective=[])
    np.testing.assert_array_equal(initial.predicted, repeated.predicted)
    revised = panel.copy()
    revised.loc[pd.Period("2020-11"), "ci"] *= 1.15
    updated, _, _ = refit_history({"ZIP_00123": revised}, specification,
        validation=["2020-12"], retrospective=[])
    assert not np.allclose(initial.loc[initial.estimator.eq("BVAR"), "predicted"],
                           updated.loc[updated.estimator.eq("BVAR"), "predicted"])
    np.testing.assert_allclose(initial.loc[initial.estimator.ne("BVAR"), "predicted"],
                               updated.loc[updated.estimator.ne("BVAR"), "predicted"])


def test_historical_gaps_fail_without_restarting_the_training_sample():
    specification = [s for s in competitive_specifications() if s["spec_id"] == "M1_shared_county_price_only"]
    panel = synthetic_panel()
    panel.loc[pd.Period("2022-03"), "ci"] = np.nan
    forecasts, failures, diagnostics = refit_history({"ZIP_00123": panel}, specification,
        validation=["2020-12"], retrospective=["2023-01"])
    assert set(forecasts.phase) == {"validation"}
    assert diagnostics.train_start.eq("2015-01").all()
    assert len(failures) == 1
    assert "2022-03:ci" in failures.iloc[0].reason


def test_run_zip_has_no_saved_experiment_dependency_and_excludes_unfinished_months(tmp_path):
    panel = synthetic_panel()
    rows = []
    for alias, variable in ALIASES.items():
        geo = "ZIP_00123" if alias in {"p", "r"} else "US" if alias == "m" else "METRO_31080" if alias == "c" else "COUNTY_06037"
        for month, value in panel[alias].items():
            rows.append(dict(geo_id=geo, variable_id=variable,
                observation_date=month.to_timestamp("M"), value=value,
                source_id="synthetic_fixture", source_vintage="test", retrieved_at="2026-12-10",
                source_filename="synthetic.csv", checksum_sha256="a" * 64,
                is_imputed=False, is_interpolated=False))
    facts = pd.DataFrame(rows)
    database = tmp_path / "fixture.duckdb"
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE SCHEMA analytics; CREATE SCHEMA metadata; CREATE SCHEMA raw")
        connection.register("fixture_facts", facts)
        connection.execute("CREATE TABLE analytics.fact_housing_observation AS SELECT * FROM fixture_facts")
        connection.execute("CREATE TABLE metadata.geography AS SELECT '00123' postal_zip, '06037' county_fips")
        connection.execute("""CREATE TABLE raw.file_manifest AS SELECT 'synthetic_fixture' source_id,
            'test' data_vintage,'2026-12-10' retrieved_at,'synthetic.csv' source_filename,
            repeat('a',64) checksum_sha256,'synthetic-test-only.csv' relative_path""")
    out = tmp_path / "new_run"
    summary = run_zip(database, out, issue_month="2026-12", as_of="2026-12-10")
    assert summary["historical_reused"] is False
    assert summary["historical_refitted_from_live_duckdb"] is True
    assert (out / "comparison_forecasts.csv").is_file()
    assert not (tmp_path / "output/forecasting/la_zip_all_families_2026_12_08").exists()
    exported = pd.read_csv(out / "model_panel.csv", dtype={"geo_id": str})
    assert exported.loc[exported.month.eq("2026-12"), list(ALIASES)].isna().all().all()
    assert pd.read_csv(out / "excluded_not_yet_completed_months.csv").shape[0] == 8
    assert json.loads((out / "selection_lock.json").read_text())["date"] == "2026-12-10"
