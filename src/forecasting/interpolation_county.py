"""County operational forecasts with the narrowly approved macro gap layer.

The frozen validation ranking remains authoritative. Current feasibility is
checked separately; post-gap errors and anchor sensitivities never rank models.
Canonical observations are read-only and only the prepared DuckDB layer may
supply the approved October 2025 estimates.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import final_county as county
from .final_core import benchmark, fit
from .payment_bvar import iterate

KEYS = ["geo_id", "outcome", "horizon"]
SCENARIOS = ("linear", "left_anchor", "right_anchor")
POSTGAP_START = pd.Period("2025-11", "M")


def _json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, default=str) + "\n", encoding="utf-8")


def _true(values):
    return values if values.dtype == bool else values.astype(str).str.lower().eq("true")


def ranked_candidates(metrics):
    """Reproduce county.select_validation, retaining the entire ranking."""
    q = metrics[metrics.phase.eq("validation") & _true(metrics.complete_origin_cohort)].copy()
    q = q[((q.outcome == "r") & (q.cohort == "price_rent")) |
          ((q.outcome != "r") & (q.cohort == "price_only"))]
    q = q[_true(q.stable_all) & _true(q.matched_AR3) & _true(q.matched_NAIVE)]
    q = q[q.origins.eq("|".join(county.VALIDATION)) & q.n.eq(5)]
    q = q[np.isfinite(q.rmse) & np.isfinite(q.mae)]
    if (q.groupby(KEYS).train_start.nunique() > 1).any():
        raise ValueError("Validation candidates have incomparable training starts")
    if q.duplicated(KEYS + ["spec_id", "estimator"]).any():
        raise ValueError("Duplicate county validation candidate")
    q["complexity"] = q.apply(lambda r: 0 if r.estimator == "NAIVE" else
        1 if r.estimator == "AR3" else 1 + 3 * len(r.variables.split("|")), axis=1)
    q = q.sort_values(["rmse", "complexity", "mae", "spec_id", "estimator"], kind="stable")
    q["validation_rank"] = q.groupby(KEYS).cumcount() + 1
    return q


def verify_frozen_ranking(ranked, selected):
    first = ranked[ranked.validation_rank.eq(1)]
    check = selected[KEYS + ["spec_id", "estimator", "rmse"]].merge(
        first[KEYS + ["spec_id", "estimator", "rmse"]], on=KEYS,
        how="outer", validate="one_to_one", suffixes=("_saved", "_ranked"), indicator=True)
    if not check._merge.eq("both").all() or not (
        check.spec_id_saved.eq(check.spec_id_ranked) &
        check.estimator_saved.eq(check.estimator_ranked)).all() or not np.isclose(
        check.rmse_saved, check.rmse_ranked, rtol=1e-12, atol=1e-9).all():
        raise ValueError("Frozen county validation ranking does not reproduce")


def verify_live_panel(saved_path, current_path):
    """Reuse scores only if they describe the exact current canonical inputs."""
    saved = pd.read_csv(saved_path, dtype={"geo_id": str, "month": str, "geo_level": str})
    current = pd.read_csv(current_path, dtype={"geo_id": str, "month": str, "geo_level": str})
    keys = ["geo_level", "geo_id", "month"]
    if saved.duplicated(keys).any() or current.duplicated(keys).any():
        raise ValueError("Duplicate canonical panel keys")
    saved, current = (x.sort_values(keys).reset_index(drop=True) for x in (saved, current))
    if list(saved.columns) != list(current.columns) or not saved[keys].equals(current[keys]):
        raise ValueError("Live/saved canonical panel coverage differs; rerun validation first")
    numeric = [c for c in saved if c not in keys]
    if not np.isclose(saved[numeric], current[numeric], rtol=1e-12, atol=1e-9, equal_nan=True).all():
        raise ValueError("Live/saved canonical values differ; rerun validation first")
    return int(saved[numeric].size)


def verify_supplied_layer(supplied, live):
    """A passed DataFrame must not bypass revalidation against live DuckDB."""
    if supplied is None:
        return live
    keys = ["geo_id", "variable_id", "observation_date"]
    if set(supplied.columns) != set(live.columns):
        raise ValueError("Supplied interpolation layer differs from live DuckDB")
    try:
        pd.testing.assert_frame_equal(
            supplied.sort_values(keys).reset_index(drop=True)[list(live.columns)],
            live.sort_values(keys).reset_index(drop=True), check_dtype=False, check_exact=True)
    except AssertionError as exc:
        raise ValueError("Supplied interpolation layer differs from live DuckDB") from exc
    return live


def paired_postgap_metrics(rows):
    """Score only identical original/fallback origins with observed outcomes."""
    keys = ["geo_id", "outcome", "selection_horizon", "origin_month", "horizon", "target_month"]
    if rows.empty:
        return pd.DataFrame()
    if rows.duplicated(keys + ["role"]).any():
        raise ValueError("Duplicate post-gap forecast comparison")
    a = rows[rows.role.eq("original_interpolated")]
    b = rows[rows.role.eq("unimputed_fallback")]
    pair = a.merge(b, on=keys, suffixes=("_original", "_fallback"), validate="one_to_one")
    pair = pair[np.isfinite(pair.actual_original) & np.isfinite(pair.actual_fallback)]
    if not np.isclose(pair.actual_original, pair.actual_fallback, equal_nan=False).all():
        raise ValueError("Paired actual values differ")
    if not pair.train_start_original.eq(pair.train_start_fallback).all():
        raise ValueError("Post-gap training starts differ")
    result = []
    for key, g in pair.groupby(["geo_id", "outcome", "selection_horizon", "horizon"]):
        eo = g.forecast_original - g.actual_original
        ef = g.forecast_fallback - g.actual_fallback
        ro, rf = float(np.sqrt(np.mean(eo ** 2))), float(np.sqrt(np.mean(ef ** 2)))
        result.append(dict(zip(["geo_id", "outcome", "selection_horizon", "horizon"], key)) |
            dict(n=len(g), origins="|".join(sorted(g.origin_month)), train_start=g.train_start_original.iloc[0],
                 original_spec_id=g.spec_id_original.iloc[0], fallback_spec_id=g.spec_id_fallback.iloc[0],
                 fallback_estimator=g.estimator_fallback.iloc[0], original_rmse=ro, fallback_rmse=rf,
                 original_mae=float(np.mean(abs(eo))), fallback_mae=float(np.mean(abs(ef))),
                 original_gain_vs_fallback_pct=100 * (1 - ro / rf) if rf else np.nan,
                 original_stable_origins=int(g.stable_original.sum()),
                 fallback_stable_origins=int(g.stable_fallback.sum()),
                 assessment_role="Post-gap revised-history diagnostic; never used for selection",
                 unstable_errors_retained=True))
    return pd.DataFrame(result)


def postgap_origins(actuals, horizon):
    """Only dates whose complete future target has actually been observed."""
    actuals = actuals.dropna()
    if actuals.empty:
        return []
    end = actuals.index.max() - int(horizon)
    if end < POSTGAP_START:
        return []
    return [o for o in pd.period_range(POSTGAP_START, end, freq="M") if o + horizon in actuals.index]


class CountyEvaluator:
    """Cache a system fit, preserving the county benchmark sample policy."""
    def __init__(self, panels, layer, *, as_of="2026-12-10", example_target="2027-03"):
        self.panels, self.layer = panels, layer
        self.as_of = pd.Timestamp(as_of)
        self.example_target = pd.Period(example_target, "M")
        self.specs = {s["spec_id"]: s for s in county.configurations()}
        self.cache, self.fit_diagnostics = {}, []

    def system(self, geo_id, spec_id, *, scenario="linear", origin=None):
        from .interpolation import overlay_panel
        cfg = self.specs[spec_id]
        raw = self.panels[geo_id]
        start, endpoint, absence = county.specification_sample(raw, cfg["variables"])
        origin = pd.Period(origin, "M") if origin is not None else endpoint
        key = (geo_id, spec_id, scenario, str(origin), str(start))
        if key in self.cache:
            return self.cache[key]
        result = dict(geo_id=geo_id, spec_id=spec_id, family=cfg["family"], scenario=scenario,
            train_start=str(start), origin_month=str(origin), variables="|".join(cfg["variables"]),
            status="failed", reason="", imputed_training_cells=0)
        try:
            if absence:
                raise ValueError(absence)
            if origin is None or origin.to_timestamp("M") > self.as_of:
                raise ValueError("Missing or unfinished system endpoint")
            if scenario == "observed":
                panel, applied = raw.copy(), pd.DataFrame()
            else:
                panel, applied = overlay_panel(raw, geo_id, county.ALIASES, origin, self.layer, scenario=scenario)
            # Inference never obtains a later anchor by dropping the calendar.
            if scenario != "observed" and origin < POSTGAP_START and raw.loc[:origin, cfg["variables"]].isna().any().any():
                raise ValueError("No future anchor may repair a historical training window")
            used = panel.loc[start:origin, cfg["variables"]]
            before = raw.loc[start:origin, cfg["variables"]]
            changed = before.isna() & used.notna()
            result["imputed_training_cells"] = int(changed.to_numpy().sum())
            model = fit(panel, cfg["variables"], start, origin, lag=3, prior_lambda=.2,
                        holdback=6, minimum_responses=36, level_vars=county.LEVEL)
            result.update(status="fitted", radius=float(model.radius), stable=bool(model.radius < 1),
                level_months=len(model.raw), response_rows=model.n, fitted=model, panel=panel,
                overlay_audit=applied)
        except (ValueError, np.linalg.LinAlgError, FloatingPointError) as exc:
            result["reason"] = str(exc)
        self.cache[key] = result
        self.fit_diagnostics.append({k: v for k, v in result.items() if k not in {"fitted", "panel", "overlay_audit"}})
        return result

    def candidate(self, row, *, scenario="linear", origin=None, max_horizon=12):
        system = self.system(row.geo_id, row.spec_id, scenario=scenario, origin=origin)
        result = {k: v for k, v in system.items() if k not in {"fitted", "panel", "overlay_audit"}}
        result.update(estimator=row.estimator, outcome=row.outcome, status="blocked_current_fit")
        if system["status"] != "fitted":
            return result
        try:
            if row.estimator == "BVAR":
                model = system["fitted"]
                prediction = iterate(model.beta, model.values, model.lag, max_horizon)
                j = model.variables.index(row.outcome)
                values = prediction[:, j]
                if row.outcome not in model.level_vars:
                    with np.errstate(over="raise", invalid="raise"):
                        values = model.base[j] * np.exp(np.cumsum(values) / 100)
                radius = model.radius
            else:
                values, radius = benchmark(system["panel"], row.outcome, system["train_start"],
                    system["origin_month"], row.estimator, max_horizon)
                # The benchmark uses its target only after the parent-system
                # completeness gate. Macro interpolation is not its predictor.
                result["imputed_training_cells"] = 0
            if not np.isfinite(values).all() or not np.isfinite(radius):
                raise ValueError("nonfinite forecast or model dynamics")
            result.update(predictions=np.asarray(values), radius=float(radius), stable=bool(radius < 1),
                status="available_stable" if radius < 1 else "unstable_current_fit",
                reason="" if radius < 1 else f"spectral_radius={radius}")
        except (ValueError, np.linalg.LinAlgError, FloatingPointError) as exc:
            result["reason"] = str(exc)
        return result


def _pick(group, evaluator, scenario):
    attempts = []
    for row in group.itertuples(index=False):
        evaluated = evaluator.candidate(row, scenario=scenario)
        attempts.append(dict(geo_id=row.geo_id, outcome=row.outcome, selection_horizon=int(row.horizon),
            scenario=scenario, validation_rank=int(row.validation_rank), spec_id=row.spec_id,
            estimator=row.estimator, validation_rmse=float(row.rmse),
            **{k: evaluated.get(k) for k in ["status", "reason", "origin_month", "radius", "imputed_training_cells"]}))
        if evaluated["status"] == "available_stable":
            return row, evaluated, attempts
    return None, None, attempts


def _forecast_row(candidate, result, horizon, role, *, selection_horizon=None, actual=np.nan):
    origin = pd.Period(result["origin_month"], "M")
    return dict(geo_level="county", geo_id=candidate.geo_id, outcome=candidate.outcome,
        selection_horizon=int(candidate.horizon if selection_horizon is None else selection_horizon),
        spec_id=candidate.spec_id, family=result["family"], estimator=candidate.estimator,
        role=role, scenario=result["scenario"], train_start=result["train_start"],
        origin_month=str(origin), horizon=int(horizon), target_month=str(origin + horizon),
        forecast=float(result["predictions"][horizon - 1]), actual=actual,
        stable=bool(result["stable"]), radius=float(result["radius"]),
        level_months=result["level_months"], response_rows=result["response_rows"],
        imputed_training_cells=result["imputed_training_cells"],
        validation_rmse=float(candidate.rmse), validation_rank=int(candidate.validation_rank))


def export_native(out, panels, forecasts, choices, layer, *, as_of):
    """Current operational point jobs, estimated natively from flagged levels."""
    native = out / "stata_input"
    (native / "data").mkdir(parents=True, exist_ok=True)
    configs = {s["spec_id"]: s for s in county.configurations()}
    jobs, refs, specifications, job_map = [], [], {}, {}
    for row in forecasts.itertuples(index=False):
        cfg = configs[row.spec_id]
        sid = row.spec_id if row.estimator == "BVAR" else f"{row.spec_id}_{row.estimator}_{row.outcome}"
        vs = cfg["variables"] if row.estimator == "BVAR" else [row.outcome]
        specifications[sid] = dict(spec_id=sid, family=cfg["family"] if row.estimator == "BVAR" else row.estimator,
            variables="|".join(vs), lags=3, **{"lambda": .2}, window_months=0,
            model_type="AR" if row.estimator == "AR3" else row.estimator)
        key = (row.geo_id, sid, row.outcome, row.origin_month, row.horizon, row.train_start)
        if key in job_map:
            continue
        identifier = 900000 + len(jobs)
        job_map[key] = identifier
        jobs.append(dict(job_id=identifier, geo_level="county", geo_id=row.geo_id, spec_id=sid,
            origin_month=row.origin_month, phase="current", horizon=row.horizon,
            train_start=row.train_start, outcomes=row.outcome, issue_month=as_of[:7],
            imputed_training_cells=row.imputed_training_cells))
        refs.append(dict(job_id=identifier, outcome=row.outcome, forecast=row.forecast))
    pd.DataFrame(jobs).to_csv(native / "forecast_jobs.csv", index=False)
    pd.DataFrame(refs).to_csv(native / "python_reference_forecasts.csv", index=False)
    pd.DataFrame(specifications.values()).to_csv(native / "model_specifications.csv", index=False)
    selected = choices[choices.operational_status.eq("available_stable")].copy()
    selected["source_spec_id"] = selected.spec_id
    selected["spec_id"] = selected.apply(lambda r: r.spec_id if r.estimator == "BVAR" else
        f"{r.spec_id}_{r.estimator}_{r.outcome}", axis=1)
    selected.rename(columns={"selection_horizon": "horizon"}).to_csv(native / "selected_models.csv", index=False)
    panel_rows = []
    for geo, panel in panels.items():
        flat = panel.copy()
        flat.insert(0, "month", flat.index.astype(str)); flat.insert(0, "geo_id", geo)
        flat.insert(0, "geo_level", "county"); panel_rows.append(flat.reset_index(drop=True))
    pd.concat(panel_rows, ignore_index=True).to_csv(out / "model_panel.csv", index=False)
    contract = pd.DataFrame([dict(alias=a, variable_id=v, transformation="level" if a in county.LEVEL else "logdiff100")
        for a, v in county.ALIASES.items()])
    contract.to_csv(out / "variable_contract.csv", index=False)
    for name in ["model_panel.csv", "variable_contract.csv"]:
        (native / "data" / name).write_bytes((out / name).read_bytes())
    layer.to_csv(native / "imputation_lineage.csv", index=False)
    _json(native / "input_manifest.json", dict(as_of=as_of, job_count=len(jobs),
        layer_fingerprint=str(layer.layer_fingerprint.iloc[0]), source_of_record="Live DuckDB canonical facts plus approved separate imputation layer",
        original_observations_unchanged=True, stata_executed=False,
        input_warning="October 2025 macro cells are estimated; native code receives explicit flagged modeling levels. No imputation uncertainty in conditional point forecasts.",
        files={p.relative_to(native).as_posix(): county.sha256(p) for p in native.rglob("*.csv")}))
    return len(jobs)


def run_county_interpolation(database, source, out, layer=None, *, as_of="2026-12-10", example_target="2027-03"):
    from .interpolation import load_layer, overlay_panel
    source, out = Path(source), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    canonical = out / "canonical_inputs"; canonical.mkdir(exist_ok=True)
    layer = verify_supplied_layer(layer, load_layer(database))
    panels, _ = county.load_inputs(database, canonical, as_of=as_of)
    compared = verify_live_panel(source / "model_panel.csv", canonical / "model_panel.csv")
    metrics = pd.read_csv(source / "metrics.csv")
    saved = pd.read_csv(source / "selected_validation_models.csv")
    ranked = ranked_candidates(metrics)
    verify_frozen_ranking(ranked, saved)
    ranked.to_csv(out / "frozen_validation_ranking.csv", index=False)
    protected = {str(p): county.sha256(p) for p in source.glob("*.csv")}
    evaluator = CountyEvaluator(panels, layer, as_of=as_of, example_target=example_target)
    march = pd.Period(example_target, "M")
    if march <= pd.Period(as_of[:7], "M"):
        raise ValueError("Example target must be in the future")

    # Check every existing M3/M8 system, including explicit unsupported/censored
    # rent cohorts. Those failures do not create new selected cohorts.
    for geo in panels:
        for cfg in county.configurations():
            if cfg["family"] in {"M3", "M8"}:
                evaluator.system(geo, cfg["spec_id"], scenario="linear")

    decisions, operational, attempts, current_comparison = [], [], [], []
    postgap, postgap_failures, coverage, sensitivity = [], [], [], []
    for key, group in ranked.groupby(KEYS, sort=True):
        group = group.sort_values("validation_rank")
        original = next(group.itertuples(index=False))
        selected, result, history = _pick(group, evaluator, "linear")
        fallback, plain, plain_history = _pick(group, evaluator, "observed")
        attempts.extend(history + plain_history)
        original_result = evaluator.candidate(original, scenario="linear")
        original_plain = evaluator.candidate(original, scenario="observed")
        decision = dict(geo_level="county", geo_id=key[0], outcome=key[1], selection_horizon=int(key[2]),
            original_spec_id=original.spec_id, original_estimator=original.estimator,
            original_validation_rmse=float(original.rmse), original_unimputed_status=original_plain["status"],
            original_unimputed_reason=original_plain["reason"], original_interpolated_status=original_result["status"],
            original_interpolated_radius=original_result.get("radius"),
            operational_status="blocked_no_stable_candidate" if selected is None else "available_stable",
            fallback_applied=selected is not None and selected.validation_rank > 1,
            frozen_validation_selection_changed=False, postgap_scores_used_for_selection=False,
            assumptions="Linear level interpolation October 2025 only; same lag/prior/start; conditional point estimates",
            issue_date=as_of, production_ready=False)
        if fallback is not None:
            decision.update(unimputed_fallback_spec_id=fallback.spec_id, unimputed_fallback_estimator=fallback.estimator,
                unimputed_fallback_validation_rank=int(fallback.validation_rank),
                unimputed_fallback_validation_rmse=float(fallback.rmse))
        if selected is not None:
            decision.update(spec_id=selected.spec_id, estimator=selected.estimator, family=result["family"],
                validation_rank=int(selected.validation_rank), validation_rmse=float(selected.rmse),
                train_start=result["train_start"], current_origin=result["origin_month"], current_radius=result["radius"],
                imputed_training_cells=result["imputed_training_cells"],
                interpolation_used=result["imputed_training_cells"] > 0,
                original_restored=original_plain["status"] != "available_stable" and selected.validation_rank == 1)
            wanted = {int(selected.horizon)}
            if selected.horizon == 12:
                wanted.add(march.ordinal - pd.Period(result["origin_month"], "M").ordinal)
            for h in sorted(wanted):
                row = _forecast_row(selected, result, h, "adopted_operational")
                row.update(issue_date=as_of, target_purpose="March illustration from 12-month policy" if
                    row["target_month"] == str(march) else "Selected standard horizon",
                    fallback_applied=decision["fallback_applied"])
                operational.append(row)
        decisions.append(decision)

        affected = original.estimator == "BVAR" and evaluator.specs[original.spec_id]["family"] in {"M3", "M8"}
        if not affected:
            continue
        # Compare current projections even when the interpolated original is
        # unstable: retain the warning, but never publish it as the active model.
        for candidate, evaluated, role in [(original, original_result, "original_interpolated"),
                                           (fallback, plain, "unimputed_fallback")]:
            if candidate is not None and evaluated is not None and "predictions" in evaluated:
                lead = march.ordinal - pd.Period(evaluated["origin_month"], "M").ordinal
                for h in sorted({int(original.horizon), lead}):
                    current_comparison.append(_forecast_row(candidate, evaluated, h, role,
                        selection_horizon=original.horizon))

        # Diagnose sensitivity to two endpoint assumptions. These are never
        # written into DuckDB or allowed to influence the adopted ranking.
        for scenario in SCENARIOS:
            evaluated = evaluator.candidate(original, scenario=scenario)
            if "predictions" in evaluated:
                lead = march.ordinal - pd.Period(evaluated["origin_month"], "M").ordinal
                for h in sorted({int(original.horizon), lead}):
                    sensitivity.append(_forecast_row(original, evaluated, h, "anchor_sensitivity"))
            else:
                postgap_failures.append(dict(geo_id=original.geo_id, outcome=original.outcome,
                    selection_horizon=int(original.horizon), phase="current_sensitivity", scenario=scenario,
                    reason=evaluated["reason"]))

        h = int(original.horizon)
        actuals = panels[original.geo_id][original.outcome].dropna()
        latest = actuals.index.max()
        valid_origins = postgap_origins(actuals, h)
        coverage.append(dict(geo_id=original.geo_id, outcome=original.outcome, selection_horizon=h,
            horizon=h, latest_actual=str(latest), expected_origin_count=len(valid_origins),
            first_origin=str(valid_origins[0]) if valid_origins else "", last_origin=str(valid_origins[-1]) if valid_origins else "",
            reason="Post-gap observed targets available" if valid_origins else "No observed post-gap 12-month target; no accuracy claim"))
        if fallback is None:
            continue
        for origin in valid_origins:
            actual = float(actuals.loc[origin + h])
            for candidate, scenario, role in [(original, "linear", "original_interpolated"),
                                               (fallback, "observed", "unimputed_fallback")]:
                evaluated = evaluator.candidate(candidate, scenario=scenario, origin=origin)
                if "predictions" not in evaluated:
                    postgap_failures.append(dict(geo_id=original.geo_id, outcome=original.outcome,
                        selection_horizon=h, phase="postgap", origin_month=str(origin), scenario=scenario,
                        role=role, reason=evaluated["reason"]))
                    continue
                postgap.append(_forecast_row(candidate, evaluated, h, role,
                    selection_horizon=original.horizon, actual=actual))

    choices = pd.DataFrame(decisions)
    current = pd.DataFrame(operational)
    checks = pd.DataFrame(attempts)
    comparison = pd.DataFrame(current_comparison)
    historical = pd.DataFrame(postgap)
    paired = paired_postgap_metrics(historical)
    sense = pd.DataFrame(sensitivity)
    choices.to_csv(out / "operational_selected_models.csv", index=False)
    current.to_csv(out / "current_forecasts.csv", index=False)
    current[current.target_month.eq(str(march))].to_csv(out / "march_2027_forecasts.csv", index=False)
    checks.to_csv(out / "candidate_attempts.csv", index=False)
    checks[checks.status.ne("available_stable")].to_csv(out / "current_failures.csv", index=False)
    comparison.to_csv(out / "current_comparison_forecasts.csv", index=False)
    historical.to_csv(out / "postgap_forecasts.csv", index=False)
    paired.to_csv(out / "postgap_matched_metrics.csv", index=False)
    pd.DataFrame(coverage).to_csv(out / "postgap_coverage.csv", index=False)
    pd.DataFrame(postgap_failures).to_csv(out / "postgap_failures.csv", index=False)
    sense.to_csv(out / "anchor_sensitivity_forecasts.csv", index=False)
    if len(sense):
        sensitivity_keys = ["geo_id", "outcome", "selection_horizon", "horizon", "target_month"]
        ranges = sense.groupby(sensitivity_keys).agg(scenarios=("scenario", "nunique"),
            minimum_forecast=("forecast", "min"), maximum_forecast=("forecast", "max"),
            stable_scenarios=("stable", "sum")).reset_index()
        linear = sense[sense.scenario.eq("linear")][sensitivity_keys + ["forecast"]].rename(columns={"forecast": "linear_forecast"})
        ranges = ranges.merge(linear, on=sensitivity_keys, validate="one_to_one")
        ranges["range_pct_of_linear"] = 100 * (ranges.maximum_forecast - ranges.minimum_forecast) / abs(ranges.linear_forecast)
        ranges.to_csv(out / "anchor_sensitivity_summary.csv", index=False)
    diagnostics = pd.DataFrame(evaluator.fit_diagnostics)
    diagnostics.to_csv(out / "fit_diagnostics.csv", index=False)
    diagnostics[diagnostics.status.ne("fitted")].to_csv(out / "failed_systems.csv", index=False)
    latest_panels, overlay_rows = {}, []
    for geo, panel in panels.items():
        copied, audit = overlay_panel(panel, geo, county.ALIASES, pd.Period(as_of[:7], "M"), layer)
        latest_panels[geo] = copied
        if len(audit):
            audit = audit.copy(); audit["model_geo_id"] = geo; overlay_rows.append(audit)
    pd.concat(overlay_rows, ignore_index=True).to_csv(out / "applied_imputation_lineage.csv", index=False)
    jobs = export_native(out, latest_panels, current, choices, layer, as_of=as_of)
    unchanged = {str(p): county.sha256(p) for p in source.glob("*.csv")} == protected
    if not unchanged:
        raise ValueError("Existing county delivery was modified")
    affected = choices.original_spec_id.str.contains("_M3_|_M8_") & choices.original_estimator.eq("BVAR")
    summary = dict(as_of=as_of, selected_cells=len(choices), available_cells=int(choices.operational_status.eq("available_stable").sum()),
        affected_original_M3_M8_choices=int(affected.sum()),
        original_restored=int(choices.get("original_restored", pd.Series(dtype=bool)).fillna(False).sum()),
        affected_original_current_status=choices.loc[affected, "original_interpolated_status"].value_counts().to_dict(),
        interpolation_used_cells=int(choices.get("interpolation_used", pd.Series(dtype=bool)).fillna(False).sum()),
        fallback_cells=int(choices.fallback_applied.sum()), active_estimator_counts=choices.estimator.value_counts().to_dict(),
        active_origin_counts=choices.current_origin.value_counts().to_dict(), current_forecast_rows=len(current),
        march_rows=int(current.target_month.eq(str(march)).sum()), native_jobs=jobs,
        paired_postgap_cells=len(paired),
        postgap_12_month_errors=int(paired.loc[paired.horizon.eq(12), "n"].sum()) if len(paired) else 0,
        postgap_12_month_cells=int(paired.horizon.eq(12).sum()) if len(paired) else 0,
        postgap_original_beats_fallback=int((paired.original_rmse < paired.fallback_rmse).sum()) if len(paired) else 0,
        live_canonical_cells_reconciled=compared, prior_files_unchanged=unchanged,
        canonical_data_modified=False, frozen_validation_choices_changed=False, postgap_scores_used_for_selection=False,
        adopted_policy="First validation-ranked complete finite stable current candidate using the approved linear layer; otherwise fallback",
        native_stata_executed=False, uncertainty="Points conditional on the filled values; imputation uncertainty not integrated",
        limitations=["Post-gap assessment is revised-history and not a real-time or untouched test.",
          "All post-gap forecasts require a November 2025 or later origin; both neighboring months must be known in the modeled information set.",
          "Twelve-month post-gap scores depend on actual target coverage: November 2026 inventory gives one error per eligible inventory cell; October-ended price/rent targets have none. Such sparse scores cannot establish reliability.",
          "Post-gap unstable finite predictions are retained in comparisons, but current unstable models are not adopted.",
          "Anchor scenarios diagnose sensitivity and never replace the approved linear layer.",
          "March active county forecasts use each target's twelve-month validation policy."])
    _json(out / "summary.json", summary)
    _json(out / "operational_policy.json", dict(as_of=as_of, source=str(source), source_sha256=protected,
        layer_fingerprint=str(layer.layer_fingerprint.iloc[0]), lag=3, prior_lambda=.2, common_holdback=6,
        frozen_validation_origins=county.VALIDATION, ranking="RMSE, complexity, MAE, specification, estimator",
        current_gate="Complete approved inputs; finite point path; own-estimator spectral radius below one",
        postgap_origins_start=str(POSTGAP_START), no_postgap_ranking=True, forecast_issue_date=as_of,
        source_vintage_warning="Current revised source histories; historical release availability not reconstructed"))
    return summary
