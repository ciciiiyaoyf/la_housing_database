"""Evidence summaries for fresh long-versus-recent forecast comparisons.

Only validation scores and current feasibility select a policy. Later results
remain explicitly retrospective, including every observed instability.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .recent_windows import CANDIDATE_KEYS, CHOICE_KEYS, choose_current, rank_validation


COUNTIES = {"06001":"Alameda", "06037":"Los Angeles", "06059":"Orange", "06065":"Riverside",
            "06067":"Sacramento", "06071":"San Bernardino", "06073":"San Diego", "06085":"Santa Clara"}
TARGETS = {"p":"Home value", "r":"Rent", "i":"Inventory", "s":"Homes sold"}


def _records(frame):
    return json.loads(frame.to_json(orient="records"))


def _json(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False)+"\n", encoding="utf-8")


def _primary(scores):
    return scores.loc[scores.primary_outcome_cohort.eq(True)].copy()


def _current_status(forecasts):
    current = forecasts.loc[forecasts.phase.eq("current")].copy()
    current["available"] = np.isfinite(current.predicted)
    fields = CANDIDATE_KEYS + ["available", "stable", "predicted", "origin", "train_start", "train_end",
                               "target_month", "level_months", "response_rows", "spectral_radius", "imputed_training_cells"]
    fields = [x for x in fields if x in current]
    if current.duplicated(CANDIDATE_KEYS).any():
        raise ValueError("Repeated current candidate; do not silently choose a forecast date")
    return current[fields]


def select_policy(scores, current, *, only_bvar=False, only_full=False):
    """Select from validation, then attach later evidence without reranking."""
    validation = scores.loc[scores.phase.eq("validation")].copy()
    if only_bvar:
        validation = validation.loc[validation.estimator.eq("BVAR")]
    if only_full:
        validation = validation.loc[validation.window_id.eq("full")]
    ranked = rank_validation(validation)
    chosen = choose_current(ranked, current)
    if chosen.empty:
        return chosen
    score_fields = set(scores.columns)-set(CANDIDATE_KEYS)-{"family"}
    chosen = chosen.rename(columns={c:"validation_"+c for c in score_fields if c in chosen and not c.startswith("validation_")})
    assessment = scores.loc[scores.phase.eq("assessment")].drop(columns="family")
    assessment = assessment.rename(columns={c:"assessment_"+c for c in assessment if c not in CANDIDATE_KEYS})
    chosen = chosen.merge(assessment, on=CANDIDATE_KEYS, how="left", validate="one_to_one")
    # An absent assessment has zero scored forecasts; this is a count, never
    # an imputation of a housing observation or forecast error.
    chosen.loc[chosen.assessment_n.isna(), "assessment_n"] = 0
    chosen["assessment_n"] = chosen.assessment_n.astype(int)
    chosen["assessment_complete_origin_cohort"] = chosen.assessment_complete_origin_cohort.fillna(False).astype(bool)
    chosen["assessment_stable_all"] = chosen.assessment_stable_all.fillna(False).astype(bool)
    chosen["assessment_used_for_selection"] = False
    chosen["selection_basis"] = "Lowest complete stable validation RMSE, then stable available current fit; no later-error selection"
    chosen["target"] = chosen.outcome.map(TARGETS)
    chosen["geography_name"] = chosen.geo_id.map(lambda x: COUNTIES.get(x.replace("COUNTY_", ""), x.replace("ZIP_", "")))
    return chosen.sort_values(CHOICE_KEYS).reset_index(drop=True)


def stable_later_diagnostic(scores, only_bvar=True):
    later = _primary(scores.loc[scores.phase.eq("assessment")])
    if only_bvar:
        later = later.loc[later.estimator.eq("BVAR")].copy()
    later = later.loc[later.complete_origin_cohort & later.stable_all & np.isfinite(later.rmse)].copy()
    later["_window_order"] = later.window_id.map({"full":0, "rolling60":1, "rolling48":2})
    later["_complexity"] = later.estimator.map({"NAIVE":0, "AR3":1, "BVAR":2}).fillna(3)
    later = later.sort_values(CHOICE_KEYS+["rmse", "mae", "_complexity", "_window_order", "spec_id"], kind="stable")
    later = later.groupby(CHOICE_KEYS, as_index=False, sort=False).head(1).drop(columns=["_window_order","_complexity"])
    later["used_for_selection"] = False
    later["interpretation"] = "Lowest assessment RMSE among complete stable "+("BVAR histories" if only_bvar else "BVAR/AR3/no-change histories")+"; hindsight diagnostic only"
    return later


def paired_window_comparisons(scores):
    """Compare a fixed family/target/origin schedule under different histories."""
    keys = [x for x in CANDIDATE_KEYS if x != "window_id"]+["phase"]
    primary = _primary(scores)
    full = primary.loc[primary.window_id.eq("full")].copy()
    recent = primary.loc[primary.window_id.ne("full")].copy()
    pairs = recent.merge(full, on=keys, how="inner", suffixes=("_recent", "_full"), validate="many_to_one")
    pairs = pairs.loc[pairs.complete_origin_cohort_recent & pairs.complete_origin_cohort_full
                      & pairs.origins_recent.eq(pairs.origins_full)].copy()
    for metric in ("rmse", "mae"):
        pairs[metric+"_improvement_pct"] = np.where(pairs[metric+"_full"].ne(0),
            100*(1-pairs[metric+"_recent"]/pairs[metric+"_full"]), np.nan)
    pairs["both_stable"] = pairs.stable_all_recent & pairs.stable_all_full
    pairs["recent_rmse_lower"] = pairs.rmse_recent < pairs.rmse_full
    pairs["recent_mae_lower"] = pairs.mae_recent < pairs.mae_full
    pairs["assessment_used_for_selection"] = False
    # Summary validation/later columns must describe exactly the same locations.
    common_keys=["geo_level","outcome","horizon","family_recent","window_id_recent","estimator"]
    common_parts=[]
    for _, group in pairs.groupby(common_keys,sort=True):
        common=set(group.loc[group.phase.eq("validation"),"geo_id"]) & set(group.loc[group.phase.eq("assessment"),"geo_id"])
        common_parts.append(group.loc[group.geo_id.isin(common)])
    common_pairs=pd.concat(common_parts,ignore_index=True) if common_parts else pairs.iloc[:0]
    summaries = []
    for key, g in common_pairs.groupby(common_keys+["phase"], sort=True):
        r = dict(zip(["geo_level","outcome","horizon","family","window_id","estimator","phase"], key))
        r.update(locations=len(g), geography_ids="|".join(sorted(g.geo_id)),
                 recent_rmse_wins=int(g.recent_rmse_lower.sum()), recent_mae_wins=int(g.recent_mae_lower.sum()),
                 both_stable_locations=int(g.both_stable.sum()), full_stable_locations=int(g.stable_all_full.sum()),
                 recent_stable_locations=int(g.stable_all_recent.sum()),
                 median_rmse_improvement_pct=float(g.rmse_improvement_pct.median()),
                 median_mae_improvement_pct=float(g.mae_improvement_pct.median()))
        for period in ("recent", "full"):
            for metric in ("rmse", "mae"):
                r[period+"_median_"+metric] = float(g[metric+"_"+period].median())
        summaries.append(r)
    return pairs, pd.DataFrame(summaries)


def selected_vs_full(selected, full):
    """Compare selected procedures on the intersection of available locations."""
    usable = selected.loc[selected.current_usable].copy()
    old = full.loc[full.current_usable].copy()
    pairs = usable.merge(old, on=CHOICE_KEYS, how="inner", suffixes=("_selected","_full"), validate="one_to_one")
    pairs["same_selected_policy"] = (pairs.spec_id_selected.eq(pairs.spec_id_full)
                                     & pairs.window_id_selected.eq(pairs.window_id_full)
                                     & pairs.estimator_selected.eq(pairs.estimator_full))
    rows = []
    for key, g in pairs.groupby(["geo_level","outcome","horizon"], sort=True):
        row = dict(zip(["geo_level","outcome","horizon"], key))
        row.update(locations=len(g), same_policy_locations=int(g.same_selected_policy.sum()),
                   geography_ids="|".join(sorted(g.geo_id)))
        matched=g.copy()
        for phase in ("validation","assessment"):
            matched=matched.loc[matched[phase+"_complete_origin_cohort_selected"] & matched[phase+"_complete_origin_cohort_full"]
                                & matched[phase+"_origins_selected"].eq(matched[phase+"_origins_full"])]
        row["paired_metric_locations"]=len(matched)
        row["paired_metric_geography_ids"]="|".join(sorted(matched.geo_id))
        for phase in ("validation","assessment"):
            row[phase+"_matched_locations"] = len(matched)
            row[phase+"_selected_rmse_wins"] = int((matched[phase+"_rmse_selected"] < matched[phase+"_rmse_full"]).sum())
            for policy in ("selected", "full"):
                row[phase+"_"+policy+"_stable_locations"] = int(matched[phase+"_stable_all_"+policy].sum())
                for metric in ("rmse","mae"):
                    row[phase+"_"+policy+"_median_"+metric] = float(matched[phase+"_"+metric+"_"+policy].median()) if len(matched) else None
        rows.append(row)
    return pairs, pd.DataFrame(rows)


def matched_family_summary(scores, selected):
    """Hold geography identities fixed across all family/window candidates.

    County M8 has LA-only coverage and is therefore placed in its own LA table.
    Finite unstable scores remain visible with explicit stable counts.
    """
    bvar = _primary(scores.loc[scores.estimator.eq("BVAR")])
    rows = []
    for level in ("county", "zip"):
        for outcome in ("p","r","i","s"):
            for horizon in (3,6,12):
                group = bvar.loc[bvar.geo_level.eq(level)&bvar.outcome.eq(outcome)&bvar.horizon.eq(horizon)]
                if group.empty:
                    continue
                scopes = [("Common county cohort" if level=="county" else "Common selected ZIP cohort", group.loc[group.family.ne("M8")] if level=="county" else group)]
                if level == "county":
                    scopes.append(("Los Angeles only", group.loc[group.geo_id.eq("COUNTY_06037")]))
                universe = set(selected.loc[selected.geo_level.eq(level)&selected.outcome.eq(outcome)&selected.horizon.eq(horizon)&selected.current_usable,"geo_id"])
                for scope, sub in scopes:
                    if sub.empty:
                        continue
                    combos = sub[["family","window_id"]].drop_duplicates().itertuples(index=False,name=None)
                    combos = list(combos)
                    common = universe.copy()
                    for family, window in combos:
                        for phase in ("validation","assessment"):
                            valid = sub.loc[sub.family.eq(family)&sub.window_id.eq(window)&sub.phase.eq(phase)&sub.complete_origin_cohort]
                            common &= set(valid.geo_id)
                    for family, window in combos:
                        record = dict(scope=scope,geo_level=level,outcome=outcome,horizon=horizon,family=family,window_id=window,
                                      locations=len(common), geography_ids="|".join(sorted(common)),
                                      all_comparison_families="|".join(sorted(sub.family.unique())))
                        for phase in ("validation","assessment"):
                            cell = sub.loc[sub.family.eq(family)&sub.window_id.eq(window)&sub.phase.eq(phase)&sub.geo_id.isin(common)]
                            if cell.geo_id.duplicated().any():
                                raise ValueError("More than one primary family/window row in matched summary")
                            record[phase+"_stable_locations"] = int(cell.stable_all.sum())
                            record[phase+"_errors_per_location"] = int(cell.n.iloc[0]) if len(cell) else None
                            for metric in ("rmse","mae"):
                                record[phase+"_median_"+metric] = float(cell[metric].median()) if len(cell) else None
                        rows.append(record)
    return pd.DataFrame(rows)


def target_overview(selected, best_family, later, later_overall=None):
    rows = []
    for key, g in selected.groupby(["geo_level","outcome","horizon"], sort=True):
        r = dict(zip(["geo_level","outcome","horizon"], key))
        r["target"] = TARGETS[r["outcome"]]
        available = g.loc[g.current_usable]
        r.update(locations=len(g), current_available_locations=len(available),
                 chosen_family_counts=json.dumps(available.family.value_counts().sort_index().to_dict(),sort_keys=True),
                 chosen_window_counts=json.dumps(available.window_id.value_counts().sort_index().to_dict(),sort_keys=True),
                 validation_fallback_locations=int(available.validation_fallback_used.sum()),
                 current_training_start_min=available.current_train_start.min(), current_training_start_max=available.current_train_start.max(),
                 current_training_end_min=available.current_train_end.min(), current_training_end_max=available.current_train_end.max())
        matched=available.loc[available.validation_complete_origin_cohort & available.assessment_complete_origin_cohort]
        r["paired_metric_locations"]=len(matched)
        r["paired_metric_geography_ids"]="|".join(sorted(matched.geo_id))
        for phase in ("validation","assessment"):
            r[phase+"_available_complete_locations"]=int(available[phase+"_complete_origin_cohort"].sum())
            r[phase+"_complete_locations"] = len(matched)
            r[phase+"_stable_locations"] = int(matched[phase+"_stable_all"].sum())
            for metric in ("rmse","mae"):
                r[phase+"_median_"+metric] = float(matched[phase+"_"+metric].median()) if len(matched) else None
        diagnostic_frames=[("best_family",best_family),("later_stable_family",later)]
        if later_overall is not None:
            diagnostic_frames.append(("later_stable_overall",later_overall))
        for label, frame in diagnostic_frames:
            sub=frame.loc[frame.geo_level.eq(r["geo_level"])&frame.outcome.eq(r["outcome"])&frame.horizon.eq(r["horizon"])
                          &frame.geo_id.isin(available.geo_id)]
            if "current_usable" in sub:
                sub=sub.loc[sub.current_usable]
            r[label+"_counts"] = json.dumps(sub.family.value_counts().sort_index().to_dict(),sort_keys=True)
            r[label+"_window_counts"] = json.dumps(sub.window_id.value_counts().sort_index().to_dict(),sort_keys=True)
            if len(sub)>len(available):
                raise ValueError("A reported winner count exceeds the common selected location cohort")
        rows.append(r)
    return pd.DataFrame(rows)


def build_summary(output: Path, config: dict):
    output = Path(output)
    destination = output/"summary"
    destination.mkdir(parents=True,exist_ok=True)
    scores = pd.concat([pd.read_csv(output/level/"scores.csv") for level in ("county","zip")], ignore_index=True)
    current_rows = []
    for level in ("county","zip"):
        for chunk in pd.read_csv(output/level/"forecasts.csv",chunksize=100000):
            current_rows.append(chunk.loc[chunk.phase.eq("current")])
    forecasts = pd.concat(current_rows,ignore_index=True)
    current = _current_status(forecasts)
    selected = select_policy(scores,current)
    families = select_policy(scores,current,only_bvar=True)
    full = select_policy(scores,current,only_full=True)
    later = stable_later_diagnostic(scores)
    later_overall = stable_later_diagnostic(scores,only_bvar=False)
    pairs, window_summary = paired_window_comparisons(scores)
    policy_pairs, policy_summary = selected_vs_full(selected,full)
    matched = matched_family_summary(scores,selected)
    overview = target_overview(selected,families,later,later_overall)
    cases = scores[CHOICE_KEYS].drop_duplicates()
    coverage = cases.merge(selected[CHOICE_KEYS+["current_usable"]],on=CHOICE_KEYS,how="left",validate="one_to_one")
    coverage["has_validation_eligible_candidate"] = coverage.current_usable.notna()
    coverage["current_usable"] = coverage.current_usable.fillna(False).astype(bool)
    data = {
        "selected_current":selected,"best_family_current":families,"selected_full_window":full,
        "later_stable_family_diagnostic":later,"later_stable_overall_diagnostic":later_overall,
        "same_family_window_comparisons":pairs,
        "same_family_window_summary":window_summary,"matched_selected_vs_full":policy_pairs,
        "selected_vs_full_summary":policy_summary,"matched_family_summary":matched,
        "target_overview":overview,"selection_coverage":coverage,
        "county_selected_overview":selected.loc[selected.geo_level.eq("county")],
    }
    for name, frame in data.items():
        frame.to_csv(destination/(name+".csv"),index=False,float_format="%.17g")
    family_status=[]
    for family in ("M1","M2","M3","M4","M5","M6","M7","M8"):
        chosen=selected.loc[selected.family.eq(family)&selected.current_usable]
        family_status.append(dict(family=family,scope="Competitive county/ZIP" if family in {"M1","M2","M3","M4","M8"} else "Separate LA financing comparison" if family in {"M5","M7"} else "Coverage-audited; unestimated",
                                  selected_core_choices=len(chosen), selected_targets=chosen.outcome.value_counts().to_dict(),
                                  note={"M4":"Sales is available only in M4 among competitive BVAR families; no rent equation.",
                                        "M8":"County CPI specification only in LA; ZIP version uses explicit LA county controls.",
                                        "M5":"Fresh fit on all three windows; separate descriptive comparison, not a core candidate.",
                                        "M6":"Read current DuckDB coverage; errors unavailable if still insufficient or constant.",
                                        "M7":"Fresh modeled-debt sensitivity; later construction cutoff makes historical comparisons hindsight-only."}.get(family,"Same variables, lag and prior across the three training-window policies.")))
    finance_scores=pd.read_csv(output/"finance/scores.csv")
    finance_summary=json.loads((output/"finance/run_summary.json").read_text(encoding="utf-8"))
    finance=dict(run=finance_summary, m5_scores=_records(finance_scores.loc[finance_scores.family.eq("M5")&finance_scores.estimator.eq("BVAR")]),
                 m7_scores=_records(finance_scores.loc[finance_scores.family.eq("M7")&finance_scores.estimator.eq("BVAR")&finance_scores.window_id.eq("full")]))
    _json(destination/"finance_summary.json",finance)
    summary=dict(as_of=config["as_of"], selection_rule=config["selection"], validation_origins=config["validation_origins"],
                 assessment_origins=config["assessment_origins"], windows=config["windows"],
                 selected_choices=len(selected),available_choices=int(selected.current_usable.sum()),
                 best_family_choices=len(families),target_overview=_records(overview),
                 selected_vs_full=_records(policy_summary),family_status=family_status,
                 limitations=["Later scores are previously examined revised-history assessments, not untouched future tests.",
                              "A shorter window is selected only by validation and current feasibility, never later errors.",
                              "Each geography aggregate is a median of location-level errors, not a pooled RMSE.",
                              "Matched-family medians hold the geography set fixed across all family/window variants; M8 county comparisons are LA-only.",
                              "Missing or unstable candidates are not given fabricated scores or silently filled inputs."],
                 source_hashes={str(path.relative_to(output)):hashlib.sha256(path.read_bytes()).hexdigest()
                                for path in [output/"county/scores.csv",output/"zip/scores.csv",output/"finance/scores.csv",output/"finance/run_summary.json"]})
    _json(destination/"summary.json",summary)
    return summary
