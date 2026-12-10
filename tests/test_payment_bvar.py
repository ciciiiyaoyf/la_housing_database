import numpy as np
import pandas as pd
import pytest
import duckdb

from src.forecasting.payment_bvar import (
    VARIABLES, check_variables, fit_payment_bvar, forecast_paths,
    load_payment_inputs, prepare_training,
)
from src.features.derived import mortgage_payment
from pathlib import Path
import json
import yaml
from src.forecasting import payment_bvar


@pytest.fixture
def panel():
    rng = np.random.default_rng(108)
    index = pd.period_range("2010-01", periods=150, freq="M")
    return pd.DataFrame({
        "p": 400000*np.exp(np.cumsum(rng.normal(.2, .8, len(index)))/100),
        "i": 8000*np.exp(np.cumsum(rng.normal(.1, 3, len(index)))/100),
        "m": 4+np.cumsum(rng.normal(0, .08, len(index))),
        "pay20": 1800*np.exp(np.cumsum(rng.normal(.2, 1, len(index)))/100),
    }, index=index)


def test_future_values_do_not_change_estimation_or_forecast(panel):
    origin = panel.index[110]
    variables = ["p", "i", "m", "pay20"]
    fit = fit_payment_bvar(panel, variables, panel.index[0], origin)
    altered = panel.copy()
    altered.loc[origin+1:] = np.nan
    alternate = fit_payment_bvar(altered, variables, panel.index[0], origin)
    np.testing.assert_array_equal(fit.beta, alternate.beta)
    np.testing.assert_array_equal(forecast_paths(fit, 12)["BVAR"], forecast_paths(alternate, 12)["BVAR"])


@pytest.mark.parametrize("missing_kind", ["absent_row", "null_cell"])
def test_calendar_gap_is_not_silently_differenced_or_filled(panel, missing_kind):
    missing = panel.index[60]
    if missing_kind == "absent_row":
        panel = panel.drop(index=missing)
    else:
        panel.loc[missing, "i"] = np.nan
    with pytest.raises(ValueError, match="Missing or nonfinite"):
        prepare_training(panel, ["p", "i"], panel.index[0], panel.index[-1])


def test_fixed_downpayment_scaling_preserves_growth_and_housing_forecast(panel):
    panel["pay10"] = panel.pay20*1.125
    fit20 = fit_payment_bvar(panel, ["p", "i", "m", "pay20"], panel.index[0], panel.index[-1])
    fit10 = fit_payment_bvar(panel, ["p", "i", "m", "pay10"], panel.index[0], panel.index[-1])
    np.testing.assert_allclose(fit20.values, fit10.values, rtol=0, atol=2e-12)
    forecast20 = forecast_paths(fit20, 12)["BVAR"]
    forecast10 = forecast_paths(fit10, 12)["BVAR"]
    np.testing.assert_allclose(forecast20[:, :3], forecast10[:, :3], rtol=1e-10, atol=1e-7)
    np.testing.assert_allclose(forecast20[:, 3]*1.125, forecast10[:, 3], rtol=1e-10)
    with pytest.raises(ValueError, match="never include both"):
        check_variables(["p", "i", "m", "pay20", "pay10"])


def test_constant_predictor_stops_instead_of_using_prior_to_hide_rank_failure(panel):
    panel["m"] = 4.0
    with pytest.raises(ValueError, match="Rank-deficient"):
        fit_payment_bvar(panel, ["p", "i", "m"], panel.index[0], panel.index[-1])


def test_training_dates_and_response_counts_preserve_common_holdback(panel):
    fit = fit_payment_bvar(panel, ["p", "i"], panel.index[10], panel.index[109], lag=1)
    assert fit.level_months == 100
    assert fit.n_response == 93
    assert fit.response_start == str(panel.index[17])
    assert fit.origin == str(panel.index[109])


def test_nonpositive_housing_value_stops_log_transform(panel):
    panel.loc[panel.index[80], "p"] = 0
    with pytest.raises(ValueError, match="Nonpositive"):
        prepare_training(panel, ["p", "i"], panel.index[0], panel.index[-1])


def test_inputs_are_read_only_duckdb_values_with_provenance_without_raw_reads(tmp_path, monkeypatch):
    # Synthetic database fixture. Raw paths deliberately do not exist: the
    # forecasting reader must use DB values, not open an archived source.
    dates = pd.date_range("2020-01-31", periods=4, freq="ME")
    rows = []
    sources = []
    for alias in ("p", "i", "m", "sale_price"):
        source_id = f"fixture_{alias}"
        sources.append(dict(source_id=source_id, data_vintage="fixture", retrieved_at="2020-06-01",
                            source_filename=f"{alias}.csv", checksum_sha256="a"*64,
                            relative_path=f"nonexistent/{alias}.csv", download_url="https://example.invalid/fixture",
                            provider_release_date=None, provider_release_date_status="unknown"))
        for j, date in enumerate(dates):
            rows.append(dict(geo_id="US" if alias == "m" else "COUNTY_06037", variable_id=VARIABLES[alias],
                             observation_date=date, value={"p": 400000, "i": 8000, "m": 4, "sale_price": 500000}[alias]+j,
                             source_id=source_id, source_vintage="fixture", retrieved_at="2020-06-01",
                             source_filename=f"{alias}.csv", checksum_sha256="a"*64,
                             is_imputed=False, is_interpolated=False))
    facts = pd.DataFrame(rows)
    manifest = pd.DataFrame(sources)
    source_price = pd.Series([500000+j for j in range(4)])
    rate = pd.Series([4+j for j in range(4)])
    payments = pd.DataFrame(dict(date=dates, county_fips="06037",
                                mortgage_payment_20pct_down=mortgage_payment(source_price, rate, .2),
                                mortgage_payment_10pct_down=mortgage_payment(source_price, rate, .1)))
    dictionary = pd.DataFrame({"variable_id": list(VARIABLES.values())})
    path = tmp_path / "fixture.duckdb"
    with duckdb.connect(str(path)) as connection:
        for schema in ("analytics", "raw", "metadata"):
            connection.execute(f"CREATE SCHEMA {schema}")
        for frame, table in ((facts, "analytics.fact_housing_observation"), (manifest, "raw.file_manifest"),
                             (payments, "analytics.county_monthly_panel"), (dictionary, "metadata.variable_dictionary")):
            connection.register("fixture_frame", frame)
            connection.execute(f"CREATE TABLE {table} AS SELECT * FROM fixture_frame")
            connection.unregister("fixture_frame")
    actual_connect = duckdb.connect
    calls = []

    def tracked_connect(*args, **kwargs):
        calls.append(kwargs)
        return actual_connect(*args, **kwargs)

    monkeypatch.setattr(duckdb, "connect", tracked_connect)
    panel, provenance, loaded_dictionary = load_payment_inputs(path)
    assert calls == [{"read_only": True}]
    assert len(provenance) == 16
    assert set(loaded_dictionary.variable_id) == set(VARIABLES.values())
    np.testing.assert_allclose(panel.pay10 / panel.pay20, 1.125)
    np.testing.assert_array_equal(panel.sale_price, source_price)
    assert not (tmp_path / "nonexistent").exists()


def test_retained_specs_rerun_without_alternative_and_use_actual_target_lead(tmp_path, monkeypatch, panel):
    """A fixed target is a path point, not a nominal three-month forecast."""
    panel = panel.copy()
    rng = np.random.default_rng(732)
    panel["sale_price"] = panel.p*np.exp(np.cumsum(rng.normal(0, .2, len(panel)))/100)
    panel["pay10"] = panel.pay20*1.125
    dictionary = pd.DataFrame({"variable_id": list(VARIABLES.values())})
    monkeypatch.setattr(payment_bvar, "load_payment_inputs", lambda *_: (panel, pd.DataFrame(), dictionary))
    source_config = Path(__file__).resolve().parents[1]/"config/forecasting_m5_finalization.yaml"
    config = yaml.safe_load(source_config.read_text())
    current = panel.index.max()
    config.update(as_of=str((current+1).to_timestamp().date()), train_start=str(panel.index.min()),
                  validation_origins=[str(panel.index[110])], retrospective_origins=[],
                  illustrative_target_month=str(current+5))
    path = tmp_path/"config.yaml"
    path.write_text(yaml.safe_dump(config))
    actual_fit = payment_bvar.fit_payment_bvar
    fitted_aliases = []

    def tracked_fit(frame, variables, *args, **kwargs):
        fitted_aliases.append(variables)
        return actual_fit(frame, variables, *args, **kwargs)

    monkeypatch.setattr(payment_bvar, "fit_payment_bvar", tracked_fit)
    result = payment_bvar.run_payment_experiment(tmp_path/"unused.duckdb", path, tmp_path/"run")
    assert len(fitted_aliases) == 6
    assert all("pay10" not in aliases for aliases in fitted_aliases)
    assert result["payment_alternative_estimated"] is False
    assert result["illustrative_target_lead"] == 5
    actual = pd.read_csv(tmp_path/"run/fixed_target_month_forecasts.csv")
    assert len(actual) == 24 and actual.horizon.eq(5).all()
    assert actual.target_month.eq(str(current+5)).all()
    assert set(pd.read_csv(tmp_path/"run/forecasts.csv").horizon) == {3, 6, 12}
    fitted = actual_fit(panel, ["p", "i", "m", "pay20"], panel.index.min(), current)
    expected = forecast_paths(fitted, 12)["BVAR"][4, 0]
    row = actual[actual.model_id.eq("M5_payment_20pct") & actual.estimator.eq("BVAR") & actual.outcome.eq("p")].iloc[0]
    assert row.predicted == pytest.approx(expected)
    equivalence = json.loads((tmp_path/"run/scenario_equivalence.json").read_text())
    assert equivalence["alternative_estimated"] is False and equivalence["forecast_pairs"] == 0
