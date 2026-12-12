"""Export the frozen tuned-policy study for independent native Stata estimation.

Monthly estimation levels are freshly read from the live DuckDB. Saved Python
forecasts are comparison fixtures only, admitted after run/hash/panel checks.
This exporter does not retune winners, create documents or execute Stata.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.forecasting import final_county, final_zip
from src.forecasting.final_m7 import DEBT_VARIABLE, load_inputs as load_debt_inputs
from src.forecasting.interpolation import load_layer, overlay_panel
from src.forecasting.payment_bvar import VARIABLES as PAYMENT_VARIABLES, load_payment_inputs
from src.forecasting.recent_finance import M5_SPECS, M7_SPECS, M7_ORIGINS, audit_m6
from src.forecasting.recent_run import identity, load_zip_inputs, current_origin
from src.forecasting.recent_windows import training_start
from src.forecasting.tuning_core import prepare_design, fit_prepared, predict
from src.forecasting.tuning_finance import _completed_panel
from src.forecasting.tuning_run import code_fingerprint, panel_fingerprint, validate_config

CONTRACT_VERSION = "tuned_bvar_v1"
CORE_POLICIES = {
    "selected_bvar": "core_primary",
    "baseline_bvar": "core_fixed_baseline",
    "selected_AR3": "core_ar3_benchmark",
    "selected_NAIVE": "core_no_change_benchmark",
}
REQUEST_KEYS = ["geo_level", "geo_id", "candidate_id", "outcome", "horizon"]
FORECAST_KEYS = REQUEST_KEYS + ["phase", "origin"]
JOB_KEYS = ["geo_level", "geo_id", "spec_id", "phase", "origin_month", "horizon", "input_variant"]
EXCLUSION_COLUMNS = ["geo_level", "geo_id", "spec_id", "candidate_id", "phase", "origin_month",
                     "horizon", "outcome", "input_variant", "policy_role", "reason"]


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def dump(path, value):
    Path(path).write_text(json.dumps(value, indent=2, default=str, allow_nan=False) + "\n", encoding="utf-8")


def read_csv(path):
    try:
        return pd.read_csv(path, float_precision="round_trip")
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _checked(path, expected, record):
    path = Path(path)
    if not path.is_file() or not expected or sha256(path) != expected:
        raise ValueError(f"Missing, changed or unverified frozen artifact: {path}")
    record[str(path.resolve())] = expected
    return path


def _same_finance_panel(live, saved):
    """Saved levels are used only to reject stale evidence, never as inputs."""
    old = read_csv(saved).set_index("month")
    old.index = pd.PeriodIndex(old.index, freq="M")
    pd.testing.assert_frame_equal(live, old, check_names=False, check_dtype=False,
                                  check_exact=True, check_freq=False)


def _verify_finance_forecasts(references, panels, config):
    """Independently refit each emitted finance candidate/origin once.

    This is a fixture verification, not a new selection exercise. The saved
    financing manifest has no parent-level artifact checksum in the original
    run receipt, so numeric refits provide an additional independent check.
    """
    differences, radii, checked = [], [], 0
    groups = ["family", "spec_id", "candidate_id", "phase", "origin", "train_start"]
    for key, rows in references.groupby(groups, sort=True):
        first = rows.iloc[0]
        panel = panels["finance_m5" if key[0] == "M5" else "finance_m7"]
        variables = first.variables.split("|")
        prepared = prepare_design(panel, variables, first.train_start, first.origin,
            lag=int(first.lag), holdback=config["common_holdback"], minimum_responses=config["minimum_response_rows"],
            rate_mode=first.rate_mode, seasonal=bool(first.seasonal))
        fitted = fit_prepared(prepared, prior_lambda=float(first.prior_lambda), rate_prior_mean=float(first.rate_prior_mean))
        forecast = predict(fitted, int(rows.horizon.max()))
        for row in rows.itertuples():
            value = float(forecast[int(row.horizon) - 1, variables.index(row.outcome)])
            difference = abs(value - row.predicted)
            if not np.isclose(value, row.predicted, rtol=1e-10, atol=1e-8):
                raise ValueError(f"Fresh live finance refit differs from frozen fixture: {key}/{row.outcome}/{row.horizon}")
            if int(row.response_rows) != fitted.n or not np.isclose(row.spectral_radius, fitted.radius, rtol=1e-9, atol=1e-10):
                raise ValueError(f"Finance fit diagnostics differ from current kernel: {key}")
            differences.append(difference)
            radii.append(abs(fitted.radius - row.spectral_radius))
            checked += 1
    return dict(status="fresh_live_finance_refits_match_frozen_fixtures", unique_fits=references.groupby(groups).ngroups,
        checked_forecasts=checked, maximum_forecast_absolute_difference=max(differences, default=0.),
        maximum_radius_absolute_difference=max(radii, default=0.),
        forecast_tolerance="rtol=1e-10, atol=1e-8", selection_repeated=False, database_read_only=True)


def _bind_published_finance(root, directory, config, frozen):
    """Bind the canonical published study's finance choices and implementation.

    A separately named/configured later study instead uses its own run receipts
    and the fresh finance fixture refit; it is not asserted to be December 11.
    """
    publication_path = root / "output/forecasting/tuned_review/publication_manifest.json"
    if not publication_path.is_file():
        return "published_finance_binding_unavailable; fresh_refits_required"
    publication = read_json(publication_path)
    config_hash = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    if publication.get("config_sha256") != config_hash:
        return "separately_configured_study; fresh_refits_required"
    for name in ["m5_selected.csv", "m6_status.json", "m7_status.json"]:
        expected = publication["artifacts"][name]["sha256"]
        _checked(directory / name, expected, frozen)
        _checked(publication_path.parent / name, expected, frozen)
    relative = "src/forecasting/tuning_finance.py"
    _checked(root / relative, publication["code_file_sha256"][relative], frozen)
    frozen[str(publication_path.resolve())] = sha256(publication_path)
    return "canonical_published_finance_choices_status_and_implementation_match"


def _frame_csv(path, frame, columns=None):
    if columns is not None:
        frame = frame.reindex(columns=columns)
    frame.to_csv(path, index=False, float_format="%.17g")


def _spec_id(row):
    if row["family"] in {"M5", "M7"}:
        return f'{row["family"]}:{row["original_spec_id"]}:{row["candidate_id"]}'
    return "tuned:" + row["candidate_id"]


def _policy_id(row):
    value = "|".join(str(row[k]) for k in ["policy_role", "geo_level", "geo_id", "original_spec_id",
                                           "candidate_id", "outcome", "horizon"])
    return "policy_" + hashlib.sha256(value.encode()).hexdigest()[:24]


def _variant(frame):
    return np.where(frame.family.eq("M5"), "finance_m5", np.where(frame.family.eq("M7"), "finance_m7",
                    np.where(frame.phase.eq("current"), "current_macro", "observed")))


def _matches(frame, choices):
    if frame.empty or choices.empty:
        return frame.iloc[:0].copy()
    return frame.merge(choices[REQUEST_KEYS].drop_duplicates(), on=REQUEST_KEYS, how="inner", validate="many_to_one")


def verify_run(run_dir, config, database):
    """Verify frozen dependencies without writing to or updating the study."""
    canonical = identity(database)
    if read_json(run_dir / "resolved_config.json") != config:
        raise ValueError("The tuning run configuration differs; rebuild a separately named tuning study.")
    if read_json(run_dir / "live_database_identity.json") != canonical:
        raise ValueError("Live DuckDB differs from the frozen tuning study; rerun tuning before export.")
    code_hash = code_fingerprint()
    config_hash = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    for stage in ["inputs", "county", "zip", "finance", "summarize"]:
        receipt = read_json(run_dir / f"{stage}_verification.json")
        if (receipt.get("canonical_before") != canonical or receipt.get("canonical_after") != canonical
                or not receipt.get("canonical_facts_unchanged") or receipt.get("source_code_sha256") != code_hash
                or receipt.get("config_sha256") != config_hash):
            raise ValueError(f"Unverified or stale {stage} stage; complete tuning against this live database first.")
    summary = read_json(run_dir / "summary/manifest.json")
    if (summary.get("canonical_identity") != canonical or summary.get("source_code_sha256") != code_hash
            or summary.get("config_sha256") != config_hash):
        raise ValueError("Summary source identity differs from the live study.")
    return canonical, code_hash, config_hash, summary


def _load_core(root, run_dir, staging, config, summary, code_hash, config_hash, level, geo_id, frozen):
    audit_dir = staging / "source_audit" / level
    audit_dir.mkdir(parents=True)
    database = root / "database/housing.duckdb"
    panels = (final_county.load_inputs(database, audit_dir, as_of=config["as_of"])[0]
              if level == "county" else load_zip_inputs(database, audit_dir, config))
    if geo_id:
        panels = {key: value for key, value in panels.items() if key == geo_id}
    manifest_path = run_dir / level / "run_manifest.json"
    _checked(manifest_path, summary["source_sha256"].get(f"{level}/run_manifest.json"), frozen)
    manifest = read_json(manifest_path)
    if manifest.get("partial_geography_limit") is not None or manifest.get("config") != config:
        raise ValueError("Partial geography pilots or changed configurations cannot stand in for the completed study.")
    later_path = run_dir / level / "selected_later_current_forecasts.parquet"
    _checked(later_path, summary["source_sha256"].get(f"{level}/{later_path.name}"), frozen)
    later = pd.read_parquet(later_path)
    policies, reference, partitions = [], [], {}
    for gid, panel in sorted(panels.items()):
        directory = run_dir / level / "geographies" / gid
        pm_path = directory / "manifest.json"
        _checked(pm_path, summary["source_sha256"].get(f"{level}/geographies/{gid}/manifest.json"), frozen)
        pm = read_json(pm_path)
        if (pm.get("geo_id") != gid or pm.get("geo_level") != level
                or pm.get("config_sha256") != config_hash or pm.get("source_code_sha256") != code_hash
                or pm.get("panel_sha256") != panel_fingerprint(panel)):
            raise ValueError(f"Live input panel or frozen specification differs for {gid}.")
        local = []
        for file, role in CORE_POLICIES.items():
            path = _checked(directory / f"{file}.parquet", pm["output_sha256"].get(f"{file}.parquet"), frozen)
            choices = pd.read_parquet(path)
            if choices.empty:
                continue
            if not choices.phase.eq("validation").all() or not choices.complete.eq(True).all():
                raise ValueError("Frozen policy includes non-validation or incomplete selections.")
            if role == "core_primary" and (not choices.stable_all.eq(True).all() or not choices.estimator.eq("BVAR").all()):
                raise ValueError("Primary policies must be complete stable-validation BVARs.")
            choices["policy_role"] = role
            local.append(choices)
        if not local:
            continue
        chosen = pd.concat(local, ignore_index=True)
        policies.append(chosen)
        vpath = _checked(directory / "validation_forecasts.parquet", pm["output_sha256"].get("validation_forecasts.parquet"), frozen)
        validation = pd.read_parquet(vpath, filters=[("candidate_id", "in", chosen.candidate_id.unique().tolist())])
        reference.extend([_matches(validation, chosen), _matches(later[later.geo_id.eq(gid)], chosen)])
        partitions[gid] = pm["panel_sha256"]
    return panels, pd.concat(policies, ignore_index=True) if policies else pd.DataFrame(), reference, partitions


def _load_finance(root, run_dir, staging, config, frozen):
    directory = run_dir / "finance"
    manifest = read_json(directory / "artifact_manifest.json")
    frozen[str((directory / "artifact_manifest.json").resolve())] = sha256(directory / "artifact_manifest.json")
    # Hash every finance artifact: values, debt lineage and selection status are
    # all needed to interpret the comparison, not only its six payment rows.
    for name, digest in manifest.items():
        _checked(directory / name, digest, frozen)
    database = root / "database/housing.duckdb"
    p5, facts5, dictionary5 = load_payment_inputs(database)
    p7, facts7, debt7, lineage7, dictionary7 = load_debt_inputs(database)
    p5, p7 = _completed_panel(p5, config["as_of"]), _completed_panel(p7, config["as_of"])
    _same_finance_panel(p5, directory / "m5_model_panel.csv")
    _same_finance_panel(p7, directory / "m7_model_panel.csv")
    m6data, m6status = audit_m6(database)
    if m6status != read_json(directory / "m6_status.json"):
        raise ValueError("Live M6 coverage differs from its frozen audit.")
    dest = staging / "source_audit/finance"
    dest.mkdir(parents=True)
    for name, frame in [("m5_fact_provenance", facts5), ("m5_source_dictionary", dictionary5),
                        ("m7_fact_provenance", facts7), ("m7_debt_provenance", debt7),
                        ("m7_debt_dependency_lineage", lineage7), ("m7_source_dictionary", dictionary7),
                        ("m6_input_provenance", m6data)]:
        _frame_csv(dest / (name + ".csv"), frame)
    dump(staging / "m6_status.json", m6status)
    shutil.copyfile(directory / "m7_status.json", staging / "m7_status.json")
    choices = read_csv(directory / "m5_selected.csv")
    choices["policy_role"] = choices.selection_policy.map({"strict_stable_primary": "m5_primary", "finite_only_sensitivity": "m5_finite_sensitivity"})
    choices["geo_level"], choices["geo_id"], choices["estimator"] = "county", "COUNTY_06037", "BVAR"
    choices["variables"] = choices.spec_id.map({k: "|".join(v) for k, v in M5_SPECS.items()})
    # Preserve the fixed original-specification comparator at its validation-
    # selected finite window. It is distinct from the core stable baseline.
    scores = read_csv(directory / "m5_validation_candidates.csv")
    baseline = scores[scores.lag.eq(3) & scores.prior_lambda.eq(.2) & scores.rate_mode.eq("level")
                      & scores.rate_prior_mean.eq(1.) & ~scores.seasonal & scores.complete_origins]
    baseline = baseline.sort_values(["rmse", "mae", "candidate_id"], kind="stable").groupby(["spec_id", "outcome", "horizon"], sort=True).head(1).copy()
    baseline["policy_role"], baseline["selection_policy"] = "m5_fixed_baseline", "finite_validation_baseline"
    baseline["geo_level"], baseline["geo_id"], baseline["estimator"] = "county", "COUNTY_06037", "BVAR"
    baseline["variables"] = baseline.spec_id.map({k: "|".join(v) for k, v in M5_SPECS.items()})
    choices = pd.concat([choices, baseline], ignore_index=True)
    forecasts = read_csv(directory / "forecasts.csv")
    selected5 = forecasts[forecasts.family.eq("M5")].merge(choices[["spec_id", "candidate_id", "outcome", "horizon"]].drop_duplicates(),
        on=["spec_id", "candidate_id", "outcome", "horizon"], how="inner", validate="many_to_one")
    # M7 remains the complete unranked sensitivity; no winner map is created.
    references = pd.concat([selected5, forecasts[forecasts.family.eq("M7")]], ignore_index=True)
    references["estimator"] = "BVAR"
    references["job_role"] = np.where(references.family.eq("M7"), "unranked_sensitivity", "frozen_policy_reproduction")
    verification = _verify_finance_forecasts(references, {"finance_m5": p5, "finance_m7": p7}, config)
    verification["published_binding"] = _bind_published_finance(root, directory, config, frozen)
    dump(staging / "finance_reference_verification.json", verification)
    failures = read_csv(directory / "failures.csv")
    return {"finance_m5": p5, "finance_m7": p7}, choices, references, failures


def _reference_schedule(records, policies, panels, config):
    records = records.copy()
    policies = policies.copy()
    records["original_spec_id"], policies["original_spec_id"] = records.spec_id, policies.spec_id
    records["spec_id"] = records.apply(_spec_id, axis=1)
    policies["spec_id"] = policies.apply(_spec_id, axis=1)
    policies["policy_id"] = policies.apply(_policy_id, axis=1)
    records["input_variant"] = _variant(records)
    records["origin_month"] = records.origin
    records["job_role"] = np.where(records.family.eq("M7"), "unranked_sensitivity", "frozen_policy_reproduction")
    # Retain one native estimate when multiple policies use the same model.
    keys = JOB_KEYS + ["outcome"]
    if records.groupby(keys, dropna=False).predicted.nunique().gt(1).any():
        raise ValueError("Frozen policies disagree on an identical forecast job.")
    records = records.drop_duplicates(keys).sort_values(keys).reset_index(drop=True)
    if not np.isfinite(records.predicted).all():
        raise ValueError("A scheduled reference forecast must be finite.")
    windows = {x["window_id"]: x["months"] or 0 for x in config["windows"]}
    records["window_months"] = records.window_id.map(windows)
    specs = records[["spec_id", "original_spec_id", "candidate_id", "family", "variables", "lag", "prior_lambda", "window_months",
                     "estimator", "rate_mode", "rate_prior_mean", "seasonal"]].drop_duplicates()
    if specs.spec_id.duplicated().any():
        raise ValueError("One native specification ID has conflicting settings.")
    specs = specs.rename(columns={"lag": "lags", "prior_lambda": "lambda", "estimator": "model_type"})
    specs["model_type"] = specs.model_type.replace({"AR3": "AR"})
    # NAIVE has no dynamic coefficients; preserve the Python lag-zero marker.
    specs["python_lag"] = specs.lags
    specs["seasonal"] = specs.seasonal.astype(int)
    specs["study"], specs["holdback"], specs["minimum_responses"] = "tuning", config["common_holdback"], config["minimum_response_rows"]
    jobs = records.groupby(JOB_KEYS, sort=True, dropna=False).agg(
        train_start=("train_start", "first"), outcomes=("outcome", lambda x: "|".join(sorted(x))),
        job_role=("job_role", "first")).reset_index()
    jobs.insert(0, "job_id", np.arange(1, len(jobs) + 1).astype(str))
    jobs["source_phase"], jobs["reference_target_date"] = "", ""
    jobs["issue_month"] = config["as_of"][:7]
    records = records.merge(jobs[JOB_KEYS + ["job_id"]], on=JOB_KEYS, validate="many_to_one")
    references = records.rename(columns={"predicted": "forecast", "origin_value": "origin_level", "response_rows": "n_train",
                                          "spectral_radius": "companion_radius", "estimator": "model"})
    references["model"] = references.model.replace({"AR3": "AR"})
    references["actual_train_start"] = references.train_start
    references["lags"] = references.lag
    references["n_raw"] = references.apply(lambda x: pd.Period(x.origin, "M").ordinal - pd.Period(x.train_start, "M").ordinal + 1, axis=1)
    references["response_start"] = references.train_start.map(lambda x: str(pd.Period(x, "M") + config["common_holdback"] + 1))
    reference_cols = ["job_id", "outcome", "forecast", "actual", "origin_level", "n_train", "companion_radius", "model",
                      "geo_level", "geo_id", "spec_id", "candidate_id", "phase", "origin_month", "target_month", "horizon",
                      "input_variant", "train_start", "actual_train_start", "response_start", "stable", "job_role",
                      "lags", "window_months", "prior_lambda", "rate_mode", "rate_prior_mean", "seasonal", "n_raw"]
    reference = references[reference_cols].copy()
    reference["seasonal"] = reference.seasonal.astype(int)
    policy_map = policies[["policy_id"] + REQUEST_KEYS + ["original_spec_id"]].merge(records[REQUEST_KEYS + ["original_spec_id", "phase", "origin_month", "job_id"]],
        on=REQUEST_KEYS + ["original_spec_id"], how="inner", validate="many_to_many")
    policy_map = policy_map[["policy_id", "job_id", "outcome", "phase", "origin_month"]].drop_duplicates()
    exclusions, unavailable = [], []
    grouped = {key: frame for key, frame in records.groupby(["geo_level", "geo_id", "spec_id", "outcome", "horizon"], sort=False)}
    for idx, policy in policies.iterrows():
        matched = grouped.get((policy.geo_level, policy.geo_id, policy.spec_id, policy.outcome, policy.horizon), records.iloc[:0])
        if policy.family == "M5":
            panel = panels[("county", "COUNTY_06037", "finance_m5")]
            # Financing uses a common complete origin for all M5 controls.
            end = panel[list(set().union(*map(set, M5_SPECS.values())))].dropna().index.max()
        else:
            panel = panels[(policy.geo_level, policy.geo_id, "observed")]
            end = current_origin(panel, policy.outcome)
        expected = [("validation", x) for x in config["validation_origins"]] + [("assessment", x) for x in config["assessment_origins"]]
        expected.append(("current", str(end) if end is not None else ""))
        for phase, origin in expected:
            if ((matched.phase == phase) & (matched.origin == origin)).any():
                continue
            reason = "Frozen Python fit unavailable; see source failure audit."
            variant = "finance_m5" if policy.family == "M5" else "current_macro" if phase == "current" else "observed"
            if origin:
                try:
                    use = panels[(policy.geo_level, policy.geo_id, variant)]
                    window = next(w for w in config["windows"] if w["window_id"] == policy.window_id)
                    start = training_start(use, policy.variables.split("|"), pd.Period(origin, "M"), window)
                    prepare_design(use, policy.variables.split("|"), start, origin, lag=max(1, int(policy.lag)),
                        holdback=config["common_holdback"], minimum_responses=config["minimum_response_rows"],
                        rate_mode=policy.rate_mode, seasonal=bool(policy.seasonal))
                except (ValueError, KeyError, np.linalg.LinAlgError) as exc:
                    reason = str(exc)
            if phase == "validation":
                raise ValueError(f"A frozen selected policy lacks its required validation forecast: {policy.policy_id}/{origin}")
            exclusions.append(dict(geo_level=policy.geo_level, geo_id=policy.geo_id, spec_id=policy.spec_id,
                candidate_id=policy.candidate_id, phase=phase, origin_month=origin, horizon=int(policy.horizon), outcome=policy.outcome,
                input_variant=variant,
                policy_role=policy.policy_role, reason=reason))
        current = matched[matched.phase.eq("current")]
        available = len(current) == 1 and bool(current.iloc[0].stable) and np.isfinite(current.iloc[0].predicted)
        reason = "" if available else "missing_current_fit" if current.empty else "unstable_current_dynamics"
        policies.loc[idx, "current_available"] = bool(available)
        policies.loc[idx, "reason"] = reason
        if not available:
            unavailable.append(dict(policy_id=policy.policy_id, policy_role=policy.policy_role, geo_level=policy.geo_level,
                geo_id=policy.geo_id, outcome=policy.outcome, horizon=int(policy.horizon), spec_id=policy.spec_id,
                current_available=False, reason=reason, origin_month=str(end) if end is not None else "",
                companion_radius=float(current.iloc[0].spectral_radius) if len(current) else None))
    return specs, jobs, reference, policies, policy_map, pd.DataFrame(exclusions, columns=EXCLUSION_COLUMNS), pd.DataFrame(unavailable)


def export(root=ROOT, *, config_path=None, run_dir=None, output_dir=None, geo_level=None, geo_id=None, replace=False):
    root = Path(root).resolve()
    config_path = Path(config_path or root / "config/forecasting_tuning.json").resolve()
    config = read_json(config_path)
    validate_config(config)
    run_dir = Path(run_dir or root / config["output_directory"]).resolve()
    destination = Path(output_dir or run_dir / "stata_input").resolve()
    output_root = (root / "output").resolve()
    if not destination.is_relative_to(output_root) or destination == output_root:
        raise ValueError("Generated Stata inputs must be beneath this project's output/ directory.")
    if (geo_level or geo_id) and output_dir is None:
        raise ValueError("Filtered exports require a separate explicit --output-dir; do not replace the full handoff.")
    if geo_id and (not geo_level or not geo_id.startswith("COUNTY_" if geo_level == "county" else "ZIP_")):
        raise ValueError("--geo-id requires its matching --geo-level.")
    if destination.exists() and (not replace or not (destination / "input_manifest.json").is_file()
                                 or read_json(destination / "input_manifest.json").get("contract_version") != CONTRACT_VERSION):
        raise ValueError("Output already exists; use another output directory, or --replace for an existing tuned handoff.")
    database = root / "database/housing.duckdb"
    canonical, source_hash, config_hash, summary = verify_run(run_dir, config, database)
    frozen = {}
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".stata_tuned_export_", dir=destination.parent) as tmp:
        staging = Path(tmp) / "stata_input"
        (staging / "data").mkdir(parents=True)
        all_panels, policies, references, panel_hashes, overlay_audits = {}, [], [], {}, []
        finance_excluded = []
        layer = load_layer(database, root / "config/forecasting_interpolation.json")
        _frame_csv(staging / "approved_macro_layer.csv", layer)
        for level in ([geo_level] if geo_level else ["county", "zip"]):
            loaded, choices, frames, hashes = _load_core(root, run_dir, staging, config, summary, source_hash, config_hash, level, geo_id, frozen)
            panels = {gid: p for gid, p in loaded.items() if gid in hashes}
            if not panels:
                continue
            policies.append(choices)
            references.extend(frames)
            panel_hashes.update({f"{level}/{gid}/observed": value for gid, value in hashes.items()})
            for gid, panel in panels.items():
                aliases = final_county.ALIASES if level == "county" else final_zip.ALIASES
                overlaid, audit = overlay_panel(panel, gid, aliases, pd.Period(config["as_of"][:7], "M"), layer)
                all_panels[(level, gid, "observed")] = panel
                all_panels[(level, gid, "current_macro")] = overlaid
                overlay_audits.append(audit)
                panel_hashes[f"{level}/{gid}/current_macro"] = panel_fingerprint(overlaid)
        if not geo_level or (geo_level == "county" and geo_id in (None, "COUNTY_06037")):
            finance_panels, choices, forecasts, failures = _load_finance(root, run_dir, staging, config, frozen)
            policies.append(choices)
            references.append(forecasts)
            _frame_csv(staging / "finance_failure_audit.csv", failures)
            for failed in failures[failures.family.eq("M7")].to_dict("records"):
                failed["original_spec_id"] = failed["spec_id"]
                native_spec = _spec_id(failed)
                for outcome in ["p", "s"]:
                    for horizon in config["horizons"]:
                        finance_excluded.append(dict(geo_level="county", geo_id="COUNTY_06037", spec_id=native_spec,
                            candidate_id=failed["candidate_id"], phase=failed["phase"], origin_month=failed["origin"],
                            horizon=horizon, outcome=outcome, input_variant="finance_m7", policy_role="unranked_sensitivity", reason=failed["reason"]))
            for variant, panel in finance_panels.items():
                all_panels[("county", "COUNTY_06037", variant)] = panel
                panel_hashes[f"county/COUNTY_06037/{variant}"] = panel_fingerprint(panel)
        if not references:
            raise ValueError("No eligible frozen forecasts match the requested geography.")
        records = pd.concat(references, ignore_index=True)
        policy_frame = pd.concat(policies, ignore_index=True)
        specs, jobs, reference, policy_frame, policy_map, excluded, unavailable = _reference_schedule(records, policy_frame, all_panels, config)
        if finance_excluded:
            excluded = pd.concat([excluded, pd.DataFrame(finance_excluded, columns=EXCLUSION_COLUMNS)], ignore_index=True)
        flat = []
        for (level, gid, variant), panel in sorted(all_panels.items()):
            part = panel.copy()
            part.insert(0, "month", part.index.astype(str))
            part.insert(0, "input_variant", variant)
            part.insert(0, "geo_id", gid)
            part.insert(0, "geo_level", level)
            flat.append(part.reset_index(drop=True))
        panel = pd.concat(flat, ignore_index=True)
        aliases = sorted(set(panel.columns) - {"geo_level", "geo_id", "input_variant", "month"})
        variable_ids = final_county.ALIASES | final_zip.ALIASES | PAYMENT_VARIABLES | {"debt": DEBT_VARIABLE}
        contract = pd.DataFrame([dict(alias=a, transform="level" if a in {"m", "u", "cu"} else "logdiff100",
            variable_id=variable_ids.get(a, a), rate_difference_override="m[t]-m[t-1]" if a == "m" else "",
            inverse="origin_rate+cumulative_predicted_changes when rate_mode=difference" if a == "m" else "identity" if a in {"u", "cu"} else "origin_level*exp(cumulative_growth/100)",
            missing_policy="reject internal gaps; only explicit current_macro variant may contain approved macro estimates") for a in aliases])
        _frame_csv(staging / "data/model_panel.csv", panel)
        _frame_csv(staging / "data/variable_contract.csv", contract)
        _frame_csv(staging / "model_specifications.csv", specs.sort_values("spec_id"))
        _frame_csv(staging / "forecast_jobs.csv", jobs)
        _frame_csv(staging / "python_reference_forecasts.csv", reference)
        _frame_csv(staging / "policy_selection.csv", policy_frame)
        _frame_csv(staging / "selected_models.csv", policy_frame[policy_frame.policy_role.eq("core_primary")])
        _frame_csv(staging / "finance_selected_models.csv", policy_frame[policy_frame.policy_role.str.startswith("m5_")])
        _frame_csv(staging / "policy_job_map.csv", policy_map)
        _frame_csv(staging / "excluded_jobs.csv", excluded)
        _frame_csv(staging / "current_unavailable.csv", unavailable, ["policy_id", "policy_role", "geo_level", "geo_id", "outcome", "horizon",
            "spec_id", "current_available", "reason", "origin_month", "companion_radius"])
        _frame_csv(staging / "macro_overlay_audit.csv", pd.concat(overlay_audits, ignore_index=True) if overlay_audits else pd.DataFrame())
        expected_origins = [dict(scope=scope, phase=phase, origin_month=origin)
            for scope in ["core", "finance_m5"] for phase in ["validation", "assessment"]
            for origin in config[phase + "_origins"]]
        expected_origins += [dict(scope="finance_m7", phase="exploratory", origin_month=origin) for origin in M7_ORIGINS]
        _frame_csv(staging / "expected_origins.csv", pd.DataFrame(expected_origins))
        historical = reference[reference.phase.isin(["validation", "assessment", "exploratory"]) & np.isfinite(reference.actual)].copy()
        historical["error"] = historical.forecast - historical.actual
        scores = historical.groupby(["geo_level", "geo_id", "spec_id", "outcome", "horizon", "phase", "input_variant"], sort=True).agg(
            n=("error", "size"), rmse=("error", lambda x: float(np.sqrt(np.mean(x ** 2)))), mae=("error", lambda x: float(np.mean(np.abs(x)))),
            unstable_share=("companion_radius", lambda x: float((x >= 1).mean()))).reset_index()
        _frame_csv(staging / "python_reference_performance.csv", scores)
        shutil.copyfile(config_path, staging / "resolved_tuning_config.json")
        dictionary = root / "stata/tuning_contract_dictionary.csv"
        if dictionary.is_file():
            shutil.copyfile(dictionary, staging / dictionary.name)
        dump(staging / "transformation_log.json", dict(raw_source="fresh live DuckDB only", inputs="observed levels preserved with provenance",
            transforms=contract.to_dict("records"), holdback=config["common_holdback"], seasonal="11 response-month indicators February–December; January omitted",
            prior="fixed OLS covariance Minnesota; lambda scales dynamic coefficients only; deterministic prior SD=10*equation residual SD",
            rate_prior="level 1 or .95; first difference zero", inverse_rate_difference="origin rate plus cumulative changes",
            selection="Frozen Python validation-only selections; native Stata re-estimates scheduled models, no native grid optimizer",
            current_unstable="Retained in all forecasts for diagnostics; not usable as selected current forecasts"))
        if identity(database) != canonical or code_fingerprint() != source_hash:
            raise ValueError("Live canonical inputs or forecasting code changed during export.")
        hashes = {p.relative_to(staging).as_posix(): sha256(p) for p in sorted(staging.rglob("*")) if p.is_file()}
        bundle = hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        pd.DataFrame([dict(contract_version=CONTRACT_VERSION, input_bundle_sha256=bundle)]).to_csv(staging / "run_contract.csv", index=False)
        hashes["run_contract.csv"] = sha256(staging / "run_contract.csv")
        manifest = dict(contract_version=CONTRACT_VERSION, generated_at_utc=datetime.now(timezone.utc).isoformat(),
            database=str(database), source="Fresh live DuckDB monthly levels; saved forecasts are fixtures only", live_database_identity=canonical,
            canonical_facts_unchanged=True, source_code_sha256=source_hash, config_sha256=config_hash,
            validation_origins=config["validation_origins"], assessment_origins=config["assessment_origins"],
            frozen_artifacts_sha256={Path(p).relative_to(root).as_posix(): h for p, h in frozen.items()},
            stata_source_sha256={p.relative_to(root).as_posix(): sha256(p) for p in sorted((root / "stata").glob("*"))
                if p.is_file() and p.suffix in {".py", ".do", ".csv"}},
            live_panel_sha256=panel_hashes, input_bundle_sha256=bundle,
            files=hashes, scope=dict(geo_level=geo_level, geo_id=geo_id), native_execution_verified=False,
            model_selection="Frozen validation-selected Python policies; no native retuning or later/current selection",
            jobs=len(jobs), reference_forecasts=len(reference), primary_choices=int(policy_frame.policy_role.eq("core_primary").sum()),
            unavailable_primary_current=int((policy_frame.policy_role.eq("core_primary") & ~policy_frame.current_available.astype(bool)).sum()),
            exclusions=len(excluded), m7_status="unranked sensitivity, no selected winner", m6_status="not estimated; input coverage audit only")
        dump(staging / "input_manifest.json", manifest)
        if destination.exists():
            # The resolved path was constrained to output/, and the exact old
            # contract marker was checked above. Preserve its inputs for audit.
            previous = destination.with_name(destination.name + ".previous-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
            destination.rename(previous)
        staging.rename(destination)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--geo-level", choices=["county", "zip"])
    parser.add_argument("--geo-id")
    parser.add_argument("--replace", action="store_true", help="Preserve the prior verified tuned input directory under a dated name before replacing it.")
    args = parser.parse_args()
    result = export(args.root, config_path=args.config, run_dir=args.run_dir, output_dir=args.output_dir,
                    geo_level=args.geo_level, geo_id=args.geo_id, replace=args.replace)
    print(json.dumps({key: result[key] for key in ["contract_version", "jobs", "reference_forecasts", "primary_choices",
        "unavailable_primary_current", "exclusions", "native_execution_verified", "input_bundle_sha256"]}, indent=2))


if __name__ == "__main__":
    main()
