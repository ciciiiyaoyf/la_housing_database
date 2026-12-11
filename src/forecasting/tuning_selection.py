"""Matched-origin scoring and validation-only BVAR tuning choices.

The selectors do not inspect assessment results or current availability. A
finite-only sensitivity can be requested separately from the strict stable
primary policy; it never replaces that policy implicitly.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


SCORE_KEYS = [
    "geo_level", "geo_id", "spec_id", "candidate_id", "outcome", "horizon", "phase",
]
CHOICE_KEYS = ["geo_level", "geo_id", "outcome", "horizon"]
SETTING_COLUMNS = [
    "family", "cohort", "window_id", "lag", "prior_lambda", "rate_mode",
    "rate_prior_mean", "seasonal", "estimator",
]
OPTIONAL_SETTING_COLUMNS = ["variables", "baseline", "window_months"]


def _bools(values: pd.Series, name: str) -> pd.Series:
    if not values.map(lambda value: isinstance(value, (bool, np.bool_))).all():
        raise ValueError(f"{name} must contain explicit booleans")
    return values.astype(bool)


def _expected(config, phase):
    dates = config.get(phase + "_origins")
    if not isinstance(dates, (tuple, list)) or not dates:
        raise ValueError(f"Missing {phase} forecast origins")
    values = [str(pd.Period(date, "M")) for date in dates]
    if len(set(values)) != len(values):
        raise ValueError(f"Duplicate {phase} forecast origin")
    return sorted(values)


def score_forecasts(frame: pd.DataFrame, config: dict) -> pd.DataFrame:
    """Score each complete configuration on the declared monthly origins.

    Missing/nonfinite points remain incomplete; they are never filled or given
    zero error. Current projections are deliberately excluded from accuracy.
    Observed targets must agree across candidate models at a shared origin.
    """
    if frame.empty:
        return pd.DataFrame(columns=SCORE_KEYS + SETTING_COLUMNS + [
            "n", "origins", "complete", "stable_all", "rmse", "mae",
            "max_radius", "train_start_min", "train_start_max", "q",
        ])
    required = set(SCORE_KEYS + SETTING_COLUMNS + [
        "origin", "train_start", "train_end", "predicted", "actual",
        "stable", "spectral_radius",
    ])
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise ValueError("Missing tuning forecast columns: " + "|".join(missing))
    unknown = set(frame.phase).difference({"validation", "assessment", "current"})
    if unknown:
        raise ValueError("Unknown tuning forecast phase: " + "|".join(sorted(unknown)))
    use = frame[frame.phase.isin(["validation", "assessment"])].copy()
    if use.empty:
        return score_forecasts(pd.DataFrame(), config)
    for column in ["origin", "train_start", "train_end"]:
        use[column] = use[column].map(lambda value: str(pd.Period(value, "M")))
    if use.duplicated(SCORE_KEYS + ["origin"]).any():
        raise ValueError("Duplicate tuning candidate/origin forecast")
    if not use.train_end.eq(use.origin).all() or use.train_start.gt(use.origin).any():
        raise ValueError("Training must end at its forecast origin and start no later")
    if not use.horizon.map(lambda h: isinstance(h, (int, np.integer)) and h > 0).all():
        raise ValueError("Forecast horizons must be positive integers")
    if "target_month" in use:
        target = use.apply(lambda row: str(pd.Period(row.origin, "M") + int(row.horizon)), axis=1)
        actual_target = use.target_month.map(lambda value: str(pd.Period(value, "M")))
        if not target.eq(actual_target).all():
            raise ValueError("Target month does not match origin plus horizon")
    use["stable"] = _bools(use.stable, "stable")
    use["seasonal"] = _bools(use.seasonal, "seasonal")
    for column in ["predicted", "actual", "spectral_radius"]:
        use[column] = pd.to_numeric(use[column], errors="raise")
    if (use.spectral_radius.notna() & use.spectral_radius.lt(0)).any():
        raise ValueError("Spectral radii must be nonnegative")
    if (use.stable & (~np.isfinite(use.spectral_radius) | use.spectral_radius.ge(1))).any():
        raise ValueError("Stable flag conflicts with spectral radius")
    observed = use[np.isfinite(use.actual)]
    actual_keys = CHOICE_KEYS + ["origin"]
    if (observed.groupby(actual_keys).actual.nunique() > 1).any():
        raise ValueError("Tuning candidates disagree on the observed target")
    records = []
    for key, group in use.groupby(SCORE_KEYS, sort=True, dropna=False):
        row = dict(zip(SCORE_KEYS, key))
        for column in SETTING_COLUMNS + [name for name in OPTIONAL_SETTING_COLUMNS if name in group]:
            if group[column].nunique(dropna=False) != 1:
                raise ValueError("A tuning configuration changes " + column + " across origins")
            row[column] = group[column].iloc[0]
        if "q" in group:
            if group.q.nunique(dropna=False) != 1:
                raise ValueError("A tuning configuration changes regressor count across origins")
            row["q"] = group.q.iloc[0]
        else:
            row["q"] = np.nan
        expected = _expected(config, row["phase"])
        finite = np.isfinite(group.predicted) & np.isfinite(group.actual)
        good = group[finite]
        errors = good.predicted - good.actual
        origins = sorted(good.origin.tolist())
        row.update(
            n=len(good), n_attempted=len(group), expected_n=len(expected),
            origins="|".join(origins), attempted_origins="|".join(sorted(group.origin)),
            expected_origins="|".join(expected),
            complete=bool(origins == expected and len(group) == len(expected)),
            stable_all=bool(len(group) and group.stable.all()),
            unstable_fit_count=int((~group.stable).sum()),
            rmse=float(np.sqrt(np.mean(errors ** 2))) if len(good) else np.nan,
            mae=float(np.mean(np.abs(errors))) if len(good) else np.nan,
            max_radius=float(group.spectral_radius.max()) if group.spectral_radius.notna().any() else np.nan,
            train_start_min=group.train_start.min(), train_start_max=group.train_start.max(),
            train_end_min=group.train_end.min(), train_end_max=group.train_end.max(),
            train_start_by_origin="|".join(group.sort_values("origin").apply(
                lambda r: r.origin + ":" + r.train_start, axis=1)),
        )
        if "response_rows" in group:
            row.update(response_rows_min=group.response_rows.min(), response_rows_max=group.response_rows.max())
        records.append(row)
    return pd.DataFrame(records)


def select_validation(scores: pd.DataFrame, config: dict, *, only_bvar=True,
                      require_stable=True, per_family=False) -> pd.DataFrame:
    """Return one validation winner per location/target/horizon (and family).

    Primary choices are BVAR-only and strictly stable at all origins. Calling
    with ``require_stable=False`` makes an explicitly labelled finite-only
    sensitivity. Calling with ``only_bvar=False`` permits caller-controlled
    benchmark comparisons. Neither option introduces later/current gates.
    """
    if scores.empty:
        return scores.copy()
    if "phase" not in scores or not scores.phase.eq("validation").all():
        raise ValueError("select_validation accepts validation scores only")
    required = set(SCORE_KEYS + SETTING_COLUMNS + [
        "n", "origins", "complete", "stable_all", "rmse", "mae", "max_radius",
    ])
    missing = sorted(required.difference(scores.columns))
    if missing:
        raise ValueError("Missing tuning score columns: " + "|".join(missing))
    if scores.duplicated(SCORE_KEYS).any():
        raise ValueError("Duplicate tuning score candidate")
    expected = _expected(config, "validation")
    use = scores.copy()
    use["complete"] = _bools(use.complete, "complete")
    use["stable_all"] = _bools(use.stable_all, "stable_all")
    use["seasonal"] = _bools(use.seasonal, "seasonal")
    matching = use.n.eq(len(expected)) & use.origins.eq("|".join(expected))
    if (use.complete & ~matching).any():
        raise ValueError("Complete flag conflicts with the configured validation origins")
    if (use.stable_all & (~np.isfinite(use.max_radius) | use.max_radius.ge(1))).any():
        raise ValueError("Stable score conflicts with maximum spectral radius")
    eligible = (use.complete & matching & np.isfinite(use.rmse) & np.isfinite(use.mae)
                & np.isfinite(use.max_radius) & use.max_radius.ge(0))
    if (use.loc[eligible, ["rmse", "mae"]] < 0).any().any():
        raise ValueError("Forecast error scores must be nonnegative")
    if only_bvar:
        eligible &= use.estimator.eq("BVAR")
    if require_stable:
        eligible &= use.stable_all
    use = use[eligible].copy()
    if use.empty:
        return use
    grouping = CHOICE_KEYS + (["family"] if per_family else [])
    use["_q"] = pd.to_numeric(use.q, errors="raise").fillna(use.lag) if "q" in use else use.lag
    use["_window"] = use.window_id.map({"full": 0, "rolling60": 1, "rolling48": 2}).fillna(3)
    use = use.sort_values(grouping + [
        "rmse", "mae", "_q", "lag", "seasonal", "_window", "spec_id", "candidate_id",
    ], kind="stable")
    use["eligible_candidates"] = use.groupby(grouping, dropna=False).candidate_id.transform("size")
    winners = use.groupby(grouping, sort=False, dropna=False).head(1).copy()
    winners["selection_policy"] = "strict_stable" if require_stable else "finite_only_sensitivity"
    winners["bvar_only"] = bool(only_bvar)
    winners["assessment_used_for_selection"] = False
    return winners.drop(columns=["_q", "_window"]).reset_index(drop=True)
