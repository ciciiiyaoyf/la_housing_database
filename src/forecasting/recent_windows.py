"""Window and scoring rules for the separately dated recent-history experiment.

The helpers never load data or repair gaps. Historical comparisons keep the
forecast dates fixed while changing the permitted training prefix. Later scores
are deliberately rejected by the validation-ranking API.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

import numpy as np
import pandas as pd


GROUP_KEYS = [
    "geo_level", "geo_id", "cohort", "family", "spec_id", "window_id",
    "estimator", "outcome", "horizon", "phase",
]
CHOICE_KEYS = ["geo_level", "geo_id", "outcome", "horizon"]
CANDIDATE_KEYS = [
    "geo_level", "geo_id", "cohort", "spec_id", "window_id", "estimator",
    "outcome", "horizon",
]
SCORE_COLUMNS = GROUP_KEYS + [
    "n", "expected_origins", "origins", "expected_origin_months",
    "complete_origin_cohort", "complete_fixed_origins", "rmse", "mae",
    "directional_accuracy", "stable_all", "stable_forecast_count",
    "unstable_forecast_count", "train_start_min", "train_start_max",
    "train_end_min", "train_end_max", "train_start_by_origin",
    "level_months_min", "level_months_max", "variables", "window_months",
    "primary_outcome_cohort",
]


def training_start(panel, variables, origin, windowcfg):
    """Return the declared training start, without dropping an internal gap.

    A rolling window is a maximum number of monthly levels, including its
    origin. If a required input starts later, the actual history is shorter;
    the fitting kernel must still enforce the minimum response count. The
    returned start and actual response count belong in every forecast record.
    """
    if not isinstance(panel.index, pd.PeriodIndex) or panel.index.freqstr != "M":
        raise ValueError("Model panel requires a monthly PeriodIndex")
    if panel.index.duplicated().any():
        raise ValueError("Duplicate model-panel month")
    if not variables or len(set(variables)) != len(variables):
        raise ValueError("Variables must be a nonempty unique sequence")
    absent = [v for v in variables if v not in panel or not panel[v].notna().any()]
    if absent:
        raise ValueError("required_series_absent=" + "|".join(absent))
    origin = pd.Period(origin, "M")
    floor = pd.Period(windowcfg.get("floor", "2015-01"), "M")
    months = windowcfg.get("months")
    if months is not None and (
        isinstance(months, bool) or not isinstance(months, (int, np.integer)) or months < 1
    ):
        raise ValueError("Window months must be a positive integer or None")
    starts = [floor] + [panel[v].first_valid_index() for v in variables]
    if months is not None:
        starts.append(origin - (int(months) - 1))
    start = max(starts)
    if start > origin:
        raise ValueError("forecast_origin_before_training_start")
    return start


def _origins(config, phase):
    values = config[phase + "_origins"]
    if not isinstance(values, Sequence) or isinstance(values, str) or not values:
        raise ValueError("Each assessment phase requires explicit origin dates")
    months = [str(pd.Period(v, "M")) for v in values]
    if len(set(months)) != len(months):
        raise ValueError("Duplicate configured forecast origin")
    return sorted(months)


def _booleans(series):
    if not series.map(lambda x: isinstance(x, (bool, np.bool_))).all():
        raise ValueError("Stability flags must be explicit booleans")
    return series.astype(bool)


def aggregate_scores(forecasts, config):
    """Calculate complete matched-origin errors, retaining rolling starts.

    Current forecasts are not accuracy observations. Missing/nonfinite outcomes
    reduce n and fail completeness; they are never assigned a zero error.
    """
    if forecasts.empty:
        return pd.DataFrame(columns=SCORE_COLUMNS)
    required = GROUP_KEYS + ["origin", "train_start", "train_end", "predicted", "actual", "stable"]
    missing = sorted(set(required).difference(forecasts.columns))
    if missing:
        raise ValueError("Missing forecast columns: " + "|".join(missing))
    unknown = set(forecasts.phase).difference({"validation", "assessment", "current"})
    if unknown:
        raise ValueError("Unsupported scoring phases: " + "|".join(sorted(unknown)))
    frame = forecasts[forecasts.phase.isin(["validation", "assessment"])].copy()
    if frame.empty:
        return pd.DataFrame(columns=SCORE_COLUMNS)
    for name in ["origin", "train_start", "train_end"]:
        frame[name] = frame[name].map(lambda v: str(pd.Period(v, "M")))
    if frame.duplicated(GROUP_KEYS + ["origin"]).any():
        raise ValueError("Duplicate candidate/phase/origin forecast")
    if not frame.train_end.eq(frame.origin).all():
        raise ValueError("Historical training must end at its forecast origin")
    if frame.train_start.gt(frame.origin).any():
        raise ValueError("Historical training starts after its forecast origin")
    frame["stable"] = _booleans(frame.stable)
    for name in ["predicted", "actual"]:
        frame[name] = pd.to_numeric(frame[name], errors="raise")
    # Different model inputs must never change the observed comparison target.
    actuals = frame[np.isfinite(frame.actual)]
    actual_keys = ["geo_level", "geo_id", "outcome", "horizon", "origin"]
    if (actuals.groupby(actual_keys).actual.nunique() > 1).any():
        raise ValueError("Candidate models disagree on the actual target value")
    rows = []
    for keys, all_rows in frame.groupby(GROUP_KEYS, dropna=False, sort=True):
        record = dict(zip(GROUP_KEYS, keys))
        expected = _origins(config, record["phase"])
        use = all_rows[np.isfinite(all_rows.predicted) & np.isfinite(all_rows.actual)].copy()
        origins = sorted(use.origin.tolist())
        errors = use.predicted - use.actual
        n = len(use)
        complete = origins == expected
        starts = all_rows.sort_values("origin")
        levels = starts.apply(
            lambda r: pd.Period(r.origin, "M").ordinal - pd.Period(r.train_start, "M").ordinal + 1,
            axis=1,
        )
        direction = np.nan
        if n and "origin_value" in use and np.isfinite(use.origin_value).all():
            direction = float((np.sign(use.predicted - use.origin_value) == np.sign(use.actual - use.origin_value)).mean())
        variables = all_rows.variables.iloc[0] if "variables" in all_rows else ""
        if "variables" in all_rows and all_rows.variables.nunique(dropna=False) != 1:
            raise ValueError("A candidate changes variables across its origins")
        months = all_rows.window_months.iloc[0] if "window_months" in all_rows else np.nan
        if "window_months" in all_rows and all_rows.window_months.nunique(dropna=False) != 1:
            raise ValueError("A candidate changes window policy across its origins")
        record.update(
            n=n, expected_origins=len(expected), origins="|".join(origins),
            expected_origin_months="|".join(expected),
            complete_origin_cohort=complete, complete_fixed_origins=complete,
            rmse=float(np.sqrt(np.mean(errors**2))) if n else np.nan,
            mae=float(np.mean(np.abs(errors))) if n else np.nan,
            directional_accuracy=direction,
            stable_all=bool(n and use.stable.all()),
            stable_forecast_count=int(use.stable.sum()),
            unstable_forecast_count=int((~use.stable).sum()),
            train_start_min=starts.train_start.min(), train_start_max=starts.train_start.max(),
            train_end_min=starts.train_end.min(), train_end_max=starts.train_end.max(),
            train_start_by_origin=json.dumps(dict(zip(starts.origin, starts.train_start)), sort_keys=True),
            level_months_min=int(levels.min()), level_months_max=int(levels.max()),
            variables=variables, window_months=months,
            primary_outcome_cohort=(record["cohort"] == "price_rent") if record["outcome"] == "r" else (record["cohort"] != "price_rent"),
        )
        rows.append(record)
    return pd.DataFrame(rows, columns=SCORE_COLUMNS)


def rank_validation(scores):
    """Rank complete stable candidates; assessment/current inputs are rejected.

    The caller explicitly controls family scope (for example M7 exclusion).
    Rank is RMSE, then MAE, then simpler estimator, then the declared window
    order full/60/48 and deterministic specification identifiers.
    """
    if scores.empty:
        return scores.assign(validation_rank=pd.Series(dtype="int64"))
    if not scores.phase.eq("validation").all():
        raise ValueError("rank_validation accepts validation scores only")
    required = set(CANDIDATE_KEYS + ["rmse", "mae", "complete_origin_cohort", "stable_all"])
    missing = sorted(required.difference(scores.columns))
    if missing:
        raise ValueError("Missing validation score columns: " + "|".join(missing))
    if scores.duplicated(CANDIDATE_KEYS).any():
        raise ValueError("Duplicate validation candidate")
    eligible = scores[
        _booleans(scores.complete_origin_cohort) & _booleans(scores.stable_all)
        & np.isfinite(scores.rmse) & np.isfinite(scores.mae)
    ].copy()
    if "primary_outcome_cohort" in eligible:
        eligible = eligible[_booleans(eligible.primary_outcome_cohort)].copy()
    if eligible.empty:
        return eligible.assign(validation_rank=pd.Series(dtype="int64"))
    if "origins" in eligible and (eligible.groupby(CHOICE_KEYS).origins.nunique() > 1).any():
        raise ValueError("Validation candidates have different forecast origins")
    eligible["_complexity"] = eligible.estimator.map({"NAIVE": 0, "AR3": 1, "BVAR": 2}).fillna(3)
    eligible["_window_order"] = eligible.window_id.map({"full": 0, "rolling60": 1, "rolling48": 2}).fillna(3)
    eligible = eligible.sort_values(
        CHOICE_KEYS + ["rmse", "mae", "_complexity", "_window_order", "spec_id", "estimator"], kind="stable"
    )
    eligible["validation_rank"] = eligible.groupby(CHOICE_KEYS).cumcount() + 1
    return eligible.drop(columns=["_complexity", "_window_order"]).reset_index(drop=True)


def choose_current(ranked, current_status):
    """Choose the first validation-ranked candidate with a usable current fit.

    Current status contains CANDIDATE_KEYS plus boolean ``available`` and
    ``stable``. An optional predicted point must be finite. No current error or
    later-assessment score is consulted. Blocked groups retain their top-ranked
    policy as an explicit unavailable record, rather than fabricate a forecast.
    """
    if ranked.empty:
        return ranked.assign(current_usable=pd.Series(dtype="bool"))
    if not ranked.phase.eq("validation").all():
        raise ValueError("Current selection requires validation rankings only")
    required = set(CANDIDATE_KEYS + ["available", "stable"])
    missing = sorted(required.difference(current_status.columns))
    if missing:
        raise ValueError("Missing current status columns: " + "|".join(missing))
    if current_status.duplicated(CANDIDATE_KEYS).any():
        raise ValueError("Duplicate current candidate status")
    current = current_status.copy()
    current["_usable"] = _booleans(current.available) & _booleans(current.stable)
    if "predicted" in current:
        current["_usable"] &= np.isfinite(current.predicted)
    current = current.rename(columns={c: "current_" + c for c in current.columns if c not in CANDIDATE_KEYS})
    joined = ranked.merge(current, on=CANDIDATE_KEYS, how="left", validate="one_to_one")
    rows = []
    for _, group in joined.groupby(CHOICE_KEYS, sort=True):
        group = group.sort_values("validation_rank")
        usable = group[group.current__usable.eq(True)]
        row = (usable.iloc[0] if len(usable) else group.iloc[0]).to_dict()
        row.update(current_usable=bool(len(usable)),
                   current_selection_status="available_stable" if len(usable) else "blocked_no_feasible_ranked_candidate",
                   validation_fallback_used=bool(len(usable) and row["validation_rank"] > 1))
        rows.append(row)
    return pd.DataFrame(rows).drop(columns="current__usable")
