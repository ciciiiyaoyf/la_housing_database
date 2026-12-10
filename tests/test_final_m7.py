"""Behavioral checks for the single fixed M7 sensitivity and input contract."""
import json

import duckdb
import numpy as np
import pandas as pd
import pytest

from src.forecasting import final_m7 as m7
from src.forecasting.final_core import fit
from src.forecasting.payment_bvar import fit_payment_bvar, forecast_paths


@pytest.fixture
def panel():
    rng = np.random.default_rng(9713)
    months = pd.period_range("2022-01", "2026-10", freq="M")
    n = len(months)
    return pd.DataFrame({
        "p": 800000*np.exp(np.cumsum(rng.normal(.2, .7, n))/100),
        "s": 3000*np.exp(np.cumsum(rng.normal(.1, 3, n))/100),
        "m": 4+np.cumsum(rng.normal(0, .05, n)),
        "debt": 3e11*np.exp(np.cumsum(rng.normal(.1, 1, n))/100),
    }, index=months)


def test_only_fixed_authorized_pair_and_origins():
    specs, jobs, variables = m7.fixed_contract()
    assert specs.variables.tolist() == ["p|s|m", "p|s|m|debt"]
    assert specs.lags.eq(3).all() and specs["lambda"].eq(.2).all()
    assert jobs.job_id.tolist() == list(range(900000, 900012))
    assert set(jobs.origin_month) == {"2025-07", "2025-10"}
    assert jobs.train_start.eq("2022-01").all()
    assert jobs.phase.eq("exploratory").all()
    assert jobs.outcomes.eq("p|s").all()
    assert set(variables.alias) == {"p", "s", "m", "debt"}


def test_fixed_kernel_matches_existing_audited_kernel_and_excludes_future(panel):
    # Renaming inventory to sales changes only the alias, not the mathematics.
    baseline = fit(panel, ["p", "s", "m"], "2022-01", "2025-07")
    existing = fit_payment_bvar(panel.rename(columns={"s": "i"}), ["p", "i", "m"], "2022-01", "2025-07")
    np.testing.assert_array_equal(baseline.beta, existing.beta)
    np.testing.assert_array_equal(baseline.sigma, existing.sigma)
    np.testing.assert_array_equal(m7.bvar_path(baseline), forecast_paths(existing, 12)["BVAR"])
    modified = panel.copy()
    modified.loc["2025-08":] = np.nan
    alternate = fit(modified, ["p", "s", "m", "debt"], "2022-01", "2025-07")
    original = fit(panel, ["p", "s", "m", "debt"], "2022-01", "2025-07")
    np.testing.assert_array_equal(original.beta, alternate.beta)
    np.testing.assert_array_equal(m7.bvar_path(original), m7.bvar_path(alternate))
    assert original.n == 36 and original.q == 13


@pytest.mark.parametrize("missing_kind", ["absent_month", "null_debt"])
def test_historical_debt_gaps_fail_without_interpolation(panel, missing_kind):
    if missing_kind == "absent_month":
        panel = panel.drop(pd.Period("2023-04", "M"))
    else:
        panel.loc["2023-04", "debt"] = np.nan
    with pytest.raises(ValueError, match="missing_monthly_training_cells"):
        fit(panel, ["p", "s", "m", "debt"], "2022-01", "2025-07")


def test_metrics_require_paired_origins_and_measure_direction_from_origin():
    rows = []
    for spec in m7.SPECS:
        for origin in m7.ORIGINS:
            for outcome in ("p", "s"):
                for horizon in m7.HORIZONS:
                    actual = np.nan if outcome == "s" and horizon == 12 else 110.
                    rows.append(dict(spec_id=spec, origin_month=origin, outcome=outcome, horizon=horizon,
                                     forecast=120. if spec == "M7_baseline" else 105., actual=actual, origin_value=100.))
    frame = pd.DataFrame(rows)
    # If one model lacks an actual, exclude this origin from BOTH score cells.
    frame.loc[frame.spec_id.eq("M7_raw_debt") & frame.origin_month.eq("2025-07") & frame.outcome.eq("p") & frame.horizon.eq(3), "actual"] = np.nan
    metrics, comparison = m7.matched_metrics(frame)
    matched = metrics[metrics.outcome.eq("p") & metrics.horizon.eq(3)]
    assert matched.n.eq(1).all() and matched.origins.eq("2025-10").all()
    assert matched.rmse.tolist() == [10., 5.]
    assert matched.direction_accuracy.eq(1.).all()
    missing = comparison[comparison.outcome.eq("s") & comparison.horizon.eq(12)].iloc[0]
    assert missing.n == 0 and pd.isna(missing.debt_rmse)
    assert "No 12-month" in missing.missing_reason


def _fixture_database(path, panel):
    """Synthetic unit-test database, never used as forecasting project data."""
    dates = panel.index.to_timestamp(how="end").normalize()
    county = panel[["p", "s", "m"]].rename(columns={"p": "zhvi", "s": "homes_sold", "m": "mortgage_rate_30y_monthly_average"})
    county = county.assign(date=dates, county_fips="06037")
    provenance = dict(source_vintage="fixture", retrieved_at="2026-12-01", source_filename="fixture.csv", checksum_sha256="a"*64)
    debt = pd.DataFrame(dict(month=dates[:56], value=panel.debt.iloc[:56], county_fips="06037",
                             variable_id=m7.DEBT_VARIABLE, information_cutoff_date=pd.Timestamp(m7.CUTOFF),
                             is_imputed=False, is_interpolated=False, is_scenario=True, is_modeled=True,
                             **provenance))
    lineage = pd.DataFrame([dict(month=month, county_fips="06037", variable_id=m7.DEBT_VARIABLE,
                                 information_cutoff_date=pd.Timestamp(m7.CUTOFF), input_role=role,
                                 source_id="fixture_debt", **provenance)
                            for month in dates[:56] for role in ("aggregate_payment_anchor", "raw_debt_level_anchor", "pmms_latest_eligible_rate_point", "pmms_reference_envelope_rate_point")])
    facts = pd.DataFrame([dict(geo_id="US" if alias == "m" else "COUNTY_06037", variable_id=m7.VARIABLES[alias],
                               observation_date=date, value=panel.iloc[i][alias], source_id=f"fixture_{alias}",
                               is_imputed=False, is_interpolated=False, **provenance)
                          for alias in ("p", "s", "m") for i, date in enumerate(dates)])
    manifest = pd.DataFrame([dict(source_id=f"fixture_{alias}", data_vintage="fixture", retrieved_at="2026-12-01",
                                  source_filename="fixture.csv", checksum_sha256="a"*64,
                                  relative_path="nonexistent/immutable.csv", download_url="https://example.invalid/fixture",
                                  provider_release_date=None, provider_release_date_status="unknown") for alias in ("p", "s", "m")])
    dictionary = pd.DataFrame({"variable_id": list(m7.VARIABLES.values())})
    with duckdb.connect(str(path)) as connection:
        for schema in ("analytics", "metadata", "raw"):
            connection.execute(f"CREATE SCHEMA {schema}")
        for table, frame in (("analytics.county_monthly_panel", county), ("analytics.housing_finance_monthly_rt", debt),
                             ("metadata.housing_finance_monthly_rt_lineage", lineage), ("analytics.fact_housing_observation", facts),
                             ("raw.file_manifest", manifest), ("metadata.variable_dictionary", dictionary)):
            connection.register("fixture_data", frame)
            connection.execute(f"CREATE TABLE {table} AS SELECT * FROM fixture_data")
            connection.unregister("fixture_data")


def test_loader_reads_only_live_database_and_rejects_changed_panel(tmp_path, monkeypatch, panel):
    database = tmp_path/"fixture.duckdb"
    _fixture_database(database, panel)
    actual_connect = duckdb.connect
    calls = []

    def record_connect(*args, **kwargs):
        calls.append(kwargs)
        return actual_connect(*args, **kwargs)

    monkeypatch.setattr(duckdb, "connect", record_connect)
    loaded, facts, debt, lineage, _ = m7.load_inputs(database)
    assert calls == [{"read_only": True}]
    assert len(debt) == 56 and len(lineage) == 224
    np.testing.assert_array_equal(loaded.loc[:"2026-08", "debt"], panel.loc[:"2026-08", "debt"])
    assert not (tmp_path/"nonexistent").exists()
    with actual_connect(str(database)) as connection:
        connection.execute("UPDATE analytics.county_monthly_panel SET zhvi=zhvi+1")
    with pytest.raises(ValueError, match="does not reconcile"):
        m7.load_inputs(database)


def test_runner_exactly_four_fits_and_reproducible_reference_artifacts(tmp_path, monkeypatch, panel):
    database = tmp_path/"fixture.duckdb"
    fixture = panel.copy()
    fixture.loc["2026-06":, "s"] = np.nan
    _fixture_database(database, fixture)
    original_fit = m7.fit
    calls = []

    def record_fit(*args, **kwargs):
        calls.append((args[1], args[2], args[3], kwargs))
        return original_fit(*args, **kwargs)

    monkeypatch.setattr(m7, "fit", record_fit)
    output = tmp_path/"results"
    summary = m7.run(database, output)
    assert len(calls) == 4
    assert summary["successful_fits"] == 4 and summary["scored_forecast_rows"] == 20
    assert summary["missing_actual_rows"] == 4 and not summary["final_selection_eligible"]
    assert not summary["true_historical_realtime_backtest"]
    points = pd.read_csv(output/"point_reference.csv")
    assert len(points) == 24 and points[["job_id", "outcome"]].duplicated().sum() == 0
    names = ["point_reference.csv", "coefficient_reference.csv", "covariance_reference.csv"]
    before = {name: (output/name).read_bytes() for name in names}
    m7.run(database, output)
    assert all((output/name).read_bytes() == before[name] for name in names)
    manifest = json.loads((output/"artifact_manifest.json").read_text())
    assert all(name in manifest["files"] for name in names)


def test_newly_available_sales_actuals_remove_stale_limitations(tmp_path, panel):
    database = tmp_path/"fixture.duckdb"
    _fixture_database(database, panel)
    output = tmp_path/"refreshed"
    summary = m7.run(database, output, as_of="2026-12-10")
    assert summary["as_of"] == "2026-12-10"
    assert summary["scored_forecast_rows"] == 24 and summary["missing_actual_rows"] == 0
    assert summary["missing_actual_target_months"] == {"p": [], "s": []}
    assert summary["latest_actual_months"] == {"p": "2026-10", "s": "2026-10"}
    assert not any("May 2026" in note or "actuals unavailable" in note for note in summary["limitations"])
    comparison = pd.read_csv(output/"matched_comparison.csv")
    assert comparison.n.eq(2).all()
