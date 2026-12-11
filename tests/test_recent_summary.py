"""Ensure report summaries preserve selection/evaluation separation."""
import numpy as np
import pandas as pd

from src.forecasting.recent_summary import (
    _current_status, matched_family_summary, paired_window_comparisons,
    select_policy, selected_vs_full, stable_later_diagnostic, target_overview,
)
from src.forecasting.recent_windows import aggregate_scores


CONFIG = {"validation_origins":["2023-01","2023-04"], "assessment_origins":["2025-03","2025-06"]}


def records(geos=("COUNTY_06037",), families=("M1",)):
    rows=[]
    for geo in geos:
        for family in families:
            for window in ("full","rolling48"):
                for phase, origins in [*[(p,CONFIG[p+"_origins"]) for p in ("validation","assessment")],("current",["2026-10"])]:
                    for origin in origins:
                        # Full wins validation; rolling wins later by design.
                        error = (1 if window=="full" else 3) if phase=="validation" else (10 if window=="full" else 2)
                        rows.append(dict(geo_level="county",geo_id=geo,cohort="price_only",family=family,
                                         spec_id="county_"+family,window_id=window,estimator="BVAR",outcome="p",horizon=3,
                                         phase=phase,origin=origin,train_start="2015-01" if window=="full" else str(pd.Period(origin,"M")-47),
                                         train_end=origin,predicted=100+error,actual=100 if phase!="current" else np.nan,
                                         stable=True,variables="p|i",window_months=np.nan if window=="full" else 48,
                                         origin_value=100,target_month=str(pd.Period(origin,"M")+3),level_months=48,response_rows=41))
    return pd.DataFrame(rows)


def test_later_winner_does_not_replace_validation_selection():
    frame=records()
    scores=aggregate_scores(frame,CONFIG)
    chosen=select_policy(scores,_current_status(frame))
    assert chosen.iloc[0].window_id=="full"
    assert chosen.iloc[0].validation_rmse==1
    assert chosen.iloc[0].assessment_rmse==10
    assert not chosen.iloc[0].assessment_used_for_selection
    diagnostic=stable_later_diagnostic(scores)
    assert diagnostic.iloc[0].window_id=="rolling48"
    assert not diagnostic.iloc[0].used_for_selection


def test_current_instability_can_trigger_validation_fallback_only():
    frame=records()
    frame.loc[frame.phase.eq("current")&frame.window_id.eq("full"),"stable"]=False
    scores=aggregate_scores(frame,CONFIG)
    selected=select_policy(scores,_current_status(frame))
    assert selected.iloc[0].window_id=="rolling48"
    assert selected.iloc[0].validation_rank==2
    assert selected.iloc[0].validation_fallback_used
    full=select_policy(scores,_current_status(frame),only_full=True)
    assert not full.iloc[0].current_usable


def test_matched_family_medians_exclude_incomplete_common_geography():
    frame=records(("COUNTY_06037","COUNTY_06059"),("M1","M3"))
    # Orange lacks one assessment error for a competing family/window.
    frame=frame.loc[~(frame.geo_id.eq("COUNTY_06059")&frame.family.eq("M3")&frame.window_id.eq("rolling48")
                      &frame.phase.eq("assessment")&frame.origin.eq("2025-06"))]
    scores=aggregate_scores(frame,CONFIG)
    selected=select_policy(scores,_current_status(frame))
    matched=matched_family_summary(scores,selected)
    common=matched.loc[matched.scope.eq("Common county cohort")]
    assert len(common)==4
    assert common.locations.eq(1).all()
    assert common.geography_ids.eq("COUNTY_06037").all()


def test_recent_comparison_keeps_fixed_family_and_explicit_stability():
    frame=records()
    frame.loc[frame.phase.eq("assessment")&frame.window_id.eq("rolling48"),"stable"]=False
    scores=aggregate_scores(frame,CONFIG)
    pairs, summary=paired_window_comparisons(scores)
    assert len(pairs)==2
    validation=pairs.loc[pairs.phase.eq("validation")].iloc[0]
    later=pairs.loc[pairs.phase.eq("assessment")].iloc[0]
    assert validation.rmse_improvement_pct==-200
    assert later.rmse_improvement_pct==80
    assert not later.both_stable
    selected=select_policy(scores,_current_status(frame))
    full=select_policy(scores,_current_status(frame),only_full=True)
    policy_pairs, policies=selected_vs_full(selected,full)
    assert policy_pairs.same_selected_policy.all()
    assert policies.iloc[0].assessment_selected_median_rmse==10


def test_overview_excludes_unselected_geographies_and_pairs_period_medians():
    frame=records(("COUNTY_06037","COUNTY_06059"))
    scores=aggregate_scores(frame,CONFIG)
    selected=select_policy(scores,_current_status(frame))
    families=select_policy(scores,_current_status(frame),only_bvar=True)
    later=stable_later_diagnostic(scores)
    # An excluded geography may still have a later fitted model; it is not a
    # member of the report's selected cohort and cannot increase its win count.
    extra=later.iloc[[0]].copy()
    extra["geo_id"]="COUNTY_06085"
    later=pd.concat([later,extra],ignore_index=True)
    selected.loc[selected.geo_id.eq("COUNTY_06059"),"assessment_complete_origin_cohort"]=False
    selected.loc[selected.geo_id.eq("COUNTY_06059"),"validation_rmse"]=1000
    summary=target_overview(selected,families,later).iloc[0]
    assert summary.paired_metric_locations==1
    assert summary.validation_median_rmse==1
    assert summary.assessment_median_rmse==10
    assert summary.later_stable_family_counts=='{"M1": 2}'


def test_later_overall_can_favor_benchmark_without_changing_validation_choice():
    frame=records()
    benchmark=frame.loc[frame.window_id.eq("full")].copy()
    benchmark["family"]="NAIVE"
    benchmark["spec_id"]="county_NAIVE_p"
    benchmark["estimator"]="NAIVE"
    benchmark["predicted"]=benchmark.predicted.astype(float)
    benchmark.loc[benchmark.phase.eq("validation"),"predicted"]=109
    benchmark.loc[benchmark.phase.eq("assessment"),"predicted"]=100.5
    frame=pd.concat([frame,benchmark],ignore_index=True)
    scores=aggregate_scores(frame,CONFIG)
    chosen=select_policy(scores,_current_status(frame))
    family=stable_later_diagnostic(scores)
    overall=stable_later_diagnostic(scores,only_bvar=False)
    assert chosen.iloc[0].family=="M1"
    assert chosen.iloc[0].window_id=="full"
    assert family.iloc[0].family=="M1"
    assert overall.iloc[0].family=="NAIVE"
    assert not overall.iloc[0].used_for_selection
    overview=target_overview(chosen,chosen,family,overall).iloc[0]
    assert overview.later_stable_overall_counts=='{"NAIVE": 1}'
