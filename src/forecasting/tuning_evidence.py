"""Numerical evidence for frozen, locally selected BVAR tuning policies.

These exports compare the same locations and forecast dates. A summary of
location-specific choices is never described as one fixed model for an entire
county or ZIP universe. This module does not fit models or create documents.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd


GROUP = ["geo_level", "outcome", "horizon"]
LOCAL = ["geo_level", "geo_id", "outcome", "horizon"]
SETTINGS = ["family", "window_id", "lag", "prior_lambda", "rate_mode", "rate_prior_mean", "seasonal"]
PHASES = ("validation", "assessment")
BASELINE_DESCRIPTION = "Best validation-stable BVAR family/window with fixed lag3, lambda0.2, rate levels, unit rate prior, no monthly dummies"
TARGET_NAMES = {"p": "Home value", "r": "Rent", "i": "Active inventory", "s": "Homes sold"}


def add_display_names(frame, county_names):
    """Label native targets/geographies without replacing their raw keys."""
    if frame.empty:
        return frame.copy()
    result = frame.copy()
    result["target_name"] = result.outcome.map(TARGET_NAMES).fillna(result.outcome)
    def one_geo(geo_id):
        if str(geo_id).startswith("ZIP_"):
            postal_zip = str(geo_id)[4:]
            if len(postal_zip) != 5 or not postal_zip.isdigit():
                raise ValueError("Invalid postal ZIP geography identifier")
            return postal_zip
        if geo_id not in county_names:
            raise ValueError("Missing recorded county name for " + str(geo_id))
        return county_names[geo_id]
    if "geo_id" in result:
        result["geography_name"] = result.geo_id.map(one_geo)
    elif "paired_geo_ids" in result:
        def cohort_name(row):
            ids = str(row.paired_geo_ids).split("|") if row.paired_geo_ids else []
            if len(ids) == 1:
                return one_geo(ids[0])
            noun = "counties" if row.geo_level == "county" else "postal ZIP codes in LA County"
            return f"{len(ids)} matched {noun}"
        result["geography_name"] = result.apply(cohort_name, axis=1)
    else:
        result["geography_name"] = result.geo_level.map({"county": "County-level results", "zip": "Postal ZIP-level results in LA County"}).fillna(result.geo_level)
    return result


def _read(path):
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _complete(frame, config):
    if frame.empty:
        return pd.Series(False, index=frame.index)
    result = pd.Series(True, index=frame.index)
    for phase in PHASES:
        result &= frame[phase + "_complete"].eq(True)
        result &= frame[phase + "_n"].eq(len(config[phase + "_origins"]))
        result &= np.isfinite(frame[phase + "_rmse"]) & np.isfinite(frame[phase + "_mae"])
    return result


def _validate_local(frame, config, *, per_family=False):
    if frame.empty:
        return
    key = LOCAL + (["family"] if per_family else [])
    required = key + ["validation_origins" if "validation_origins" in frame else "origins"]
    required += [phase + "_" + field for phase in PHASES for field in ["n", "complete", "rmse", "mae", "stable_all"]]
    missing = sorted(set(required).difference(frame.columns))
    if missing:
        raise ValueError("Missing tuning comparison columns: " + "|".join(missing))
    if frame.duplicated(key).any():
        raise ValueError("Duplicate local tuning policy")
    origins = "|".join(sorted(str(pd.Period(value, "M")) for value in config["validation_origins"]))
    column = "validation_origins" if "validation_origins" in frame else "origins"
    if not frame[column].eq(origins).all():
        raise ValueError("Local policies have mismatched validation origins")
    if "assessment_used_for_selection" in frame and not frame.assessment_used_for_selection.eq(False).all():
        raise ValueError("Assessment-selected policies cannot enter tuning evidence")


def _metric_record(frame, prefix=""):
    record = {}
    for phase in PHASES:
        for metric in ("rmse", "mae"):
            record[prefix + phase + "_median_location_" + metric] = float(frame[phase + "_" + metric].median()) if len(frame) else np.nan
        record[prefix + phase + "_stable_locations"] = int(frame[phase + "_stable_all"].eq(True).sum()) if len(frame) else 0
    return record


def annotate_local_choices(frame, current=None):
    """Add readable settings and current-fit status without changing choices."""
    if frame.empty:
        return frame.copy()
    result = frame.copy()
    def rate_display(row):
        if "m" not in str(row.get("variables", "")).split("|"):
            return "Not included"
        if row.rate_mode == "difference":
            return "Monthly percentage-point changes"
        return f"Level (prior mean {float(row.rate_prior_mean):g})"
    result["mortgage_rate_specification"] = result.apply(rate_display, axis=1)
    result["window_display"] = result.window_id.map({"full": "Full history", "rolling60": "5 years", "rolling48": "4 years"}).fillna(result.window_id)
    if "estimator" in result:
        result.loc[result.estimator.eq("NAIVE"), "window_display"] = "Not applicable (no-change forecast)"
    columns = ["current_train_start", "current_origin", "current_available", "current_stable", "current_usable", "current_status", "current_spectral_radius"]
    result = result.drop(columns=[name for name in columns if name in result])
    if current is not None and not current.empty:
        current = current[current.phase.eq("current")].copy()
    if current is None or current.empty:
        result = result.assign(current_train_start="", current_origin="", current_available=False, current_stable=False,
            current_usable=False, current_status="missing_current_fit", current_spectral_radius=np.nan)
        return result
    keys = LOCAL + ["spec_id", "candidate_id"]
    if current.duplicated(keys).any():
        raise ValueError("Duplicate current projection for a selected configuration")
    if (current.stable.eq(True) & (~np.isfinite(current.spectral_radius) | current.spectral_radius.ge(1))).any():
        raise ValueError("Current stability flag conflicts with spectral radius")
    current["current_available"] = np.isfinite(current.predicted)
    current["current_stable"] = current.stable.eq(True)
    current["current_usable"] = current.current_available & current.current_stable
    current["current_status"] = np.where(current.current_usable, "available_stable",
        np.where(current.current_available, "blocked_unstable_current_fit", "nonfinite_current_projection"))
    current = current.rename(columns={"train_start": "current_train_start", "origin": "current_origin", "spectral_radius": "current_spectral_radius"})
    result = result.merge(current[keys+columns], on=keys, how="left", validate="one_to_one")
    for column in ["current_available", "current_stable", "current_usable"]:
        result[column] = result[column].eq(True)
    result["current_origin"] = result.current_origin.fillna("")
    result["current_train_start"] = result.current_train_start.fillna("")
    result["current_status"] = result.current_status.fillna("missing_current_fit")
    return result


def compact_projections(local, performance):
    """Project selected numerical fields without recalculating or rounding."""
    local_columns = ["geo_level", "geography_name", "geo_id", "target_name", "horizon",
        "family", "window_display", "lag", "prior_lambda", "mortgage_rate_specification", "seasonal",
        "validation_rmse", "validation_mae", "assessment_rmse", "assessment_mae",
        "validation_train_start_min", "validation_train_start_max", "train_end_min", "train_end_max",
        "current_train_start", "current_origin", "current_usable"]
    best = local[local_columns].rename(columns={
        "train_end_min": "validation_origin_start", "train_end_max": "validation_origin_end"})
    columns = ["geo_level", "geography_name", "target_name", "horizon", "paired_locations"]
    names = {}
    for phase, label in [("assessment", "later"), ("validation", "validation")]:
        for original, readable in [("tuned", "tuned"), ("baseline", "original_bvar"), ("AR3", "ar3")]:
            for metric in ["rmse", "mae"]:
                field = original + "_" + phase + "_median_location_" + metric
                columns.append(field)
                names[field] = readable + "_" + label + "_" + metric
    overview = performance[columns].rename(columns=names)
    return best, overview


def summarize_policy_comparison(tuned, baseline, ar3, config):
    """Compare locally chosen policies on a fixed paired evaluation cohort.

    Later completeness establishes which errors can be compared, never which
    models win. Later stability is reported, not used to remove bad forecasts.
    All original selected rows are separately retained in the final evidence.
    """
    policies = {"tuned": tuned, "baseline": baseline, "AR3": ar3}
    for frame in policies.values():
        _validate_local(frame, config)
    summary, paired_rows = [], []
    for key, selected in tuned.groupby(GROUP, sort=True):
        cell = dict(zip(GROUP, key))
        parts = {}
        common = set(selected.geo_id)
        for name, frame in policies.items():
            subset = frame.loc[
                frame.geo_level.eq(key[0]) & frame.outcome.eq(key[1]) & frame.horizon.eq(key[2])
            ].copy() if len(frame) else pd.DataFrame()
            subset = subset[_complete(subset, config)] if len(subset) else subset
            parts[name] = subset
            common &= set(subset.geo_id) if len(subset) else set()
        row = dict(cell, selected_locations=len(selected), paired_locations=len(common),
                   excluded_from_paired_comparison=len(selected)-len(common),
                   paired_geo_ids="|".join(sorted(common)),
                   policy="Each geography independently selects its BVAR settings on validation",
                   baseline_definition=BASELINE_DESCRIPTION,
                   comparison_status="complete_paired_cohort" if common else "no_complete_paired_cohort",
                   assessment_used_for_selection=False,
                   validation_origins="|".join(config["validation_origins"]),
                   assessment_origins="|".join(config["assessment_origins"]))
        for status in ["available", "stable", "usable"]:
            column = "current_" + status
            if column in selected:
                row["selected_current_" + status + "_locations"] = int(selected[column].eq(True).sum())
        for name, subset in parts.items():
            row[name + "_complete_locations_before_pairing"] = len(subset)
            subset = subset[subset.geo_id.isin(common)].set_index("geo_id").sort_index() if common else subset.iloc[:0]
            parts[name] = subset
            row.update(_metric_record(subset, name + "_"))
        if common:
            chosen = parts["tuned"]
            for comparator in ["baseline", "AR3"]:
                reference = parts[comparator]
                for phase in PHASES:
                    improve = {}
                    for metric in ["rmse", "mae"]:
                        a, b = chosen[phase + "_" + metric], reference[phase + "_" + metric]
                        improve[metric] = a < b
                        label = phase + "_" + metric + "_vs_" + comparator
                        row[label + "_improved_locations"] = int((a < b).sum())
                        row[label + "_worsened_locations"] = int((a > b).sum())
                        row[label + "_tied_locations"] = int((a == b).sum())
                        pct = 100 * (b-a) / b.where(b.ne(0))
                        row[label + "_median_location_improvement_pct"] = float(pct.median()) if pct.notna().any() else np.nan
                    row[phase + "_both_errors_improved_vs_" + comparator] = int((improve["rmse"] & improve["mae"]).sum())
            for geo in sorted(common):
                local = dict(cell, geo_id=geo)
                for name, subset in parts.items():
                    item = subset.loc[geo]
                    for field in SETTINGS + [phase + "_" + metric for phase in PHASES for metric in ["rmse", "mae", "stable_all"]]:
                        if field in item:
                            local[name + "_" + field] = item[field]
                paired_rows.append(local)
        summary.append(row)
    return pd.DataFrame(summary), pd.DataFrame(paired_rows)


def summarize_families(frame, config):
    """Compare family-specific local tuning on common geographies per scope."""
    _validate_local(frame, config, per_family=True)
    rows = []
    if frame.empty:
        return pd.DataFrame()
    for key, group in frame.groupby(GROUP, sort=True):
        scopes = [("zip_common_locations", group)] if key[0] == "zip" else [("county_common_locations_excluding_M8", group[group.family.ne("M8")])]
        if key[0] == "county" and group.family.eq("M8").any():
            scopes.append(("LA_county_only_including_M8", group[group.geo_id.eq("COUNTY_06037")]))
        for scope, data in scopes:
            if data.empty:
                continue
            families = sorted(data.family.unique())
            complete = data[_complete(data, config)]
            common = set.intersection(*[set(complete.loc[complete.family.eq(family), "geo_id"]) for family in families])
            for family in families:
                all_family = data[data.family.eq(family)]
                use = complete[complete.family.eq(family) & complete.geo_id.isin(common)]
                row = dict(zip(GROUP, key))
                row.update(scope=scope, family=family, compared_families="|".join(families),
                    family_selected_locations=len(all_family), paired_locations=len(common),
                    paired_geo_ids="|".join(sorted(common)),
                    comparison_status="complete_paired_cohort" if common else "no_complete_paired_cohort",
                    settings_policy="Hyperparameters and window chosen separately at each location within this family",
                    assessment_used_for_selection=False, **_metric_record(use))
                rows.append(row)
    return pd.DataFrame(rows)


def summarize_family_improvements(tuned, baseline, config):
    """Compare family tuning with the eligible fixed-lag/prior family baseline."""
    _validate_local(tuned, config, per_family=True)
    _validate_local(baseline, config, per_family=True)
    records = []
    if tuned.empty:
        return pd.DataFrame()
    for key, group in tuned.groupby(GROUP + ["family"], sort=True):
        reference = baseline[
            baseline.geo_level.eq(key[0]) & baseline.outcome.eq(key[1]) & baseline.horizon.eq(key[2]) & baseline.family.eq(key[3])
        ] if len(baseline) else pd.DataFrame()
        good = group[_complete(group, config)]
        other = reference[_complete(reference, config)] if len(reference) else reference
        common = set(good.geo_id) & (set(other.geo_id) if len(other) else set())
        row = dict(zip(GROUP + ["family"], key))
        row.update(tuned_selected_locations=len(group), baseline_selected_locations=len(reference),
            paired_locations=len(common), paired_geo_ids="|".join(sorted(common)),
            comparison_status="complete_paired_cohort" if common else "no_complete_stable_baseline_or_later_pair")
        for name, values in [("tuned", good), ("baseline", other)]:
            pair = values[values.geo_id.isin(common)].set_index("geo_id").sort_index() if common else values.iloc[:0]
            row.update(_metric_record(pair, name + "_"))
            if name == "tuned":
                chosen = pair
            elif common:
                for phase in PHASES:
                    for metric in ["rmse", "mae"]:
                        row[phase + "_" + metric + "_improved_locations"] = int((chosen[phase + "_" + metric] < pair[phase + "_" + metric]).sum())
        records.append(row)
    return pd.DataFrame(records)


def build_summary(output, config):
    """Verify run identity, then write CSV/JSON numerical evidence only."""
    output = Path(output)
    canonical = json.loads((output / "live_database_identity.json").read_text())
    config_hash = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    sources, collections, source_versions, current_parts = [], {}, set(), []
    geography_path = output / "county" / "county_universe_and_exclusions.csv"
    geography = pd.read_csv(geography_path, dtype={"geo_id": str, "county_name": str, "county_fips": str})
    if geography.geo_id.duplicated().any() or geography.county_name.isna().any():
        raise ValueError("Recorded county geography names must be unique and nonmissing")
    county_names = geography.set_index("geo_id").county_name.to_dict()
    sources.append(geography_path)
    names = ["selected_bvar", "family_selected_bvar", "finite_bvar_sensitivity",
             "baseline_bvar", "family_baseline_bvar", "family_finite_baseline_bvar",
             "selected_AR3", "selected_NAIVE"]
    for level in ["county", "zip"]:
        receipt_path = output / (level + "_verification.json")
        receipt = json.loads(receipt_path.read_text())
        if (receipt.get("canonical_before") != canonical or receipt.get("canonical_after") != canonical
                or receipt.get("canonical_facts_unchanged") is not True
                or receipt.get("config_sha256") != config_hash):
            raise ValueError("Unverified or mixed " + level + " tuning run")
        source_version = receipt.get("source_code_sha256")
        if not isinstance(source_version, str) or len(source_version) != 64:
            raise ValueError("Missing forecasting source fingerprint for " + level)
        source_versions.add(source_version)
        manifest_path = output / level / "run_manifest.json"
        manifest = json.loads(manifest_path.read_text())
        if manifest.get("config") != config or manifest.get("live_identity") != canonical:
            raise ValueError("Mixed " + level + " tuning manifest")
        if manifest.get("partial_geography_limit") is not None:
            raise ValueError("Partial geography pilot cannot be summarized as the full tuning run")
        sources += [receipt_path, manifest_path]
        current_path = output / level / "selected_later_current_forecasts.parquet"
        if not current_path.exists():
            raise ValueError("Missing selected later/current forecast evidence for " + level)
        current = pd.read_parquet(current_path)
        if len(current):
            current_parts.append(current[current.phase.eq("current")])
        sources.append(current_path)
        geography_manifests = sorted((output / level / "geographies").glob("*/manifest.json"))
        if not geography_manifests or len(geography_manifests) != manifest.get("geographies"):
            raise ValueError("Completed geography manifest count differs for " + level)
        for path in geography_manifests:
            geography = json.loads(path.read_text())
            if (geography.get("geo_id") != path.parent.name or geography.get("geo_level") != level
                    or geography.get("source_code_sha256") != source_version
                    or geography.get("config_sha256") != config_hash):
                raise ValueError("Mixed geography source/configuration: " + str(path))
            sources.append(path)
        for name in names:
            path = output / level / (name + "_comparison.csv")
            # An empty policy (for example an unavailable family) has no merged
            # comparison file in the runner; absence is recorded, not fabricated.
            if path.exists():
                sources.append(path)
                frame = _read(path)
                if len(frame):
                    collections.setdefault(name, []).append(frame)
    if len(source_versions) != 1:
        raise ValueError("County and ZIP tuning used different forecasting source versions")
    tables = {name: pd.concat(collections[name], ignore_index=True) if name in collections else pd.DataFrame() for name in names}
    if tables["selected_bvar"].empty:
        raise ValueError("No selected BVAR results to summarize")
    current = pd.concat(current_parts, ignore_index=True) if current_parts else pd.DataFrame()
    tables = {name: annotate_local_choices(frame, current) for name, frame in tables.items()}
    summary, paired = summarize_policy_comparison(tables["selected_bvar"], tables["baseline_bvar"], tables["selected_AR3"], config)
    families = summarize_families(tables["family_selected_bvar"], config)
    improvement = summarize_family_improvements(tables["family_selected_bvar"], tables["family_baseline_bvar"], config)
    finite_improvement = summarize_family_improvements(tables["family_selected_bvar"], tables["family_finite_baseline_bvar"], config)
    finite_improvement["baseline_policy"] = "Fixed lag/prior/window baseline selected by finite validation errors without stability gate; diagnostic only"
    finite_improvement["tuned_policy"] = "Tuned BVAR requires stable complete validation; assessment stability reported without filtering"
    counts = tables["selected_bvar"].groupby(GROUP + SETTINGS + ["window_display", "mortgage_rate_specification"], dropna=False).size().rename("selected_locations").reset_index()
    target = output / "summary"
    target.mkdir(parents=True, exist_ok=True)
    artifacts = {
        "local_best_bvar.csv": tables["selected_bvar"],
        "local_family_best_bvar.csv": tables["family_selected_bvar"],
        "local_finite_only_sensitivity.csv": tables["finite_bvar_sensitivity"],
        "local_fixed_lag_prior_baseline.csv": tables["baseline_bvar"],
        "local_family_finite_baseline.csv": tables["family_finite_baseline_bvar"],
        "local_AR3_benchmark.csv": tables["selected_AR3"],
        "local_no_change_benchmark.csv": tables["selected_NAIVE"],
        "paired_performance_summary.csv": summary,
        "paired_location_errors.csv": paired,
        "winning_configuration_counts.csv": counts,
        "family_paired_performance.csv": families,
        "family_tuning_improvements.csv": improvement,
        "family_tuning_vs_finite_baseline.csv": finite_improvement,
    }
    artifacts = {name: add_display_names(frame, county_names) for name, frame in artifacts.items()}
    best, overview = compact_projections(artifacts["local_best_bvar.csv"], artifacts["paired_performance_summary.csv"])
    artifacts["best_bvar_by_location.csv"] = best
    artifacts["performance_overview.csv"] = overview
    for name, frame in artifacts.items():
        frame.to_csv(target / name, index=False, float_format="%.17g")
    manifest = dict(
        canonical_identity=canonical, config_sha256=config_hash,
        source_code_sha256=next(iter(source_versions)),
        validation_origins=config["validation_origins"], assessment_origins=config["assessment_origins"],
        assessment_used_for_selection=False,
        selected_local_policy_rows=len(tables["selected_bvar"]), paired_summary_rows=len(summary),
        aggregation="Separate medians of per-location RMSE and MAE; each location uses its own validation-selected configuration",
        comparison_cohort="Identical locations with complete finite errors in both periods for tuned BVAR, fixed-lag/prior BVAR, and AR3; later stability is reported without removing forecasts",
        family_scope="M8 county comparisons are LA-only; all-county comparisons exclude M8",
        baseline_definition=BASELINE_DESCRIPTION,
        primary_results=["best_bvar_by_location.csv", "performance_overview.csv"],
        compact_tables="Exact column projections of detailed local choices and paired median-location errors; no new model selection or score calculation",
        family_finite_baseline_definition="Finite-only validation-selected baseline may be unstable; it is retained as a diagnostic comparator, not a primary model choice",
        selection_limit="Best within declared grid; later revised-history period already examined; no untouched test claim",
        source_sha256={path.relative_to(output).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sources},
        output_sha256={name: hashlib.sha256((target / name).read_bytes()).hexdigest() for name in artifacts},
    )
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest
