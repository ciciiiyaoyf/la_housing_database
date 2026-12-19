"""Meaningful checks for approved macro interpolation in ZIP comparisons."""
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.forecasting import interpolation_zip as module


CONFIG = {"M3": {"family":"M3", "variables":["p","ci","cu"]}}


def test_postgap_schedule_requires_anchor_and_realized_target():
    assert list(map(str,module.postgap_origins("2026-10",3))) == [
        "2025-11","2025-12","2026-01","2026-02","2026-03","2026-04","2026-05","2026-06","2026-07"]
    assert len(module.postgap_origins("2026-10",6)) == 6
    assert module.postgap_origins("2026-10",12) == []
    assert list(map(str, module.postgap_origins("2026-11", 12))) == ["2025-11"]
    assert module.postgap_origins("2025-12",3) == []


def test_postgap_description_uses_actual_twelve_month_comparisons_and_target_limit():
    metrics = pd.DataFrame({"horizon": [3, 12, 12], "paired_origins": [5, 0, 0]})
    assert "0 matched 12-month pairs" in module.postgap_description(metrics, "2026-10")
    metrics.loc[1, "paired_origins"] = 1
    description = module.postgap_description(metrics, pd.Period("2026-11", "M"))
    assert "through 2026-11" in description
    assert "1 matched 12-month pair " in description


def synthetic_panel():
    rng=np.random.default_rng(953)
    months=pd.period_range("2015-01","2026-12",freq="M")
    n=len(months)
    return pd.DataFrame({"p":400000*np.exp(np.cumsum(rng.normal(.1,.8,n))/100),
                         "ci":5000*np.exp(np.cumsum(rng.normal(.1,2,n))/100),
                         "cu":5+np.cumsum(rng.normal(0,.1,n))},index=months)


def candidate():
    return SimpleNamespace(spec_id="M3",estimator="BVAR",outcome="p",train_start="2015-01")


def test_fixed_origin_forecast_never_reads_values_after_origin():
    panel=synthetic_panel()
    original=module.forecast_at(panel,candidate(),"2025-11",6,CONFIG)
    assert original["status"] == "fitted"
    future=panel.copy()
    future.loc["2025-12":,:]*=100
    repeated=module.forecast_at(future,candidate(),"2025-11",6,CONFIG)
    np.testing.assert_array_equal(original["predictions"],repeated["predictions"])
    with pytest.raises(ValueError,match="November anchor"):
        module.forecast_at(panel,candidate(),"2025-10",6,CONFIG)


def test_other_calendar_gap_is_not_bypassed_after_approved_fill():
    panel=synthetic_panel()
    panel.loc["2025-09","cu"]=np.nan
    result=module.forecast_at(panel,candidate(),"2025-11",3,CONFIG)
    assert result["status"] == "failed"
    assert "2025-09:cu" in result["reason"]
    assert result["predictions"] is None


def requested(horizon=3):
    return pd.DataFrame([dict(geo_id="ZIP_00123",outcome="p",horizon=horizon,source_spec_id="M3")])


def paired_rows():
    rows=[]
    for origin,target,actual,prediction,fallback,stable in [
        ("2025-11","2026-02",100.,120.,110.,False),
        ("2025-12","2026-03",100.,100.,110.,True),
    ]:
        for variant,pred,is_stable in [("interpolated_original",prediction,stable),("unimputed_fallback",fallback,True)]:
            rows.append(dict(geo_id="ZIP_00123",outcome="p",selection_horizon=3,variant=variant,
                             origin=origin,target_month=target,actual=actual,predicted=pred,stable=is_stable))
    return pd.DataFrame(rows)


def test_matched_metrics_keep_unstable_errors_and_report_stability():
    result=module.paired_metrics(paired_rows(),requested()).iloc[0]
    assert result.paired_origins == result.expected_origins == 2
    assert result.imputed_rmse == pytest.approx(np.sqrt(200))
    assert result.fallback_rmse == 10
    assert not result.imputed_beats_fallback
    assert not result.imputed_stable_all
    assert result.imputed_stable_origins == 1
    assert result.comparison_status == "complete_matched_origins"


def test_postgap_rent_review_summarizes_only_the_origins_in_the_cell():
    rows = paired_rows().assign(outcome="r")
    rows["rent_join_review_flag"] = rows.origin.eq("2025-12")
    targets = requested().assign(outcome="r")
    assert module.paired_metrics(rows, targets).iloc[0].rent_join_review_flag
    assert not module.paired_metrics(rows.iloc[:2], targets).iloc[0].rent_join_review_flag
    assert not module.paired_metrics(rows, targets.assign(horizon=6)).iloc[0].rent_join_review_flag
    assert not module.paired_metrics(pd.DataFrame(), targets).iloc[0].rent_join_review_flag


def test_missing_pair_is_explicit_and_twelve_month_result_stays_pending():
    rows=paired_rows()
    rows.loc[(rows.origin=="2025-12") & rows.variant.eq("unimputed_fallback"),"predicted"]=np.nan
    result=module.paired_metrics(rows,requested()).iloc[0]
    assert result.paired_origins == 1 and result.expected_origins == 2
    assert result.comparison_status == "partial_matched_origins"
    pending=module.paired_metrics(pd.DataFrame(),requested(12)).iloc[0]
    assert pending.paired_origins == 0
    assert pending.comparison_status == "no_realized_postgap_targets"


def test_comparison_rejects_mismatched_actuals_and_duplicate_predictions():
    rows=paired_rows()
    rows.loc[0,"actual"]=99.
    with pytest.raises(ValueError,match="Unmatched"):
        module.paired_metrics(rows,requested())
    rows=paired_rows()
    with pytest.raises(ValueError,match="Duplicate"):
        module.paired_metrics(pd.concat([rows,rows.iloc[:1]],ignore_index=True),requested())


def test_flat_export_preserves_zip_identifier_and_calendar():
    panel=synthetic_panel()
    exported=module._flat({"ZIP_00123":panel})
    assert exported.geo_id.eq("ZIP_00123").all()
    assert exported.geo_level.eq("zip").all()
    assert exported.month.tolist()==panel.index.astype(str).tolist()
    np.testing.assert_array_equal(exported.p,panel.p)
