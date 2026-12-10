"""Refreshed M5 exports must reconcile the whole used history and current jobs."""
from pathlib import Path
import json

import numpy as np
import pandas as pd
import pytest

from src.forecasting import finalization


@pytest.fixture
def m5_source(tmp_path, monkeypatch):
    # Explicit synthetic fixture; no project database or observation file read.
    months = pd.period_range("2015-01", "2026-11", freq="M")
    panel = pd.DataFrame({"p": 100+np.arange(len(months)), "i": 200+np.arange(len(months)),
                          "m": 3+np.arange(len(months))*.001,
                          "sale_price": 150+np.arange(len(months)),
                          "pay20": 50+np.arange(len(months))*.1}, index=months)
    source = tmp_path/"source"
    source.mkdir()
    config = {"train_start": "2015-01", "current_common_origin": "2026-10", "models": {
        "rate_baseline": ["p", "i", "m"], "underlying_price_control": ["p", "i", "m", "sale_price"],
        "M5_payment_20pct": ["p", "i", "m", "pay20"]}}
    (source/"resolved_config.json").write_text(json.dumps(config))
    panel.to_csv(source/"model_panel.csv", index_label="month")
    rows = [dict(model_id=model, estimator="BVAR", phase="latest_complete_panel", origin="2026-10",
                 horizon=h, outcome=outcome, target_month=str(pd.Period("2026-10", "M")+h),
                 predicted=300+h, actual=np.nan)
            for model in config["models"] for h in (3, 6, 12) for outcome in ("p", "i")]
    pd.DataFrame(rows).to_csv(source/"forecasts.csv", index=False)
    rows = [dict(model_id=model, estimator="BVAR", phase="latest_complete_panel", origin="2026-10",
                 horizon=5, outcome=outcome, target_month="2027-03", predicted=305., actual=np.nan)
            for model in config["models"] for outcome in ("p", "i")]
    pd.DataFrame(rows).to_csv(source/"fixed_target_month_forecasts.csv", index=False)
    pd.DataFrame({"model_id": list(config["models"])}).to_csv(source/"metrics.csv", index=False)
    pd.DataFrame({"model_id": list(config["models"]), "origin": "2026-10"}).to_csv(source/"fit_diagnostics.csv", index=False)
    pd.DataFrame({"alias": list(panel)}).to_csv(source/"transformation_log.csv", index=False)
    monkeypatch.setattr(finalization, "load_payment_inputs", lambda _: (panel, pd.DataFrame(), pd.DataFrame()))
    return tmp_path, source, panel, config


def test_refreshed_m5_exports_actual_march_lead_and_current_native_jobs(m5_source):
    root, source, _, _ = m5_source
    out = root/"export"
    result = finalization.retain_m5(root, out, source=source, as_of="2026-12-10")
    assert result["current_origin"] == "2026-10" and result["estimation_inputs_reconciled"]
    jobs = pd.read_csv(out/"forecast_jobs.csv")
    refs = pd.read_csv(out/"python_reference_forecasts.csv")
    assert len(jobs) == 12 and jobs.phase.eq("current").all()
    assert set(jobs.horizon) == {3, 5, 6, 12}
    march = jobs[jobs.horizon.eq(5)]
    assert len(march) == 3 and march.origin_month.eq("2026-10").all()
    assert len(refs[refs.job_id.isin(march.job_id)]) == 6
    assert not refs.duplicated(["job_id", "outcome"]).any()


@pytest.mark.parametrize("drift", ["changed_value", "missing_month"])
def test_refreshed_m5_rejects_input_drift_after_legacy_may_cutoff(m5_source, drift):
    root, source, _, _ = m5_source
    exported = pd.read_csv(source/"model_panel.csv", index_col="month")
    if drift == "changed_value":
        exported.loc["2026-09", "i"] += 1
    else:
        exported = exported.drop(index="2026-09")
    exported.to_csv(source/"model_panel.csv")
    with pytest.raises(ValueError, match="no longer reconcile"):
        finalization.retain_m5(root, root/"export", source=source)


def test_refreshed_m5_rejects_expansion_to_unauthorized_payment_spec(m5_source):
    root, source, _, config = m5_source
    config["models"]["M5_payment_10pct"] = ["p", "i", "m", "pay10"]
    (source/"resolved_config.json").write_text(json.dumps(config))
    with pytest.raises(ValueError, match="exactly the three authorized"):
        finalization.retain_m5(root, root/"export", source=source)
