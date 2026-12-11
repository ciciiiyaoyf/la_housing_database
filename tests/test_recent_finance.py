"""Behavioral checks for fresh financing runs and matched recent windows."""
import json

import duckdb
import numpy as np
import pandas as pd
import pytest

from src.forecasting import recent_finance as finance


@pytest.fixture
def panel():
    rng = np.random.default_rng(7812)
    months = pd.period_range("2015-01", "2027-10", freq="M")
    n = len(months)
    values = {a: scale*np.exp(np.cumsum(rng.normal(.1, noise, n))/100)
              for a, scale, noise in (("p", 700000, .7), ("i", 9000, 2), ("sale_price", 650000, 1.5),
                                      ("pay20", 3000, 1.1), ("s", 3000, 2.5), ("debt", 3e11, 1.2))}
    values["m"] = 4+np.cumsum(rng.normal(0, .04, n))
    return pd.DataFrame(values, index=months)


def _one(panel, start="full", origin="2023-10"):
    rows, fits, failures = [], [], []
    window = next(w for w in finance.DEFAULT_WINDOWS if w["window_id"] == start)
    finance._fit_system(panel, "M5_payment_20pct", finance.M5_SPECS["M5_payment_20pct"], "M5", window,
                        "validation", origin, ("p", "i"), [3, 6, 12], "fixture_hash", rows, fits, failures)
    return pd.DataFrame(rows), pd.DataFrame(fits), pd.DataFrame(failures)


def test_recent_fits_exclude_later_observations_and_keep_own_stability(panel):
    rows, fits, failures = _one(panel, "rolling48")
    modified = panel.copy()
    modified.loc["2023-11":, :] *= 9
    other, _, _ = _one(modified, "rolling48")
    np.testing.assert_array_equal(rows.forecast, other.forecast)
    assert rows.train_start.eq("2019-11").all()
    assert fits.level_months.eq(48).all() and fits.response_rows.eq(41).all()
    assert failures.empty
    assert set(rows.estimator) == {"BVAR", "AR3", "NAIVE"}
    assert rows.loc[rows.estimator.eq("NAIVE"), "radius"].eq(0).all()


def test_missing_finance_predictor_fails_system_without_filling_or_blocking_benchmarks(panel):
    panel.loc["2022-03", "pay20"] = np.nan
    rows, fits, failures = _one(panel, "rolling48")
    assert set(rows.estimator) == {"AR3", "NAIVE"}
    assert len(failures) == 1 and failures.iloc[0].estimator == "BVAR"
    assert "missing_monthly_training_cells" in failures.iloc[0].reason
    assert not fits.estimator.eq("BVAR").any()


def test_scores_do_not_join_windows_or_accept_missing_declared_origins(panel):
    a, _, _ = _one(panel, "full", "2023-07")
    b, _, _ = _one(panel, "rolling48", "2023-07")
    cfg = {"validation_origins": ["2023-07", "2023-10"], "assessment_origins": []}
    scores = finance.summarize_scores(pd.concat([a,b]), cfg)
    assert set(scores.window_id) == {"full", "rolling48"}
    assert scores.n.eq(1).all() and not scores.complete_origin_cohort.any()
    assert scores.expected_origins.eq(2).all()
    duplicate = pd.concat([a,a])
    with pytest.raises(ValueError, match="Duplicate forecast origins"):
        finance.summarize_scores(duplicate, cfg)


def test_m6_live_audit_records_absence_of_variation_not_zero_error(tmp_path):
    path = tmp_path/"fixture.duckdb"
    rows = pd.DataFrame(dict(county_fips="06037", variable_id=finance.M6_VARIABLE,
                             information_cutoff_date=pd.Timestamp(finance.CUTOFF),
                             month=pd.date_range("2025-01-31", periods=20, freq="ME"), value=.2))
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA analytics")
        con.register("rows", rows)
        con.execute("CREATE TABLE analytics.housing_finance_monthly_rt AS SELECT * FROM rows")
    data, status = finance.audit_m6(path)
    assert len(data) == 20 and status["distinct_values"] == 1
    assert status["rmse"] is None and status["mae"] is None
    assert status["status"] == "not_estimated"


def test_run_refits_from_loaders_and_provenance_does_not_absorb_old_outputs(tmp_path, monkeypatch, panel):
    db = tmp_path/"fixture.db"
    db.write_bytes(b"fixture database stand-in; loaders are isolated by this test")
    evidence = pd.DataFrame({"source_filename": ["fixture.csv"], "checksum_sha256": ["a"*64]})
    debt_panel = panel[["p", "s", "m", "debt"]].copy()
    debt_panel.loc[:"2021-12", "debt"] = np.nan
    calls = []
    def load_payment(path):
        calls.append(("M5", path))
        return panel[["p","i","m","sale_price","pay20"]], evidence, evidence
    def load_debt(path):
        calls.append(("M7", path))
        return debt_panel, evidence, evidence, evidence, evidence
    monkeypatch.setattr(finance, "load_payment_inputs", load_payment)
    monkeypatch.setattr(finance, "load_debt_inputs", load_debt)
    monkeypatch.setattr(finance, "audit_m6", lambda path: (evidence, {"status":"not_estimated", "rmse":None, "mae":None}))
    out = tmp_path/"results"
    cfg = {"validation_origins":["2023-01"], "assessment_origins":["2025-09"]}
    result = finance.run(db, out, cfg)
    assert [x[0] for x in calls] == ["M5", "M7"]
    assert result["successful_bvar_fits"] == 45 and result["failures"] == 0
    resolved = json.loads((out/"resolved_config.json").read_text())
    assert "forecasts.csv" not in resolved["database_inputs"]
    assert resolved["database_read_only"]
    rows = pd.read_csv(out/"forecasts.csv")
    history = rows[(rows.family=="M7") & (rows.phase=="exploratory")]
    assert history.train_start.eq("2022-01").all()
    current = rows[(rows.family=="M7") & (rows.phase=="current") & (rows.window_id=="rolling48")]
    assert current.train_start.eq("2022-09").all()
    fingerprint = resolved["source_provenance_hash"]
    finance.run(db, out, cfg)
    assert json.loads((out/"resolved_config.json").read_text())["source_provenance_hash"] == fingerprint
