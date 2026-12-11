"""Protect fixed-pair report comparisons from changing samples or hindsight."""
import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from src.forecasting.recent_evidence import build_joint_review, _verified_run_sources
from src.forecasting.recent_windows import aggregate_scores


CONFIG = {"validation_origins": ["2023-01", "2023-04"], "assessment_origins": ["2025-03", "2025-06"]}


def forecasts():
    rows = []
    for geo in ("COUNTY_06037", "COUNTY_06059"):
        for family in ("M1", "M3"):
            for window, window_months in (("full", None), ("rolling60", 60), ("rolling48", 48)):
                for phase, origins in [*[(p, CONFIG[p+"_origins"]) for p in ("validation", "assessment")], ("current", ["2026-10"])]:
                    for origin in origins:
                        error = ({"full": 1, "rolling60": 3, "rolling48": 4}[window] if phase == "validation"
                                 else {"full": 10, "rolling60": 2, "rolling48": 3}[window])
                        error += 5 if family == "M3" else 0
                        rows.append(dict(
                            geo_level="county", geo_id=geo, cohort="price_only", family=family,
                            spec_id="county_"+family, window_id=window, estimator="BVAR", outcome="p", horizon=3,
                            phase=phase, origin=origin, train_start="2015-01" if window == "full" else str(pd.Period(origin, "M")-(window_months-1)),
                            train_end=origin, predicted=float(100+error), actual=100 if phase != "current" else np.nan,
                            stable=True, variables="p|i", window_months=window_months, origin_value=100,
                            target_month=str(pd.Period(origin, "M")+3), level_months=48, response_rows=41,
                        ))
    return pd.DataFrame(rows)


def review(frame):
    return build_joint_review(aggregate_scores(frame, CONFIG), frame)


def test_later_errors_and_instability_cannot_replace_validation_pair():
    frame = forecasts()
    bad_later = frame.phase.eq("assessment") & frame.family.eq("M1") & frame.window_id.eq("full")
    frame.loc[bad_later, "stable"] = False
    frame.loc[bad_later, "predicted"] = 1000
    candidates, winners, cohorts = review(frame)
    result = winners.iloc[0]
    assert result.validation_selected_model == "M1"
    assert result.validation_selected_window == "full"
    assert result.validation_rmse == 1
    assert result.selected_later_rmse == 900
    assert result.selected_later_stable == 0
    assert result.later_best_model == "M1"
    assert result.later_best_window == "rolling60"
    assert result.later_best_rmse == 2
    assert not result.assessment_used_for_selection


def test_current_unstable_pair_stays_historical_winner_when_cohort_has_fallback():
    frame = forecasts()
    frame.loc[frame.phase.eq("current") & frame.family.eq("M1") & frame.window_id.eq("full"), "stable"] = False
    _, winners, cohorts = review(frame)
    result = winners.iloc[0]
    assert result.locations == 2
    assert result.validation_selected_model == "M1"
    assert result.validation_selected_window == "full"
    assert result.selected_current_usable == 0
    assert set(result.selected_current_blocked.split("|")) == {"COUNTY_06037", "COUNTY_06059"}


def test_missing_window_location_is_removed_from_every_comparison():
    frame = forecasts()
    frame = frame.loc[~(frame.geo_id.eq("COUNTY_06059") & frame.phase.eq("current") & frame.window_id.eq("rolling48"))]
    frame.loc[frame.geo_id.eq("COUNTY_06059") & frame.phase.eq("validation"), "predicted"] += 500
    candidates, winners, cohorts = review(frame)
    assert cohorts.iloc[0].geography_ids == "COUNTY_06037"
    assert candidates.locations.eq(1).all()
    assert candidates.observed_locations.eq(1).all()
    assert winners.iloc[0].validation_rmse == 1


def test_incomplete_competing_pair_cannot_win_on_a_smaller_location_sample():
    frame = forecasts()
    # M1 full establishes the shared cohort. A tempting M3 recent score lacks
    # an Orange later origin; its smaller-sample median must not be compared.
    frame.loc[frame.family.eq("M3") & frame.window_id.eq("rolling60") & frame.phase.eq("validation"), "predicted"] = 100.5
    frame = frame.loc[~(frame.geo_id.eq("COUNTY_06059") & frame.family.eq("M3") & frame.window_id.eq("rolling60")
                        & frame.phase.eq("assessment") & frame.origin.eq("2025-06"))]
    # The within-window cohort policy selects a complete M1 alternative; making
    # only the incomplete M3 current fit unavailable preserves both geographies.
    frame.loc[frame.geo_id.eq("COUNTY_06059") & frame.family.eq("M3") & frame.window_id.eq("rolling60")
              & frame.phase.eq("current"), "stable"] = False
    candidates, winners, cohorts = review(frame)
    row = candidates.loc[candidates.family.eq("M3") & candidates.window_id.eq("rolling60")].iloc[0]
    assert row.locations == 2
    assert row.assessment_complete_locations == 1
    assert not row.validation_eligible
    assert winners.iloc[0].validation_selected_model == "M1"


def test_no_change_tie_has_no_fitted_window_label():
    frame = forecasts()
    baseline = frame.loc[frame.family.eq("M1")].copy()
    baseline["family"] = baseline["estimator"] = "NAIVE"
    baseline["spec_id"] = "county_NAIVE_p"
    baseline["predicted"] = 100.5
    _, winners, _ = review(pd.concat([frame, baseline], ignore_index=True))
    result = winners.iloc[0]
    assert result.validation_selected_model == "NAIVE"
    assert result.validation_selected_window == "full"
    assert result.validation_selected_window_display == "Not applicable (all windows tie)"


def source_fixture(tmp_path):
    identity = {"canonical_rows": 12, "canonical_value_provenance_hash": "example"}
    config = {"as_of": "2026-12-10", "lag": 3}
    (tmp_path/"resolved_config.json").write_text(json.dumps(config))
    verification = {"canonical_before": identity, "canonical_after": identity, "canonical_facts_unchanged": True}
    for stage in ("inputs", "county", "zip", "finance", "summarize"):
        (tmp_path/(stage+"_verification.json")).write_text(json.dumps(verification))
    for level in ("county", "zip"):
        folder = tmp_path/level
        folder.mkdir()
        hashes = {}
        for name in ("scores.csv", "forecasts.csv"):
            path = folder/name
            path.write_text("fixture\n")
            hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        (folder/"run_manifest.json").write_text(json.dumps({"config": config, "output_sha256": hashes}))
        (folder/"live_database_identity.json").write_text(json.dumps(identity))
    return identity


def test_saved_evidence_must_match_artifact_hashes(tmp_path):
    expected = source_fixture(tmp_path)
    assert _verified_run_sources(tmp_path)[0] == expected
    (tmp_path/"county"/"scores.csv").write_text("edited\n")
    with pytest.raises(ValueError, match="checksum"):
        _verified_run_sources(tmp_path)


def test_changed_configuration_cannot_relabel_old_scores(tmp_path):
    source_fixture(tmp_path)
    config = tmp_path/"resolved_config.json"
    config.write_text(json.dumps({"as_of": "2026-12-10", "lag": 6}))
    with pytest.raises(ValueError, match="configuration differs"):
        _verified_run_sources(tmp_path)


def test_mixed_stage_identity_stops_report(tmp_path):
    source_fixture(tmp_path)
    path = tmp_path/"finance_verification.json"
    value = json.loads(path.read_text())
    value["canonical_before"] = value["canonical_after"] = {"canonical_rows": 13, "canonical_value_provenance_hash": "other"}
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="same canonical"):
        _verified_run_sources(tmp_path)
