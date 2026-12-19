"""Checks for frozen validation order and transparent current-fit fallback."""
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.forecasting import final_operational as operational


CONFIG = {
    "M1_price": {"family": "M1", "variables": ["p", "ci"]},
    "M2_price": {"family": "M2", "variables": ["p", "ci", "m"]},
    "M3_price": {"family": "M3", "variables": ["p", "ci", "cu"]},
}


def candidate(spec="M3_price", estimator="BVAR", horizon=3):
    return SimpleNamespace(geo_id="ZIP_90001", outcome="p", horizon=horizon,
                           spec_id=spec, source_spec_id=spec, estimator=estimator,
                           train_start="2015-01", rmse=10.)


def metric(spec, rmse, **changes):
    return dict(geo_id="ZIP_90001", outcome="p", horizon=3, spec_id=spec,
                estimator="BVAR", phase="validation", n=5,
                origins="|".join(operational.VALIDATION), train_start="2015-01",
                rmse=rmse, mae=rmse*.8, direction_accuracy=.8, stable_all=True) | changes


def test_rent_review_uses_calendar_neighbors_and_checksums_in_each_live_training_window():
    def observation(geo, month, digest, value=2500.0):
        return dict(geo_id=geo, month=pd.Period(month, "M"), variable_id="zori_smoothed_sa",
                    value=value, source_id="zillow_zip_zori_smoothed_sa", checksum_sha256=digest*64,
                    source_filename=f"snapshot_{month}.csv")

    facts = pd.DataFrame([
        observation("ZIP_91011", "2026-08", "a"),
        observation("ZIP_91011", "2026-09", "a", 4600.0),  # Same content, another retrieval.
        observation("ZIP_00123", "2026-10", "b"),
        observation("ZIP_00123", "2026-09", "a"),
        observation("ZIP_00123", "2026-11", "b"),
        observation("ZIP_90265", "2026-07", "a"),
        observation("ZIP_90265", "2026-08", "b", np.nan),
        observation("ZIP_90265", "2026-09", "b"),
        observation("COUNTY_06037", "2026-08", "a"),
        observation("COUNTY_06037", "2026-09", "b"),
    ])
    boundaries = operational.rent_release_boundaries(facts)
    assert boundaries == {"ZIP_00123": (pd.Period("2026-10", "M"),)}
    choice = SimpleNamespace(outcome="r", geo_id="ZIP_00123", train_start="2026-09")
    assert operational.crosses_rent_release(boundaries, choice, "2026-10")
    assert not operational.crosses_rent_release(boundaries, choice, "2026-09")
    assert not operational.crosses_rent_release(boundaries, choice, "")
    choice.outcome = "p"
    assert not operational.crosses_rent_release(boundaries, choice, "2026-11")
    choice.outcome, choice.train_start = "r", "2026-10"
    assert not operational.crosses_rent_release(boundaries, choice, "2026-11")
    assert not operational.rent_release_boundaries(facts.assign(checksum_sha256="c"*64))


def test_ranking_never_uses_retrospective_or_unmatched_candidates():
    metrics = pd.DataFrame([
        metric("M3_price", 10.), metric("M2_price", 12.), metric("M1_price", 14.),
        metric("M1_price", .01, phase="retrospective"),
        metric("M2_price", .02, train_start="2017-01"),
        metric("M2_price", .03, n=4),
        metric("M2_price", .04, origins="2020-12|2021-03|2021-06|2021-09|2021-09"),
        metric("M2_price", .05, stable_all=False),
    ])
    ranked = operational.ranked_candidates(metrics, candidate(), CONFIG)
    assert ranked.spec_id.tolist() == ["M3_price", "M2_price", "M1_price"]
    assert ranked.rmse.tolist() == [10., 12., 14.]
    assert ranked.validation_rank.tolist() == [1, 2, 3]


def test_original_frozen_choice_cannot_be_silently_replaced():
    with pytest.raises(ValueError, match="rank 1"):
        operational.ranked_candidates(pd.DataFrame([metric("M1_price", 1.), metric("M3_price", 10.)]), candidate(), CONFIG)
    with pytest.raises(ValueError, match="score changed"):
        operational.ranked_candidates(pd.DataFrame([metric("M3_price", 11.)]), candidate(), CONFIG)


def test_skip_only_unavailable_current_fits_and_stop_at_first_healthy_candidate():
    original = candidate()
    ranked = operational.ranked_candidates(pd.DataFrame([metric("M3_price", 10.), metric("M2_price", 12.), metric("M1_price", 14.)]), original, CONFIG)
    calls = []

    def evaluator(row):
        calls.append(row.spec_id)
        if row.spec_id == "M3_price":
            return dict(status="blocked_current_fit", reason="missing_monthly_training_cells=2025-10:cu")
        return dict(status="available_stable", radius=.8, origin="2026-05")

    chosen, result, attempts = operational.choose_available(ranked, evaluator)
    assert chosen.spec_id == "M2_price" and chosen.validation_rank == 2
    assert calls == ["M3_price", "M2_price"]
    assert attempts[0]["validation_rmse"] == 10.
    assert "2025-10:cu" in attempts[0]["current_reason"]
    assert original.spec_id == "M3_price" and original.rmse == 10.


@pytest.fixture
def panel():
    rng = np.random.default_rng(461)
    months = pd.period_range("2015-01", "2026-12", freq="M")
    length = len(months)
    frame = pd.DataFrame({
        "p": 400000*np.exp(np.cumsum(rng.normal(.2, .6, length))/100),
        "ci": 7000*np.exp(np.cumsum(rng.normal(.1, 3, length))/100),
        "m": 4+np.cumsum(rng.normal(0, .07, length)),
        "cu": 6+np.cumsum(rng.normal(0, .12, length)),
    }, index=months)
    frame.loc["2026-11":, "p"] = np.nan
    frame.loc["2026-06":, "ci"] = np.nan
    frame.loc["2025-10", "cu"] = np.nan
    return frame


def test_current_internal_gap_blocks_original_while_native_benchmark_uses_own_endpoint(panel):
    evaluate = operational.CurrentEvaluator({"ZIP_90001": panel}, CONFIG)
    original = evaluate(candidate())
    assert original["status"] == "blocked_current_fit"
    assert original["origin"] == "2026-05"
    assert "2025-10:cu" in original["reason"]
    fallback = evaluate(candidate("M1_price", "NAIVE"))
    assert fallback["status"] == "available_stable" and fallback["origin"] == "2026-10"
    assert fallback["variables"] == ["p"]
    assert fallback["predictions"]["p"][4] == panel.loc["2026-10", "p"]
    assert operational.MARCH.ordinal-pd.Period(fallback["origin"], "M").ordinal == 5


def test_current_fit_is_memoized_across_horizons_and_bvar_ignores_ar_health(panel, monkeypatch):
    def disallow_benchmarks(*args, **kwargs):
        raise AssertionError("BVAR must not fit an unrelated AR3 benchmark")

    monkeypatch.setattr(operational, "benchmark", disallow_benchmarks)
    evaluate = operational.CurrentEvaluator({"ZIP_90001": panel}, CONFIG)
    first = evaluate(candidate("M1_price", horizon=3))
    second = evaluate(candidate("M1_price", horizon=12))
    assert first is second and evaluate.fit_count == 1
    assert first["status"] == "available_stable"
    assert len(first["predictions"]["p"]) == 12
    assert first["origin"] == "2026-05"


def test_current_stability_failure_is_not_accepted(panel, monkeypatch):
    actual_fit = operational.fit

    def unstable_fit(*args, **kwargs):
        result = actual_fit(*args, **kwargs)
        result.radius = 1.01
        return result

    monkeypatch.setattr(operational, "fit", unstable_fit)
    evaluate = operational.CurrentEvaluator({"ZIP_90001": panel}, CONFIG)
    result = evaluate(candidate("M1_price"))
    assert result["status"] == "unstable_current_fit"
    assert result["radius"] == 1.01
    assert "current_spectral_radius" in result["reason"]


def test_exhausting_candidates_reports_block_instead_of_restarting_history():
    ranked = operational.ranked_candidates(pd.DataFrame([metric("M3_price", 10.), metric("M1_price", 11.)]), candidate(), CONFIG)
    chosen, result, attempts = operational.choose_available(ranked, lambda row: dict(status="blocked_current_fit", reason="calendar gap"))
    assert chosen is None and result is None and len(attempts) == 2


def test_explicit_issue_date_does_not_train_on_unfinished_month(panel):
    panel = panel.copy()
    panel.loc["2026-11", "p"] = 900000.
    evaluate = operational.CurrentEvaluator({"ZIP_90001": panel}, CONFIG,
        issue_date="2026-11-15", example_target="2028-02")
    result = evaluate(candidate("M1_price", "NAIVE"))
    assert result["origin"] == "2026-10"
    assert len(result["predictions"]["p"]) == 16
    assert result["predictions"]["p"][-1] == panel.loc["2026-10", "p"]


def test_operational_target_must_be_future_of_issue_month(panel):
    with pytest.raises(ValueError, match="after the issue month"):
        operational.CurrentEvaluator({"ZIP_90001": panel}, CONFIG,
            issue_date="2027-03-10", example_target="2027-03")
