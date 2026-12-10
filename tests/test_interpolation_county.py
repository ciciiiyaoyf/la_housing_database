"""Interpolation changes operational feasibility, never validation ranking."""
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.forecasting import interpolation_county as ic


def candidate_metrics():
    common = dict(geo_id="COUNTY_06037", outcome="p", horizon=3, cohort="price_only",
        phase="validation", complete_origin_cohort=True, stable_all=True, matched_AR3=True,
        matched_NAIVE=True, n=5, origins="|".join(ic.county.VALIDATION), train_start="2015-01")
    return pd.DataFrame([
        dict(common, spec_id="county_M8_price_only", estimator="BVAR", variables="p|i|m|u|c", rmse=10., mae=8.),
        dict(common, spec_id="county_M2_price_only", estimator="BVAR", variables="p|i|m", rmse=11., mae=9.),
        dict(common, spec_id="county_M1_price_only", estimator="NAIVE", variables="p|i", rmse=11., mae=10.),
        dict(common, spec_id="county_M3_price_only", estimator="BVAR", variables="p|i|u", rmse=1., mae=1.,
             phase="retrospective"),
    ])


def test_ranking_uses_only_original_complete_validation_and_complexity_tie():
    ranked = ic.ranked_candidates(candidate_metrics())
    assert list(ranked.spec_id) == ["county_M8_price_only", "county_M1_price_only", "county_M2_price_only"]
    assert list(ranked.validation_rank) == [1, 2, 3]
    saved = ranked.head(1).drop(columns="validation_rank")
    ic.verify_frozen_ranking(ranked, saved)
    saved.loc[saved.index[0], "spec_id"] = "county_M2_price_only"
    with pytest.raises(ValueError, match="does not reproduce"):
        ic.verify_frozen_ranking(ranked, saved)


def test_unmatched_validation_starts_fail_before_reuse():
    metrics = candidate_metrics()
    metrics.loc[1, "train_start"] = "2016-01"
    with pytest.raises(ValueError, match="incomparable training starts"):
        ic.ranked_candidates(metrics)


def test_revised_live_inputs_require_historical_refit(tmp_path):
    panel = pd.DataFrame(dict(geo_level=["county"], geo_id=["COUNTY_06037"], month=["2026-10-31"], p=[100.], u=[np.nan]))
    old, new = tmp_path / "old.csv", tmp_path / "new.csv"
    panel.to_csv(old, index=False); panel.to_csv(new, index=False)
    assert ic.verify_live_panel(old, new) == 2
    panel.loc[0, "p"] = 101.
    panel.to_csv(new, index=False)
    with pytest.raises(ValueError, match="rerun validation first"):
        ic.verify_live_panel(old, new)


def test_injected_layer_cannot_reuse_a_stale_fingerprint():
    live = pd.DataFrame(dict(geo_id=["COUNTY_06037"], variable_id=["unemployment_rate"],
        observation_date=[pd.Timestamp("2025-10-31")], imputed_value=[5.7], layer_fingerprint=["unchanged"] ))
    assert ic.verify_supplied_layer(None, live) is live
    altered = live.copy()
    altered.loc[0, "imputed_value"] = 0.
    with pytest.raises(ValueError, match="differs from live DuckDB"):
        ic.verify_supplied_layer(altered, live)


def test_postgap_origins_require_realized_targets_and_right_anchor():
    dates = pd.period_range("2015-01", "2026-10", freq="M")
    actuals = pd.Series(100., index=dates)
    assert len(ic.postgap_origins(actuals, 3)) == 9
    assert len(ic.postgap_origins(actuals, 6)) == 6
    assert ic.postgap_origins(actuals, 12) == []
    assert str(ic.postgap_origins(actuals, 3)[0]) == "2025-11"
    actuals.loc[pd.Period("2026-02", "M")] = np.nan
    assert str(ic.postgap_origins(actuals, 3)[0]) == "2025-12"


def test_inventory_november_actual_allows_one_twelve_month_postgap_error():
    actuals = pd.Series(100., index=pd.period_range("2015-01", "2026-11", freq="M"))
    assert list(map(str, ic.postgap_origins(actuals, 12))) == ["2025-11"]


def test_paired_comparison_uses_intersection_and_keeps_unstable_errors():
    common = dict(geo_id="COUNTY_06037", outcome="p", selection_horizon=3, horizon=3,
        train_start="2015-01", spec_id="county_M8_price_only", estimator="BVAR", actual=100.)
    rows = pd.DataFrame([
        dict(common, role="original_interpolated", origin_month="2025-11", target_month="2026-02", forecast=110., stable=False),
        dict(common, role="original_interpolated", origin_month="2025-12", target_month="2026-03", forecast=120., stable=True),
        dict(common, role="unimputed_fallback", origin_month="2025-11", target_month="2026-02", forecast=105., stable=True),
    ])
    result = ic.paired_postgap_metrics(rows).iloc[0]
    assert result.n == 1 and result.original_rmse == 10. and result.fallback_rmse == 5.
    assert result.original_stable_origins == 0
    assert result.unstable_errors_retained
    assert result.origins == "2025-11"


def test_paired_different_actuals_fail():
    common = dict(geo_id="COUNTY_06037", outcome="p", selection_horizon=3, horizon=3,
        train_start="2015-01", spec_id="county_M8_price_only", estimator="BVAR",
        origin_month="2025-11", target_month="2026-02", forecast=110., stable=True)
    rows = pd.DataFrame([dict(common, role="original_interpolated", actual=100.),
                         dict(common, role="unimputed_fallback", actual=101.)])
    with pytest.raises(ValueError, match="actual values differ"):
        ic.paired_postgap_metrics(rows)


def test_operational_gate_skips_unstable_without_consulting_later_errors():
    group = ic.ranked_candidates(candidate_metrics())
    called = []
    class Evaluator:
        def candidate(self, row, scenario):
            called.append(row.validation_rank)
            return dict(status="unstable_current_fit" if row.validation_rank == 1 else "available_stable")
    candidate, _, attempts = ic._pick(group, Evaluator(), "linear")
    assert candidate.validation_rank == 2 and called == [1, 2]
    assert len(attempts) == 2


def test_benchmark_stability_is_not_inherited_from_parent_bvar(monkeypatch):
    evaluator = ic.CountyEvaluator({}, pd.DataFrame())
    system = dict(geo_id="COUNTY_06037", spec_id="county_M8_price_only", family="M8", scenario="linear",
        train_start="2015-01", origin_month="2026-10", variables="p|i|m|u|c", status="fitted",
        reason="", imputed_training_cells=2, radius=1.2, stable=False, level_months=142,
        response_rows=135, panel=pd.DataFrame(), fitted=object(), overlay_audit=pd.DataFrame())
    monkeypatch.setattr(evaluator, "system", lambda *args, **kwargs: system)
    monkeypatch.setattr(ic, "benchmark", lambda *args: (np.repeat(100., 12), .9))
    row = SimpleNamespace(geo_id="COUNTY_06037", spec_id="county_M8_price_only", estimator="AR3", outcome="p")
    result = evaluator.candidate(row)
    assert result["status"] == "available_stable" and result["radius"] == .9
    assert result["imputed_training_cells"] == 0
