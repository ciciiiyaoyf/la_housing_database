"""LA ZIP operational rerun using the explicitly approved October 2025 layer.

Canonical observations and historical validation winners remain unchanged.
Post-gap scores and anchor sensitivity are diagnostic, never selection inputs.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from .final_core import benchmark, fit
from .final_operational import (CurrentEvaluator, FAMILIES, choose_available, crosses_rent_release,
                                load_live_panels, ranked_candidates, rent_release_boundaries)
from .final_zip import ALIASES, VALIDATION, sha
from .payment_bvar import iterate


GAP = pd.Period("2025-10", "M")
FIRST_POSTGAP = pd.Period("2025-11", "M")
IMPUTED_FAMILIES = {"M3", "M8"}


def dump(path, value):
    Path(path).write_text(json.dumps(value, indent=2, default=str) + "\n", encoding="utf-8")


def postgap_origins(latest_actual, horizon):
    """Only origins after the right interpolation anchor; no invented actuals."""
    end = pd.Period(latest_actual, "M") - int(horizon)
    return list(pd.period_range(FIRST_POSTGAP, end, freq="M")) if end >= FIRST_POSTGAP else []


def postgap_description(metrics, target_limit):
    pairs = int(metrics.loc[metrics.horizon.eq(12), "paired_origins"].sum())
    return (f"Origins begin in {FIRST_POSTGAP}. Only observed targets through {target_limit} are eligible. "
            f"The comparison includes {pairs} matched 12-month {'pair' if pairs == 1 else 'pairs'} across ZIPs and outcomes. "
            "Each pair compares the same origin and target using the current fixed fallback.")


def _candidate(original, spec_id, estimator):
    return SimpleNamespace(geo_id=original.geo_id, outcome=original.outcome,
                           spec_id=spec_id, estimator=estimator,
                           train_start=original.train_start)


def affected_choice(original, config):
    return original.estimator == "BVAR" and config[original.source_spec_id]["family"] in IMPUTED_FAMILIES


def overlay_panels(panels, layer, origin, *, scenario="linear"):
    from .interpolation import overlay_panel
    result, audits = {}, []
    for geo_id, panel in panels.items():
        result[geo_id], audit = overlay_panel(panel, geo_id, ALIASES, origin, layer, scenario=scenario)
        if len(audit):
            audits.append(audit)
    return result, pd.concat(audits, ignore_index=True) if audits else pd.DataFrame()


def forecast_at(panel, candidate, origin, horizon, configuration):
    """Fit at a fixed historical origin, retaining unstable errors for diagnosis."""
    origin = pd.Period(origin, "M")
    if origin < FIRST_POSTGAP:
        raise ValueError("Post-gap assessment must not use the November anchor before November 2025")
    variables = configuration[candidate.spec_id]["variables"] if candidate.estimator == "BVAR" else [candidate.outcome]
    try:
        if candidate.estimator == "BVAR":
            fitted = fit(panel, variables, candidate.train_start, origin,
                         lag=3, prior_lambda=.2, holdback=6, minimum_responses=36)
            predictions = iterate(fitted.beta, fitted.values, 3, horizon)
            column = variables.index(candidate.outcome)
            result = predictions[:, column]
            if candidate.outcome not in fitted.level_vars:
                with np.errstate(over="raise", invalid="raise"):
                    result = fitted.base[column] * np.exp(np.cumsum(result) / 100)
            radius = fitted.radius
        else:
            result, radius = benchmark(panel, candidate.outcome, candidate.train_start,
                                       origin, candidate.estimator, horizon)
        if not np.isfinite(result).all() or not np.isfinite(radius):
            raise ValueError("nonfinite_postgap_forecast")
        return dict(status="fitted", reason="", predictions=result,
                    radius=float(radius), stable=bool(radius < 1))
    except (ValueError, np.linalg.LinAlgError, FloatingPointError) as error:
        return dict(status="failed", reason=str(error), predictions=None, radius=np.nan, stable=False)


def paired_metrics(rows, requested):
    """Score only common realized origin/target pairs; instability is not filtered."""
    keys = ["geo_id", "outcome", "selection_horizon"]
    result = []
    for requested_row in requested.itertuples(index=False):
        cell = rows
        if len(rows):
            cell = rows[(rows.geo_id == requested_row.geo_id) &
                        (rows.outcome == requested_row.outcome) &
                        (rows.selection_horizon == requested_row.horizon)]
        base = dict(geo_id=requested_row.geo_id, outcome=requested_row.outcome,
                    selection_horizon=requested_row.horizon, horizon=requested_row.horizon,
                    imputed_spec_id=requested_row.source_spec_id, expected_origins=0,
                    paired_origins=0, comparison_status="no_realized_postgap_targets",
                    rent_join_review_flag=bool(requested_row.outcome == "r" and not cell.empty
                                              and cell.rent_join_review_flag.any()))
        if cell.empty:
            result.append(base)
            continue
        if cell.duplicated(keys + ["origin", "variant"]).any():
            raise ValueError("Duplicate post-gap prediction key")
        originals = cell[cell.variant.eq("interpolated_original")].set_index("origin")
        fallbacks = cell[cell.variant.eq("unimputed_fallback")].set_index("origin")
        base["expected_origins"] = cell.origin.nunique()
        common = originals.index.intersection(fallbacks.index)
        pairs = []
        for origin in common:
            left, right = originals.loc[origin], fallbacks.loc[origin]
            if left.target_month != right.target_month or not np.isclose(left.actual, right.actual, equal_nan=True):
                raise ValueError("Unmatched post-gap actual or target")
            if not (np.isfinite(left.predicted) and np.isfinite(right.predicted) and np.isfinite(left.actual)):
                continue
            pairs.append((origin, left, right))
        if not pairs:
            base["comparison_status"] = "no_complete_forecast_pairs"
            result.append(base)
            continue
        e1 = np.array([p[1].predicted-p[1].actual for p in pairs])
        e2 = np.array([p[2].predicted-p[2].actual for p in pairs])
        rmse1, rmse2 = float(np.sqrt(np.mean(e1**2))), float(np.sqrt(np.mean(e2**2)))
        base.update(paired_origins=len(pairs), origins="|".join(p[0] for p in pairs),
                    comparison_status="complete_matched_origins" if len(pairs) == base["expected_origins"] else "partial_matched_origins",
                    imputed_rmse=rmse1, fallback_rmse=rmse2,
                    imputed_mae=float(np.mean(abs(e1))), fallback_mae=float(np.mean(abs(e2))),
                    imputed_beats_fallback=bool(rmse1 < rmse2),
                    rmse_gain_pct=100*(1-rmse1/rmse2) if rmse2 else np.nan,
                    imputed_stable_origins=sum(p[1].stable for p in pairs),
                    fallback_stable_origins=sum(p[2].stable for p in pairs),
                    imputed_stable_all=all(p[1].stable for p in pairs),
                    fallback_stable_all=all(p[2].stable for p in pairs),
                    used_for_selection=False)
        result.append(base)
    return pd.DataFrame(result)


def _flat(panels):
    rows = []
    for geo_id, panel in panels.items():
        frame = panel.copy()
        frame.insert(0, "month", frame.index.astype(str))
        frame.insert(0, "geo_id", geo_id)
        frame.insert(0, "geo_level", "zip")
        rows.append(frame.reset_index(drop=True))
    return pd.concat(rows, ignore_index=True)


def run(database, source, output, layer=None, *, as_of="2026-12-10", example_target="2027-03"):
    """Rerun current ZIP choices; compare approved interpolation with fixed fallbacks."""
    from .interpolation import load_layer
    database, source, output = Path(database), Path(source), Path(output)
    if output.resolve() == source.resolve() or source.resolve() in output.resolve().parents:
        raise ValueError("Interpolation outputs must not overwrite the frozen source delivery")
    output.mkdir(parents=True, exist_ok=True)
    # The database layer is the source of record; callers cannot inject estimates.
    live_layer = load_layer(database)
    if layer is not None and set(layer.layer_fingerprint) != set(live_layer.layer_fingerprint):
        raise ValueError("Supplied interpolation layer differs from validated live DuckDB")
    layer = live_layer
    issue = pd.Period(as_of[:7], "M")
    target = pd.Period(example_target, "M")
    if target <= issue:
        raise ValueError("Example forecast target must be after issue month")
    configuration = json.loads((source/"config.json").read_text(encoding="utf-8"))
    if (configuration["fixed_lag"], configuration["prior_lambda"], configuration["common_holdback"]) != (3, .2, 6):
        raise ValueError("Frozen lag/prior/holdback contract changed")
    config = {row["spec_id"]: row for row in configuration["specifications"] if row["family"] in FAMILIES}
    metrics = pd.read_csv(source/"matched_metrics.csv", dtype={"geo_id":str, "train_start":str})
    frozen = pd.read_csv(source/"selected_models.csv", dtype={"geo_id":str, "train_start":str}).fillna({"current_reason":""})
    previous_folder = source.parent/"operational"
    previous = pd.read_csv(previous_folder/"operational_selected_models.csv", dtype={"geo_id":str})
    prior_forecasts = pd.read_csv(previous_folder/"current_forecasts.csv", dtype={"geo_id":str})
    keys = ["geo_id", "outcome", "selection_horizon"]
    if frozen.duplicated(["geo_id", "outcome", "horizon"]).any() or previous.duplicated(keys).any():
        raise ValueError("Duplicate frozen or original operational choice")
    prior_lookup = {tuple(getattr(r, k) for k in keys):r for r in previous.itertuples(index=False)}
    if set(prior_lookup) != set(frozen[["geo_id", "outcome", "horizon"]].itertuples(index=False, name=None)):
        raise ValueError("Prior operational map does not cover the same frozen choices")
    protected = {str(p):sha(p) for p in [source/"selected_models.csv", source/"matched_metrics.csv",
                 source/"model_panel.csv", previous_folder/"operational_selected_models.csv",
                 previous_folder/"current_forecasts.csv"]}
    panels, original_flat, provenance, reconciled = load_live_panels(database, source, sorted(frozen.geo_id.unique()), issue_date=as_of)
    rent_boundaries = rent_release_boundaries(provenance)
    linear, interpolation_audit = overlay_panels(panels, layer, issue)
    left, _ = overlay_panels(panels, layer, issue, scenario="left_anchor")
    right, _ = overlay_panels(panels, layer, issue, scenario="right_anchor")
    evaluators = {name:CurrentEvaluator(p, config, issue_date=as_of, example_target=example_target)
                  for name,p in [("linear",linear),("unimputed",panels),("left_anchor",left),("right_anchor",right)]}
    _flat(linear).to_csv(output/"model_panel.csv", index=False)
    original_flat.to_csv(output/"original_observed_model_panel.csv", index=False)
    provenance.to_csv(output/"input_values_and_provenance.csv", index=False)
    interpolation_audit.to_csv(output/"applied_interpolation_cells.csv", index=False)
    layer.to_csv(output/"source_interpolation_layer.csv", index=False)
    selected, forecasts, attempts, current_comparison, sensitivity = [], [], [], [], []
    specifications, jobs, references = {}, {}, []
    prior_lookup_points = {(r.geo_id,r.outcome,r.selection_horizon,r.target_month):r.forecast
                           for r in prior_forecasts.itertuples(index=False)}
    affected = frozen[[affected_choice(row, config) for row in frozen.itertuples(index=False)]].copy()
    for original in frozen.itertuples(index=False):
        candidates = ranked_candidates(metrics, original, config)
        chosen, result, history = choose_available(candidates, evaluators["linear"])
        for attempt in history:
            attempts.append(dict(geo_id=original.geo_id, outcome=original.outcome,
                                 selection_horizon=original.horizon, **attempt))
        prior = prior_lookup[(original.geo_id, original.outcome, original.horizon)]
        initial = history[0]
        entry = dict(geo_level="zip", geo_id=original.geo_id, outcome=original.outcome,
                     selection_horizon=original.horizon, original_source_spec_id=original.source_spec_id,
                     original_estimator=original.estimator, original_validation_rmse=original.rmse,
                     original_current_status=initial["current_status"], original_current_reason=initial["current_reason"],
                     original_current_radius=initial["current_radius"], prior_unimputed_spec_id=prior.spec_id,
                     prior_unimputed_source_spec_id=prior.source_spec_id, prior_unimputed_estimator=prior.estimator,
                     train_start=original.train_start, issue_date=as_of,
                     retrospective_used_for_selection=False, postgap_scores_used_for_selection=False,
                     interpolation_method="linear_level_midpoint_2025_10", canonical_observations_changed=False,
                     rent_join_review_flag=crosses_rent_release(
                         rent_boundaries, original, result["origin"] if chosen is not None else initial["current_origin"]
                     ),
                     operational_status="blocked_no_stable_candidate" if chosen is None else "available_stable_research_forecast")
        if chosen is not None:
            variables = result["variables"]
            spec_id = chosen.spec_id if chosen.estimator == "BVAR" else f"ZIP_{chosen.estimator}_{original.outcome}"
            origin = pd.Period(result["origin"], "M")
            used = bool(set(variables) & {"cu","c"}) and pd.Period(original.train_start,"M") <= GAP and origin >= FIRST_POSTGAP
            entry.update(spec_id=spec_id, source_spec_id=chosen.spec_id, estimator=chosen.estimator,
                         family=config[chosen.spec_id]["family"] if chosen.estimator == "BVAR" else chosen.estimator,
                         variables="|".join(variables), current_origin=str(origin), current_radius=result["radius"],
                         fallback_rank=chosen.validation_rank, fallback_applied=chosen.validation_rank > 1,
                         original_restored=chosen.validation_rank == 1 and affected_choice(original,config),
                         interpolation_used=used, validation_rmse=chosen.rmse, validation_mae=chosen.mae,
                         level_months=origin.ordinal-pd.Period(original.train_start,"M").ordinal+1,
                         response_months=origin.ordinal-pd.Period(original.train_start,"M").ordinal-6,
                         changed_from_unimputed_policy=spec_id != prior.spec_id or chosen.estimator != prior.estimator)
            specifications[spec_id] = dict(spec_id=spec_id, family=entry["family"], variables="|".join(variables),
                                          lags=3, **{"lambda":.2}, window_months=0,
                                          model_type="AR" if chosen.estimator == "AR3" else chosen.estimator)
            for horizon in sorted({original.horizon,target.ordinal-origin.ordinal}):
                value = float(result["predictions"][original.outcome][horizon-1])
                key = (original.geo_id,spec_id,str(origin),horizon,original.train_start,original.outcome)
                if key not in jobs:
                    jid=2_000_000+len(jobs)
                    jobs[key]=dict(job_id=jid,geo_level="zip",geo_id=original.geo_id,spec_id=spec_id,
                                   origin_month=str(origin),phase="current",source_phase="operational",horizon=horizon,
                                   train_start=original.train_start,outcomes=original.outcome,issue_month=str(issue),
                                   interpolation_used=used,reference_target_date=str(origin+horizon))
                    references.append(dict(job_id=jid,outcome=original.outcome,forecast=value))
                forecasts.append(dict(job_id=jobs[key]["job_id"],geo_level="zip",geo_id=original.geo_id,
                                      outcome=original.outcome,selection_horizon=original.horizon,spec_id=spec_id,
                                      estimator=chosen.estimator,origin_month=str(origin),horizon=horizon,
                                      target_month=str(origin+horizon),forecast=value,train_start=original.train_start,
                                      level_months=entry["level_months"],response_months=entry["response_months"],
                                      issue_date=as_of,radius=result["radius"],interpolation_used=used,
                                      fallback_applied=entry["fallback_applied"],fallback_rank=chosen.validation_rank,
                                      rent_join_review_flag=entry["rent_join_review_flag"],
                                      target_purpose=target.strftime("%B %Y") if origin+horizon==target else "selected horizon",
                                      information_status="Revised-history research forecast; approved October 2025 interpolation; not a real-time vintage test"))
        else:
            entry.update(spec_id="",source_spec_id="",estimator="",family="",interpolation_used=False,
                         original_restored=False,fallback_applied=False,changed_from_unimputed_policy=True)
        selected.append(entry)
        if not affected_choice(original,config):
            continue
        original_candidate = _candidate(original, original.source_spec_id, original.estimator)
        baseline_candidate = _candidate(original, prior.source_spec_id, prior.estimator)
        baseline = evaluators["unimputed"](baseline_candidate)
        if baseline["status"] != "available_stable":
            raise ValueError("Saved unimputed fallback no longer available; rerun original baseline first")
        estimates = {name:evaluators[name](original_candidate) for name in ["linear","left_anchor","right_anchor"]}
        original_origin = pd.Period(estimates["linear"]["origin"],"M")
        baseline_origin = pd.Period(baseline["origin"],"M")
        for horizon in sorted({original.horizon,target.ordinal-original_origin.ordinal}):
            target_month = original_origin+horizon
            baseline_horizon = target_month.ordinal-baseline_origin.ordinal
            fallback_value = float(baseline["predictions"][original.outcome][baseline_horizon-1]) if 0 < baseline_horizon <= len(baseline["predictions"][original.outcome]) else np.nan
            saved = prior_lookup_points.get((original.geo_id,original.outcome,original.horizon,str(target_month)))
            if saved is not None and not np.isclose(saved,fallback_value,rtol=1e-10,atol=1e-8):
                raise ValueError("Fresh unimputed fallback differs from saved forecast")
            linear_value = np.nan
            for scenario,estimate in estimates.items():
                value = float(estimate["predictions"][original.outcome][horizon-1]) if "predictions" in estimate else np.nan
                if scenario=="linear":linear_value=value
                sensitivity.append(dict(geo_id=original.geo_id,outcome=original.outcome,selection_horizon=original.horizon,
                                        spec_id=original.source_spec_id,scenario=scenario,origin_month=estimate["origin"],
                                        horizon=horizon,target_month=str(target_month),forecast=value,
                                        status=estimate["status"],radius=estimate["radius"],reason=estimate["reason"],
                                        diagnostic_only=scenario!="linear",not_an_observed_value=True))
            current_comparison.append(dict(geo_id=original.geo_id,outcome=original.outcome,selection_horizon=original.horizon,
                                           target_month=str(target_month),horizon=horizon,interpolated_spec_id=original.source_spec_id,
                                           interpolated_origin=str(original_origin),interpolated_forecast=linear_value,
                                           interpolated_status=estimates["linear"]["status"],interpolated_radius=estimates["linear"]["radius"],
                                           unimputed_fallback_spec_id=prior.spec_id,unimputed_fallback_estimator=prior.estimator,
                                           fallback_origin=str(baseline_origin),fallback_horizon=baseline_horizon,
                                           fallback_forecast=fallback_value,forecast_difference=linear_value-fallback_value,
                                           forecast_difference_pct=100*(linear_value/fallback_value-1) if fallback_value else np.nan,
                                           actual=np.nan,accuracy_known=False,used_for_selection=False))

    # New post-gap assessment: same origins, actuals and model choices within a pair.
    # The old validation/retrospective schedules end before the missing month.
    historical, historical_cache = [], {}
    current_limit = pd.Timestamp(as_of).to_period("M")-1
    for original in affected.itertuples(index=False):
        prior=prior_lookup[(original.geo_id,original.outcome,original.horizon)]
        actuals=panels[original.geo_id][original.outcome].dropna()
        actuals=actuals[actuals.index<=current_limit]
        if actuals.empty:continue
        for origin in postgap_origins(actuals.index.max(),original.horizon):
            target_month=origin+original.horizon
            actual=panels[original.geo_id].at[target_month,original.outcome] if target_month in panels[original.geo_id].index else np.nan
            for variant,candidate,panel in [
                ("interpolated_original",_candidate(original,original.source_spec_id,original.estimator),linear[original.geo_id]),
                ("unimputed_fallback",_candidate(original,prior.source_spec_id,prior.estimator),panels[original.geo_id])]:
                key=(variant,original.geo_id,candidate.spec_id,candidate.estimator,original.outcome,original.train_start,str(origin))
                if key not in historical_cache:
                    historical_cache[key]=forecast_at(panel,candidate,origin,12,config)
                result=historical_cache[key]
                predicted=float(result["predictions"][original.horizon-1]) if result["predictions"] is not None else np.nan
                historical.append(dict(geo_id=original.geo_id,outcome=original.outcome,selection_horizon=original.horizon,
                                       horizon=original.horizon,variant=variant,spec_id=candidate.spec_id,estimator=candidate.estimator,
                                       origin=str(origin),target_month=str(target_month),actual=actual,predicted=predicted,
                                       error=predicted-actual,status=result["status"],reason=result["reason"],
                                       radius=result["radius"],stable=result["stable"],train_start=original.train_start,
                                       imputation_anchor_month_not_after_origin=origin>=FIRST_POSTGAP,
                                       real_time_release_availability_verified=False,
                                       rent_join_review_flag=crosses_rent_release(rent_boundaries, original, origin),
                                       information_status="Revised-history post-gap assessment; release-vintage availability not reconstructed",
                                       used_for_selection=False))
    history_frame=pd.DataFrame(historical)
    comparison_metrics=paired_metrics(history_frame,affected)
    history_frame.to_csv(output/"postgap_forecasts.csv",index=False)
    comparison_metrics.to_csv(output/"postgap_matched_metrics.csv",index=False)
    if len(history_frame):
        history_frame[history_frame.status.ne("fitted")].to_csv(output/"postgap_failed_fits.csv",index=False)
    valid=comparison_metrics[comparison_metrics.paired_origins.gt(0)].copy()
    if len(valid):
        valid.groupby(["outcome","horizon"]).agg(
            comparison_cells=("geo_id","size"),unique_zips=("geo_id","nunique"),
            imputed_beats_fallback=("imputed_beats_fallback","sum"),
            median_rmse_gain_pct=("rmse_gain_pct","median"),
            stable_at_all_origins=("imputed_stable_all","sum")).reset_index().to_csv(output/"postgap_summary.csv",index=False)
    selected_frame=pd.DataFrame(selected)
    selected_frame.to_csv(output/"operational_selected_models.csv",index=False)
    selected_frame.rename(columns={"selection_horizon":"horizon"})[["geo_level","geo_id","outcome","horizon","spec_id"]].to_csv(output/"selected_models.csv",index=False)
    pd.DataFrame(forecasts).to_csv(output/"current_forecasts.csv",index=False,float_format="%.17g")
    pd.DataFrame(specifications.values()).to_csv(output/"model_specifications.csv",index=False)
    pd.DataFrame(jobs.values()).to_csv(output/"forecast_jobs.csv",index=False)
    pd.DataFrame(references).to_csv(output/"python_reference_forecasts.csv",index=False,float_format="%.17g")
    attempts_frame=pd.DataFrame(attempts)
    attempts_frame.to_csv(output/"candidate_attempts.csv",index=False)
    attempts_frame[attempts_frame.current_status.ne("available_stable")].to_csv(output/"current_failures.csv",index=False)
    pd.DataFrame(current_comparison).to_csv(output/"current_vs_unimputed_fallback.csv",index=False)
    sensitivity_frame=pd.DataFrame(sensitivity)
    sensitivity_frame.to_csv(output/"anchor_sensitivity_forecasts.csv",index=False)
    if len(sensitivity_frame):
        sensitivity_keys=["geo_id","outcome","selection_horizon","spec_id","target_month","horizon"]
        grouped=sensitivity_frame.groupby(sensitivity_keys)
        ranges=grouped.agg(min_forecast=("forecast","min"),max_forecast=("forecast","max"),
                           scenarios_fitted=("forecast","count"),all_scenarios_stable=("status",lambda x: x.eq("available_stable").all())).reset_index()
        linear_points=sensitivity_frame[sensitivity_frame.scenario.eq("linear")][sensitivity_keys+["forecast"]]
        ranges=ranges.merge(linear_points,on=sensitivity_keys,validate="one_to_one")
        ranges["anchor_range_pct"]=100*(ranges.max_forecast-ranges.min_forecast)/ranges.forecast
        ranges.to_csv(output/"anchor_sensitivity_summary.csv",index=False)
    pd.read_csv(source/"variable_contract.csv").to_csv(output/"variable_contract.csv",index=False)
    # Explicitly rerun every validation-eligible M3/M8 system, even if it is not the winner.
    eligible=metrics[(metrics.phase=="validation") & metrics.estimator.eq("BVAR") & metrics.n.eq(5)
                     & metrics.stable_all & metrics.origins.eq("|".join(VALIDATION))]
    reruns=[]
    for row in eligible.drop_duplicates(["geo_id","spec_id","outcome","train_start"]).itertuples(index=False):
        if row.geo_id not in linear or config[row.spec_id]["family"] not in IMPUTED_FAMILIES:continue
        result=evaluators["linear"](row)
        reruns.append(dict(geo_id=row.geo_id,spec_id=row.spec_id,outcome=row.outcome,train_start=row.train_start,
                           current_origin=result["origin"],status=result["status"],reason=result["reason"],radius=result["radius"]))
    pd.DataFrame(reruns).to_csv(output/"all_eligible_m3_m8_current_fits.csv",index=False)
    if any(sha(Path(path))!=value for path,value in protected.items()):
        raise ValueError("Frozen source delivery changed during interpolation run")
    available=selected_frame.operational_status.eq("available_stable_research_forecast")
    summary=dict(as_of=as_of,selected_cells=len(frozen),affected_original_m3_m8_choices=len(affected),
                 available_cells=int(available.sum()),blocked_cells=int((~available).sum()),
                 original_m3_m8_restored=int(selected_frame.original_restored.sum()),
                 original_m3_m8_still_unstable=int(selected_frame.original_current_status.eq("unstable_current_fit").sum()),
                 adopted_interpolation_cells=int(selected_frame.interpolation_used.sum()),
                 changed_from_unimputed_policy=int(selected_frame.changed_from_unimputed_policy.sum()),
                 fallback_cells=int(selected_frame.fallback_applied.sum()),
                 operational_estimator_counts=selected_frame.loc[available,"estimator"].value_counts().to_dict(),
                 current_forecast_rows=len(forecasts),native_jobs=len(jobs),
                 all_eligible_m3_m8_systems_rerun=len(reruns),input_cells_reconciled=reconciled,
                 postgap_forecast_rows=len(history_frame),postgap_pairs=int(comparison_metrics.paired_origins.sum()),
                 postgap_h12_cells_pending=int(((comparison_metrics.horizon==12)&comparison_metrics.paired_origins.eq(0)).sum()),
                 postgap_not_used_for_selection=True,frozen_validation_choices_unchanged=True,
                 original_canonical_data_changed=False,native_stata_executed=False,
                 imputation_uncertainty_in_prediction_intervals=False,
                 method_adopted="Approved October 2025 midpoint inputs used only by finite stable validation-ranked current models; unstable models retain fallback",
                 original_file_checksums=protected)
    dump(output/"summary.json",summary)
    dump(output/"method_and_assumptions.json",dict(
        method="One-month arithmetic midpoint on original unemployment percentage levels and CPI index levels; CPI differenced only afterward",
        scope="LA ZIP targets with explicitly shared LA County unemployment and LA metro CPI; no ZIP housing interpolation",
        historical_safety="Anchor month November 2025 must be on/before estimation origin; assessment is revised-history, not historical release-vintage simulation",
        current_policy="Original validation rank, then first finite stable currently estimable candidate; post-gap scores and sensitivity do not choose models",
        sensitivity="Left/right anchor constants are separate diagnostics, not accepted data or estimated uncertainty intervals",
        postgap=postgap_description(comparison_metrics, current_limit),
        original_data="Canonical facts, original model outputs and frozen validation map are unchanged",
        stability="spectral radius < 1; passing stability is not evidence of forecast accuracy",
        assumptions="Smooth change over missing month; does not reconstruct shutdown or seasonal effects; generated predictions condition on filled values",
        native_stata="Current jobs estimate from separately exported approved-interpolation levels; no Stata runtime executed"))
    return summary
