"""Explain saved model choices and errors without refitting or changing inputs.

The input files were produced by the live-DuckDB forecasting runners. This
module is an evidence summarizer, not a new selection or data-ingestion path.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

VALIDATION = ["2020-12", "2021-03", "2021-06", "2021-09", "2021-12"]
RETROSPECTIVE = [str(p) for p in pd.period_range("2023-01", "2025-04", freq="3M")]
TARGETS = {"p": ("Home value", "USD of ZHVI index"), "r": ("Rent", "USD per month of ZORI index"),
           "i": ("Active inventory", "homes"), "s": ("Homes sold", "homes")}
COUNTIES = {"06001": "Alameda", "06037": "Los Angeles", "06059": "Orange", "06065": "Riverside",
            "06067": "Sacramento", "06071": "San Bernardino", "06073": "San Diego", "06085": "Santa Clara"}
CELL = ["geo_level", "geo_id", "outcome", "horizon"]
IDENTITY = CELL + ["spec_id", "estimator", "phase"]
METRICS = ["rmse", "mae", "n", "origins", "train_start", "stable_all", "stable_forecast_count",
           "unstable_forecast_count", "complete_fixed_origins"]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _require(frame: pd.DataFrame, columns: list[str], label: str) -> None:
    if missing := set(columns) - set(frame):
        raise ValueError(f"{label} lacks columns: {sorted(missing)}")


def _bool(values: pd.Series) -> pd.Series:
    if not values.dropna().isin([True, False, "True", "False", "true", "false", 1, 0]).all():
        raise ValueError("Unrecognized Boolean evidence flag")
    return values.fillna(False).map(lambda value: value is True or value == 1 or str(value).lower() == "true")


def _model_label(family: str, estimator: str) -> str:
    return family + " BVAR" if estimator == "BVAR" else "AR(3)" if estimator == "AR3" else "No change"


def _label(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    if not result.outcome.isin(TARGETS).all():
        raise ValueError("Unknown forecast target")
    result["target"] = result.outcome.map(lambda value: TARGETS[value][0])
    result["error_unit"] = result.outcome.map(lambda value: TARGETS[value][1])
    result["geography_name"] = result.geo_id.map(lambda value: COUNTIES.get(value.removeprefix("COUNTY_"), value.removeprefix("ZIP_")))
    return result


def add_stability_counts(metrics: pd.DataFrame, forecasts: pd.DataFrame) -> pd.DataFrame:
    """Reconcile every saved score with its actual finite forecast errors."""
    keys = ["geo_id", "outcome", "horizon", "spec_id", "estimator", "phase", "train_start"]
    _require(forecasts, keys + ["predicted", "actual", "stable", "origin"], "Saved forecast ledger")
    use = forecasts[forecasts.phase.isin(["validation", "retrospective"]) &
                    np.isfinite(forecasts.actual) & np.isfinite(forecasts.predicted)].copy()
    if use.duplicated(keys + ["origin"]).any():
        raise ValueError("Duplicate evaluated forecast origin")
    use["_error"] = use.predicted - use.actual
    use["_squared_error"] = use._error ** 2
    use["_absolute_error"] = use._error.abs()
    use["_stable"] = _bool(use.stable).astype(int)
    grouped = use.groupby(keys, dropna=False).agg(
        checked_n=("_error", "size"), checked_mse=("_squared_error", "mean"),
        checked_mae=("_absolute_error", "mean"), stable_forecast_count=("_stable", "sum"),
        checked_origins=("origin", lambda values: "|".join(sorted(values.astype(str)))),
    ).reset_index()
    result = metrics.merge(grouped, on=keys, how="left", validate="one_to_one")
    valid = (result.n.eq(result.checked_n) & result.origins.eq(result.checked_origins) &
             np.isclose(result.rmse, np.sqrt(result.checked_mse), rtol=1e-10, atol=1e-8) &
             np.isclose(result.mae, result.checked_mae, rtol=1e-10, atol=1e-8))
    if not valid.all():
        raise ValueError("Saved accuracy table does not reconcile with forecast errors")
    result["unstable_forecast_count"] = result.n - result.stable_forecast_count
    if not _bool(result.stable_all).eq(result.unstable_forecast_count.eq(0)).all():
        raise ValueError("Saved stability summary does not reconcile with origin flags")
    return result.drop(columns=["checked_n", "checked_mse", "checked_mae", "checked_origins"])


def annotate_candidates(metrics: pd.DataFrame) -> pd.DataFrame:
    """Expose comparisons and validation ranks while retaining excluded rows."""
    _require(metrics, IDENTITY + ["family", "cohort", "variables", "train_start", "n", "origins", "rmse", "mae", "stable_all"], "Metrics")
    result = metrics.copy().reset_index(drop=True)
    if result.duplicated(IDENTITY).any():
        raise ValueError("Duplicate model metric identity")
    if not result.phase.isin(["validation", "retrospective"]).all():
        raise ValueError("Only saved validation/retrospective metrics belong in the competitive scorecard")
    result["stable_all"] = _bool(result.stable_all)
    result["expected_origins"] = result.phase.map({"validation": "|".join(VALIDATION), "retrospective": "|".join(RETROSPECTIVE)})
    result["expected_origin_count"] = result.phase.map({"validation": len(VALIDATION), "retrospective": len(RETROSPECTIVE)})
    result["complete_fixed_origins"] = result.n.eq(result.expected_origin_count) & result.origins.eq(result.expected_origins)
    result["primary_outcome_cohort"] = ((result.outcome.eq("r") & result.cohort.eq("price_rent")) |
                                         (~result.outcome.eq("r") & result.cohort.eq("price_only")))
    result["eligible_for_validation_selection"] = (result.phase.eq("validation") & result.complete_fixed_origins &
                                                    result.primary_outcome_cohort & result.stable_all &
                                                    np.isfinite(result.rmse) & np.isfinite(result.mae))
    if "matched_AR3" in result:
        county = result.geo_level.eq("county")
        result.loc[county, "eligible_for_validation_selection"] &= (
            _bool(result.loc[county, "matched_AR3"]) & _bool(result.loc[county, "matched_NAIVE"]))
    result["model_label"] = [_model_label(f, e) for f, e in zip(result.family, result.estimator)]
    result["model_family"] = np.where(result.estimator.eq("BVAR"), result.family, "Not applicable: univariate benchmark")
    result = result.rename(columns={"family": "comparison_system_family", "variables": "cohort_variables"})
    result["actual_variables"] = np.where(result.estimator.eq("BVAR"), result.cohort_variables, result.outcome)
    result["comparison_group"] = result.apply(lambda row: "|".join(str(row[k]) for k in CELL + ["phase", "train_start", "origins"]), axis=1)
    result["validation_rmse_rank"] = pd.Series(pd.NA, index=result.index, dtype="Int64")
    result["validation_mae_rank"] = pd.Series(pd.NA, index=result.index, dtype="Int64")
    result["frozen_rmse_winner"] = False
    result["best_validation_bvar"] = False
    result["minimum_validation_mae"] = False
    result["used_for_new_selection"] = False
    for _, group in result[result.eligible_for_validation_selection].groupby(CELL, sort=False):
        if group.train_start.nunique() != 1:
            raise ValueError("Validation candidates have incomparable training starts")
        if group.geo_level.iloc[0] == "county":
            complexity = group.apply(lambda row: 0 if row.estimator == "NAIVE" else 1 if row.estimator == "AR3"
                                     else 1 + 3 * len(row.cohort_variables.split("|")), axis=1)
            group = group.assign(_complexity=complexity)
            order = ["rmse", "_complexity", "mae", "spec_id", "estimator"]
            mae_order = ["mae", "rmse", "_complexity", "spec_id", "estimator"]
        else:
            order = ["rmse", "mae", "spec_id", "estimator"]
            mae_order = ["mae", "rmse", "spec_id", "estimator"]
        ranked = group.sort_values(order, kind="stable")
        result.loc[ranked.index, "validation_rmse_rank"] = np.arange(1, len(ranked) + 1)
        result.loc[ranked.index[0], "frozen_rmse_winner"] = True
        bvar = ranked[ranked.estimator.eq("BVAR")]
        if len(bvar):
            result.loc[bvar.index[0], "best_validation_bvar"] = True
        by_mae = group.sort_values(mae_order, kind="stable")
        result.loc[by_mae.index, "validation_mae_rank"] = np.arange(1, len(by_mae) + 1)
        result.loc[by_mae.index[0], "minimum_validation_mae"] = True
    result["comparison_note"] = np.select(
        [~result.primary_outcome_cohort, ~result.complete_fixed_origins, ~result.stable_all, result.phase.eq("retrospective")],
        ["Supplementary system/outcome cohort; excluded from primary selection",
         "Incomplete fixed origin set; do not compare as if it used all common dates",
         "Unstable fit(s); validation candidates cannot win; finite assessment errors retained",
         "Previously examined assessment; never used to rerank models"],
        default="Complete stable primary validation candidate; original selection rule reproduced")
    return _label(result)


def selected_accuracy(choices: pd.DataFrame, candidates: pd.DataFrame, current: pd.DataFrame) -> pd.DataFrame:
    """Join current choices to their exact saved score identity, including ZIP aliases."""
    choices = choices.copy()
    choices["horizon"] = choices.selection_horizon.astype(int)
    choices["comparison_parent_spec_id"] = choices.source_spec_id.fillna(choices.spec_id) if "source_spec_id" in choices else choices.spec_id
    metrics = candidates.set_index(IDENTITY)
    if not metrics.index.is_unique:
        raise ValueError("Ambiguous saved model metric identity")
    point = current[current.horizon.eq(current.selection_horizon)].copy()
    if point.duplicated(["geo_level", "geo_id", "outcome", "selection_horizon"]).any():
        raise ValueError("Ambiguous current standard-horizon forecast")
    point = point.set_index(["geo_level", "geo_id", "outcome", "selection_horizon"])
    validation = candidates[candidates.phase.eq("validation")]
    validation_cells = dict(tuple(validation.groupby(CELL, sort=False)))
    result = []
    for row in choices.itertuples(index=False):
        key = (row.geo_level, row.geo_id, row.outcome, row.horizon)
        base = (*key, row.comparison_parent_spec_id, row.estimator)
        if (*base, "validation") not in metrics.index:
            raise ValueError(f"Current choice has no exact saved validation score: {base}")
        saved = metrics.loc[(*base, "validation")]
        if not saved.eligible_for_validation_selection or not np.isclose(saved.rmse, row.validation_rmse, rtol=1e-10, atol=1e-8):
            raise ValueError("Current choice and saved eligible validation score disagree")
        actual = point.loc[key]
        if actual.spec_id != row.spec_id or actual.estimator != row.estimator or actual.train_start != row.train_start or actual.origin_month != row.current_origin:
            raise ValueError("Current choice and current forecast training contract disagree")
        item = dict(zip(CELL, key)) | dict(
            selection_horizon=row.horizon, selected_spec_id=row.spec_id, selected_estimator=row.estimator,
            selected_model_label=saved.model_label, selected_model_family=saved.model_family,
            comparison_parent_spec_id=row.comparison_parent_spec_id, comparison_system_family=saved.comparison_system_family,
            actual_variables=saved.actual_variables, cohort_variables=saved.cohort_variables,
            current_training_start=actual.train_start, current_training_end=actual.origin_month,
            current_training_level_months=actual.level_months,
            current_response_rows=actual.get("response_rows") if pd.notna(actual.get("response_rows")) else actual.get("response_months"),
            standard_forecast_target_month=actual.target_month, forecast_issue_date=row.issue_date,
            interpolation_used=bool(row.interpolation_used), rent_join_review_flag=bool(getattr(row, "rent_join_review_flag", False)) if pd.notna(getattr(row, "rent_join_review_flag", False)) else False,
            original_rmse_validation_winner=bool(saved.frozen_rmse_winner), current_choice_validation_rank=saved.validation_rmse_rank,
            selected_by="Frozen validation RMSE and current feasibility; MAE and retrospective/post-gap scores do not rerank",
        )
        for phase in ["validation", "retrospective"]:
            found = metrics.loc[(*base, phase)] if (*base, phase) in metrics.index else None
            for field in METRICS:
                item[f"{phase}_{field}"] = found[field] if found is not None else np.nan
        cell = validation_cells[key]
        for prefix, flag in [("best_bvar", "best_validation_bvar"), ("minimum_mae", "minimum_validation_mae")]:
            found = cell[cell[flag]]
            if len(found) > 1:
                raise ValueError("Ambiguous scorecard summary candidate")
            candidate = found.iloc[0] if len(found) else None
            for field in ["spec_id", "estimator", "model_label", "model_family", "rmse", "mae"]:
                item[f"{prefix}_validation_{field}"] = candidate[field] if candidate is not None else np.nan
            if prefix == "best_bvar" and candidate is not None:
                assessment_key = (*key, candidate.spec_id, candidate.estimator, "retrospective")
                assessment = metrics.loc[assessment_key] if assessment_key in metrics.index else None
                for field in METRICS:
                    item[f"best_bvar_retrospective_{field}"] = assessment[field] if assessment is not None else np.nan
        for estimator, prefix in [("AR3", "ar3"), ("NAIVE", "naive")]:
            found = cell[cell.estimator.eq(estimator) & cell.complete_fixed_origins & cell.primary_outcome_cohort & cell.train_start.eq(saved.train_start)]
            if len(found):
                # County benchmarks repeat under their parent systems. Their
                # score must be identical before presenting one comparison.
                if not (np.allclose(found.rmse, found.rmse.iloc[0], rtol=1e-10, atol=1e-8) and
                        np.allclose(found.mae, found.mae.iloc[0], rtol=1e-10, atol=1e-8)):
                    raise ValueError("Repeated univariate benchmarks have different scores")
                representative = found.sort_values("spec_id").iloc[0]
                benchmark_base = (*key, representative.spec_id, estimator)
                item[f"{prefix}_comparison_spec_id"] = representative.spec_id
                for phase in ["validation", "retrospective"]:
                    record = metrics.loc[(*benchmark_base, phase)] if (*benchmark_base, phase) in metrics.index else None
                    for field in ["rmse", "mae", "n", "stable_all"]:
                        item[f"{prefix}_{phase}_{field}"] = record[field] if record is not None else np.nan
        item["selected_also_minimum_validation_mae"] = bool(saved.minimum_validation_mae)
        result.append(item)
    answer = _label(pd.DataFrame(result))
    if answer.duplicated(CELL).any() or len(answer) != len(choices):
        raise ValueError("Current model choices were lost or duplicated")
    return answer.sort_values(CELL).reset_index(drop=True)


def postgap_accuracy(forecasts: pd.DataFrame, affected: pd.DataFrame) -> pd.DataFrame:
    """Score only paired errors and expose pending/unmatched evidence explicitly."""
    rows = []
    forecasts = forecasts.copy()
    forecasts["variant"] = forecasts.variant.replace({"original_interpolated": "interpolated_original"})
    key = ["geo_level", "geo_id", "outcome", "selection_horizon"]
    for current in affected.itertuples(index=False):
        cell = tuple(getattr(current, column) for column in key)
        group = forecasts[np.logical_and.reduce([forecasts[column].eq(value) for column, value in zip(key, cell)])]
        original = group[group.variant.eq("interpolated_original")].copy()
        fallback = group[group.variant.eq("unimputed_fallback")].copy()
        pair_keys = ["origin", "target_month", "horizon", "train_start"]
        for frame in [original, fallback]:
            if frame.duplicated(pair_keys).any():
                raise ValueError("Duplicate post-gap forecast origin")
        paired = original.merge(fallback, on=pair_keys, suffixes=("_original", "_fallback"), how="inner", validate="one_to_one")
        finite_columns = ["actual_original", "actual_fallback", "predicted_original", "predicted_fallback"]
        paired = paired[np.isfinite(paired[finite_columns]).all(axis=1)]
        if not np.allclose(paired.actual_original, paired.actual_fallback, rtol=0, atol=1e-8):
            raise ValueError("Post-gap comparisons have different actual outcomes")
        item = dict(zip(key, cell)) | dict(horizon=current.selection_horizon,
            original_spec_id=current.spec_id, original_estimator=current.estimator,
            original_saved_rows=len(original), fallback_saved_rows=len(fallback), paired_origins=len(paired),
            unpaired_original_rows=len(original)-len(paired), unpaired_fallback_rows=len(fallback)-len(paired),
            origins="|".join(sorted(paired.origin.astype(str))),
            comparison_status="matched_realized_errors" if len(paired) else "no_realized_paired_outcome",
            used_for_selection=False, real_time_release_vintages_reconstructed=False)
        for variant in ["original", "fallback"]:
            error = paired[f"predicted_{variant}"] - paired[f"actual_{variant}"]
            item[f"{variant}_rmse"] = float(np.sqrt(np.mean(error ** 2))) if len(error) else np.nan
            item[f"{variant}_mae"] = float(np.mean(np.abs(error))) if len(error) else np.nan
            item[f"{variant}_stable_origins"] = int(_bool(paired[f"stable_{variant}"]).sum()) if len(paired) else 0
        item["rmse_gain_vs_fallback_pct"] = 100 * (1 - item["original_rmse"] / item["fallback_rmse"]) if len(paired) and item["fallback_rmse"] else np.nan
        item["mae_gain_vs_fallback_pct"] = 100 * (1 - item["original_mae"] / item["fallback_mae"]) if len(paired) and item["fallback_mae"] else np.nan
        item["fallback_spec_id"] = fallback.spec_id.iloc[0] if len(fallback) else np.nan
        item["fallback_estimator"] = fallback.estimator.iloc[0] if len(fallback) else np.nan
        rows.append(item)
    return _label(pd.DataFrame(rows)).sort_values(key).reset_index(drop=True)


def build(root: Path, out: Path) -> dict:
    """Generate accuracy evidence from the saved December 10 calculations only."""
    root, out = Path(root).resolve(), Path(out).resolve()
    base = root / "output/forecasting/finalization_2026_12_10"
    active = root / "output/forecasting/interpolation_2026_12_10"
    inputs: dict[str, str] = {}

    def read(path: Path) -> pd.DataFrame:
        inputs[path.relative_to(root).as_posix()] = sha(path)
        return pd.read_csv(path, dtype={"geo_id": str, "spec_id": str})

    county = add_stability_counts(read(base / "county/metrics.csv"), read(base / "county/forecasts.csv"))
    county["geo_level"] = "county"
    zips = add_stability_counts(read(base / "zip/matched_metrics.csv"), read(base / "zip/comparison_forecasts.csv"))
    config_path = base / "zip/config.json"
    inputs[config_path.relative_to(root).as_posix()] = sha(config_path)
    specs = {row["spec_id"]: row for row in json.loads(config_path.read_text())["specifications"]}
    zips["family"] = zips.spec_id.map(lambda value: specs[value]["family"])
    zips["variables"] = zips.spec_id.map(lambda value: "|".join(specs[value]["variables"]))
    zips["cohort"] = np.where(zips.outcome.eq("r"), "price_rent", "price_only")
    zips["geo_level"] = "zip"
    candidates = annotate_candidates(pd.concat([county, zips], ignore_index=True))
    choices = read(active / "current_model_choices.csv")
    selected = selected_accuracy(choices, candidates, read(active / "current_forecasts.csv"))
    cpost = read(active / "county/postgap_forecasts.csv").rename(columns={"role": "variant", "origin_month": "origin", "forecast": "predicted"})
    zpost = read(active / "zip/postgap_forecasts.csv").assign(geo_level="zip")
    postgap = postgap_accuracy(pd.concat([cpost, zpost], ignore_index=True), choices[_bool(choices.interpolation_used)])
    m5 = read(base / "m5/retained_metrics.csv").rename(columns={"model_id": "spec_id"})
    m5["family"] = np.where(m5.spec_id.eq("M5_payment_20pct"), "M5", "M5 control")
    m5["stability_scope"] = "bvar_system_stable_all refers to parent BVAR, not the AR3/NAIVE benchmark dynamics"
    m5_evidence = read(base / "m5/retained_forecasts.csv")
    m5_starts = m5_evidence.level_start.dropna().unique()
    if len(m5_starts) != 1:
        raise ValueError("Retained M5 experiments have different training starts; report individually")
    m5["training_start"] = m5_starts[0]
    m5["comparison_scope"] = "Retained payment experiment only; not eligible for competitive county/ZIP selection"
    m7 = read(base / "m7/metrics.csv")
    m7_config_path = base / "m7/resolved_config.json"
    inputs[m7_config_path.relative_to(root).as_posix()] = sha(m7_config_path)
    m7_config = json.loads(m7_config_path.read_text())
    m7["training_start"] = m7_config["train_start"]
    m7["family"] = "M7"
    m7["estimator"] = "BVAR"
    m7["phase"] = "hindsight_only_exploratory"
    m7["comparison_scope"] = "Two fixed origins with later-constructed debt scenario; not comparable to main selection cohorts"
    finance = _label(pd.concat([m5, m7], ignore_index=True).assign(geo_level="county", geo_id="COUNTY_06037", used_for_competitive_selection=False))
    outputs = {"selected_model_accuracy.csv": selected, "model_candidate_accuracy.csv": candidates,
               "postgap_paired_accuracy.csv": postgap, "financing_model_accuracy.csv": finance}
    out.mkdir(parents=True, exist_ok=True)
    for name, frame in outputs.items():
        frame.to_csv(out / name, index=False)
    if any(sha(root / name) != digest for name, digest in inputs.items()):
        raise ValueError("Source forecasting evidence changed while building the scorecard")
    manifest = dict(as_of="2026-12-10", calculation_type="Saved-result evidence summary; no data refresh or model reestimation",
        source_sha256=inputs, output_sha256={name: sha(out/name) for name in outputs},
        output_rows={name: len(frame) for name, frame in outputs.items()},
        selection="Reproduce the original complete stable fixed-origin validation RMSE rule. MAE is disclosed but does not change model choices.",
        comparability="Use primary cohort, exact origin set, training start and phase. Incomplete and unstable evidence remains labeled; retrospective/post-gap scores never rank models.",
        benchmark_family="AR3/NAIVE are univariate estimators; comparison parent family is retained only for sample/provenance context.",
        model_data_dates="Current training dates describe the saved model fit, not the newest provider release or live database endpoint.",
        omitted_families={"M6": "Discontinued; no fitted model or RMSE/MAE exists", "M5_M7": "Separate financing table; different scope, never promoted into main candidate ranking"},
        preserved_originals=True, models_refit=False, database_modified=False)
    (out / "accuracy_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    project = Path(__file__).resolve().parents[2]
    print(json.dumps(build(project, project / "output/forecasting/model_scorecard_2026_12_10")["output_rows"], indent=2))
