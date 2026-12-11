"""Export numeric comparisons of fixed models/windows on a shared cohort.

Reads saved fresh-run evidence only. It neither refits models nor opens DuckDB.
Validation selects the primary pair; later errors provide a separate hindsight
diagnostic. Current usability establishes the shared report cohort but does not
screen individual fixed model/window candidates after that cohort is fixed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .recent_summary import _current_status, select_policy
from .recent_windows import CANDIDATE_KEYS


WINDOWS = ("full", "rolling60", "rolling48")
GROUP = ["geo_level", "outcome", "horizon"]
PAIR = ["family", "window_id", "estimator"]


def window_display(family: str, window: str) -> str:
    """The no-change forecast has no fitted training-window parameter."""
    if family == "NAIVE":
        return "Not applicable (all windows tie)"
    return {"full": "Full history", "rolling60": "5 years", "rolling48": "4 years"}[window]


def _rank(frame: pd.DataFrame, phase: str) -> pd.DataFrame:
    ranked = frame.copy()
    ranked["_simplicity"] = ranked.estimator.map({"NAIVE": 0, "AR3": 1, "BVAR": 2})
    ranked["_window_order"] = ranked.window_id.map(dict(zip(WINDOWS, range(3))))
    if ranked[["_simplicity", "_window_order"]].isna().any().any():
        raise ValueError("Unknown estimator or window in joint comparison")
    return ranked.sort_values(
        [phase+"_rmse", phase+"_mae", "_simplicity", "_window_order", "family"], kind="stable"
    )


def build_joint_review(scores: pd.DataFrame, current_forecasts: pd.DataFrame):
    """Return candidate, winner and cohort frames from saved score evidence.

    Location cohorts are the intersection of currently usable, complete
    within-window policies across all three windows and both scoring phases.
    Each fixed candidate must cover that entire cohort on identical origins.
    Validation stability is an eligibility gate; later stability never changes
    validation selection. Later-best diagnostics require stable later fits.
    """
    scores = scores.copy()
    if scores.duplicated(CANDIDATE_KEYS+["phase"]).any():
        raise ValueError("Duplicate saved candidate/phase score")
    scores = scores.loc[scores.primary_outcome_cohort.eq(True) & scores.window_id.isin(WINDOWS)]
    current = _current_status(current_forecasts)
    policies = pd.concat(
        [select_policy(scores.loc[scores.window_id.eq(w)], current) for w in WINDOWS], ignore_index=True
    )
    if policies.empty:
        raise ValueError("No validation-eligible policies for the joint review")
    policies = policies.loc[
        policies.current_usable & policies.validation_complete_origin_cohort
        & policies.assessment_complete_origin_cohort
    ]
    validation = scores.loc[scores.phase.eq("validation")]
    later = scores.loc[scores.phase.eq("assessment")]
    joined = validation.merge(later, on=CANDIDATE_KEYS, how="left", suffixes=("_v", "_a"), validate="one_to_one")
    joined = joined.merge(
        current[CANDIDATE_KEYS+["available", "stable"]], on=CANDIDATE_KEYS, how="left", validate="one_to_one"
    )
    joined["current_usable"] = joined.available.eq(True) & joined.stable.eq(True)
    joined = joined.rename(columns={"family_v": "family"})
    if joined.duplicated(GROUP+PAIR+["geo_id"]).any():
        raise ValueError("More than one primary specification for a fixed family/window/location")

    candidate_rows, cohort_rows, winner_rows = [], [], []
    for key, available in policies.groupby(GROUP, sort=True):
        common = set.intersection(*[set(available.loc[available.window_id.eq(w), "geo_id"]) for w in WINDOWS])
        if not common:
            continue
        shared = available.loc[available.geo_id.isin(common)]
        cohort = dict(zip(GROUP, key))
        cohort.update(locations=len(common), geography_ids="|".join(sorted(common)))
        for phase in ("validation", "assessment"):
            if shared[phase+"_origins"].nunique() != 1:
                raise ValueError("The shared cohort has mismatched "+phase+" forecast origins")
            cohort[phase+"_origins"] = shared[phase+"_origins"].iloc[0]
            cohort[phase+"_errors_per_location"] = len(cohort[phase+"_origins"].split("|"))
        cohort_rows.append(cohort)
        cell = joined.loc[
            joined.geo_level.eq(key[0]) & joined.outcome.eq(key[1]) & joined.horizon.eq(key[2])
            & joined.geo_id.isin(common)
        ]
        local_rows = []
        for pair, data in cell.groupby(PAIR, sort=True):
            row = dict(cohort, **dict(zip(PAIR, pair)))
            row.update(observed_locations=len(data), current_usable_locations=int(data.current_usable.sum()),
                       current_blocked_ids="|".join(sorted(common-set(data.loc[data.current_usable, "geo_id"]))),
                       window_display=window_display(*pair[:2]))
            for phase, suffix in (("validation", "v"), ("assessment", "a")):
                finite = np.isfinite(data["rmse_"+suffix]) & np.isfinite(data["mae_"+suffix])
                complete = (data["complete_origin_cohort_"+suffix].eq(True) & finite
                            & data["origins_"+suffix].eq(cohort[phase+"_origins"])
                            & data["n_"+suffix].eq(cohort[phase+"_errors_per_location"]))
                row[phase+"_complete_locations"] = int(complete.sum())
                row[phase+"_stable_locations"] = int((complete & data["stable_all_"+suffix].eq(True)).sum())
                row[phase+"_complete"] = bool(len(data) == len(common) and complete.all())
                row[phase+"_stable"] = bool(row[phase+"_complete"] and data["stable_all_"+suffix].eq(True).all())
                row[phase+"_forecast_count"] = int(data.loc[complete, "n_"+suffix].sum())
                for metric in ("rmse", "mae"):
                    row[phase+"_"+metric] = float(data.loc[finite, metric+"_"+suffix].median()) if finite.any() else None
            row["validation_eligible"] = row["validation_stable"] and row["assessment_complete"]
            row["later_diagnostic_eligible"] = row["validation_eligible"] and row["assessment_stable"]
            local_rows.append(row)
        candidates = pd.DataFrame(local_rows)
        candidate_rows.extend(local_rows)
        eligible = candidates.loc[candidates.validation_eligible]
        winner = dict(cohort, eligible_candidates=len(eligible), assessment_used_for_selection=False,
                      selection_status="available" if len(eligible) else "no_eligible_fixed_pair")
        if len(eligible):
            selected = _rank(eligible, "validation").iloc[0]
            winner.update(
                validation_selected_model=selected.family, validation_selected_window=selected.window_id,
                validation_selected_window_display=selected.window_display,
                validation_rmse=selected.validation_rmse, validation_mae=selected.validation_mae,
                selected_later_rmse=selected.assessment_rmse, selected_later_mae=selected.assessment_mae,
                selected_current_usable=int(selected.current_usable_locations),
                selected_current_blocked=selected.current_blocked_ids,
                selected_validation_stable=int(selected.validation_stable_locations),
                selected_later_stable=int(selected.assessment_stable_locations),
                selected_validation_forecast_count=int(selected.validation_forecast_count),
                selected_later_forecast_count=int(selected.assessment_forecast_count),
            )
            later_eligible = eligible.loc[eligible.later_diagnostic_eligible]
            if len(later_eligible):
                hindsight = _rank(later_eligible, "assessment").iloc[0]
                winner.update(
                    later_best_model=hindsight.family, later_best_window=hindsight.window_id,
                    later_best_window_display=hindsight.window_display,
                    later_best_rmse=hindsight.assessment_rmse, later_best_mae=hindsight.assessment_mae,
                    later_best_validation_rmse=hindsight.validation_rmse, later_best_validation_mae=hindsight.validation_mae,
                    later_best_current_usable=int(hindsight.current_usable_locations),
                    later_best_validation_stable=int(hindsight.validation_stable_locations),
                    later_best_later_stable=int(hindsight.assessment_stable_locations),
                    later_best_validation_forecast_count=int(hindsight.validation_forecast_count),
                    later_best_later_forecast_count=int(hindsight.assessment_forecast_count),
                )
        winner_rows.append(winner)
    if not cohort_rows:
        raise ValueError("No complete shared geography cohort across all three windows")
    return pd.DataFrame(candidate_rows), pd.DataFrame(winner_rows), pd.DataFrame(cohort_rows)


def _verified_run_sources(run: Path):
    """Reject mixed configurations, identities or edited scored artifacts."""
    source_paths = [run/level/name for level in ("county", "zip") for name in ("scores.csv", "forecasts.csv")]
    config_path = run/"resolved_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    source_paths.append(config_path)
    identities = []
    for stage in ("inputs", "county", "zip", "finance", "summarize"):
        name = stage+"_verification.json"
        source_paths.append(run/name)
        verification = json.loads((run/name).read_text(encoding="utf-8"))
        if not verification["canonical_facts_unchanged"] or verification["canonical_before"] != verification["canonical_after"]:
            raise ValueError("Canonical DuckDB identity changed during "+name)
        identities.append(verification["canonical_before"])
    if any(identity != identities[0] for identity in identities):
        raise ValueError("Forecast stages do not share the same canonical DuckDB identity")
    for level in ("county", "zip"):
        manifest_path = run/level/"run_manifest.json"
        identity_path = run/level/"live_database_identity.json"
        source_paths.extend([manifest_path, identity_path])
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest["config"] != config:
            raise ValueError("Saved "+level+" configuration differs from resolved run configuration")
        if json.loads(identity_path.read_text(encoding="utf-8")) != identities[0]:
            raise ValueError("Saved "+level+" live identity differs from stage verification")
        for name in ("scores.csv", "forecasts.csv"):
            actual = hashlib.sha256((run/level/name).read_bytes()).hexdigest()
            if actual != manifest["output_sha256"][name]:
                raise ValueError("Saved "+level+"/"+name+" checksum differs from its run manifest")
    return identities[0], source_paths


def export_joint_review(run: Path, output: Path):
    """Write compact reproducible report evidence and verified source hashes."""
    run, output = Path(run), Path(output)
    identity, source_paths = _verified_run_sources(run)
    scores = pd.concat([pd.read_csv(run/level/"scores.csv") for level in ("county", "zip")], ignore_index=True)
    current_parts = []
    for level in ("county", "zip"):
        for chunk in pd.read_csv(run/level/"forecasts.csv", chunksize=100_000):
            current_parts.append(chunk.loc[chunk.phase.eq("current")])
    candidates, winners, cohorts = build_joint_review(scores, pd.concat(current_parts, ignore_index=True))
    output.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, frame in (("candidates", candidates), ("winners", winners), ("cohorts", cohorts)):
        path = output/("joint_model_window_"+name+".csv")
        frame.to_csv(path, index=False, float_format="%.17g")
        paths.append(path)
    log = pd.DataFrame([
        {"operation": "shared_cohort_intersection", "rule": "Intersect usable complete within-window policy locations across all three windows; retain identical validation/later origin schedules.", "housing_observations_changed": False},
        {"operation": "fixed_pair_location_medians", "rule": "For each family/window/estimator on the entire shared cohort, take separate medians of per-location RMSE and MAE; no pooling or imputation.", "housing_observations_changed": False},
        {"operation": "joint_validation_selection", "rule": "Complete finite stable validation and complete later scores across shared cohort; rank validation RMSE, MAE, simplicity, window, family. Later stability/errors do not rank validation selection.", "housing_observations_changed": False},
        {"operation": "retrospective_later_ranking", "rule": "Among validation-eligible pairs with stable later histories, rank later RMSE then MAE and the same deterministic ties. Descriptive hindsight only.", "housing_observations_changed": False},
        {"operation": "current_usability_diagnostic", "rule": "Report currently usable fit counts for each fixed pair; do not exclude a pair from historical ranking because its current fit is unavailable or unstable.", "housing_observations_changed": False},
    ])
    log_path = output/"review_transformation_log.csv"
    log.to_csv(log_path, index=False)
    paths.append(log_path)
    manifest = {
        "source_run": run.as_posix(), "canonical_identity": identity,
        "method": "One fixed model/window across the shared cohort; median validation RMSE then MAE; later-best diagnostic separate.",
        "cohort_rule": "Intersection of usable complete within-window policies across full, rolling60 and rolling48; identical phase origins.",
        "current_fit_rule": "Current usability establishes the shared cohort; each fixed pair's current usability is reported, not a ranking gate.",
        "validation_gate": "Entire shared cohort has complete finite stable validation and complete finite later scores; later stability does not affect validation ranking.",
        "later_gate": "Among validation-eligible pairs with stable later histories across the entire cohort.",
        "tie_order": "RMSE, MAE, estimator simplicity (no change, AR3, BVAR), full/60/48, family identifier.",
        "assessment_used_for_selection": False, "retrospective_revised_history": True,
        "candidate_rows": len(candidates), "winner_rows": len(winners), "cohort_rows": len(cohorts),
        "sources_sha256": {str(path.relative_to(run)): hashlib.sha256(path.read_bytes()).hexdigest() for path in source_paths},
        "outputs_sha256": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths},
    }
    (output/"review_manifest.json").write_text(json.dumps(manifest, indent=2)+"\n", encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("output/forecasting/recent_window_review"))
    args = parser.parse_args()
    print(json.dumps(export_joint_review(args.run, args.output), indent=2))


if __name__ == "__main__":
    main()
