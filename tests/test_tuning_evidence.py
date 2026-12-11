"""Numerical summaries must compare paired locations without reselection."""
import hashlib
import json

import pandas as pd
import pytest

from src.forecasting.tuning_evidence import add_display_names, annotate_local_choices, build_summary, summarize_families, summarize_family_improvements, summarize_policy_comparison


CONFIG = {"validation_origins": ["2022-01", "2022-04"], "assessment_origins": ["2024-12"]}


def policy(values, *, family="M1", level="county"):
    rows = []
    for geo, val, later in values:
        rows.append(dict(geo_level=level, geo_id=geo, outcome="p", horizon=3, family=family,
            window_id="full", lag=3, prior_lambda=.2, rate_mode="level", rate_prior_mean=1., seasonal=False,
            origins="2022-01|2022-04", validation_n=2, assessment_n=1, validation_complete=True,
            assessment_complete=True, validation_rmse=float(val), validation_mae=float(val)*.8,
            assessment_rmse=float(later), assessment_mae=float(later)*.8,
            validation_train_start_min="2017-02", validation_train_start_max="2017-05",
            train_end_min="2022-01", train_end_max="2022-04",
            validation_stable_all=True, assessment_stable_all=True, assessment_used_for_selection=False))
    return pd.DataFrame(rows)


def test_policy_medians_and_improvements_use_identical_location_cohort():
    tuned = policy([("a", 2, 3), ("b", 100, 150)])
    baseline = policy([("a", 4, 2)])
    ar3 = policy([("a", 5, 4), ("b", 10, 10)])
    summary, pairs = summarize_policy_comparison(tuned, baseline, ar3, CONFIG)
    row = summary.iloc[0]
    assert row.selected_locations == 2 and row.paired_locations == 1
    assert row.tuned_validation_median_location_rmse == 2
    assert row.baseline_validation_median_location_rmse == 4
    assert row.validation_rmse_vs_baseline_improved_locations == 1
    assert row.assessment_rmse_vs_baseline_worsened_locations == 1
    assert pairs.geo_id.tolist() == ["a"]


def test_later_instability_is_reported_without_hiding_error():
    tuned = policy([("a", 2, 20)])
    tuned["assessment_stable_all"] = False
    baseline = policy([("a", 3, 4)])
    summary, _ = summarize_policy_comparison(tuned, baseline, baseline, CONFIG)
    assert summary.paired_locations.iloc[0] == 1
    assert summary.tuned_assessment_median_location_rmse.iloc[0] == 20
    assert summary.tuned_assessment_stable_locations.iloc[0] == 0


def test_missing_later_points_affect_comparison_coverage_not_selected_rows():
    tuned = policy([("a", 2, 3), ("b", 5, 6)])
    tuned.loc[1, "assessment_complete"] = False
    baseline = policy([("a", 3, 4), ("b", 7, 8)])
    summary, _ = summarize_policy_comparison(tuned, baseline, baseline, CONFIG)
    assert summary.selected_locations.iloc[0] == 2
    assert summary.paired_locations.iloc[0] == 1


def test_county_m8_compares_only_on_la_geography():
    la, other = "COUNTY_06037", "COUNTY_06001"
    rows = pd.concat([policy([(la, 5, 6), (other, 50, 60)], family="M1"),
                      policy([(la, 4, 5), (other, 40, 50)], family="M2"),
                      policy([(la, 3, 4)], family="M8")], ignore_index=True)
    result = summarize_families(rows, CONFIG)
    all_county = result[result.scope.eq("county_common_locations_excluding_M8")]
    assert set(all_county.family) == {"M1", "M2"} and all_county.paired_locations.eq(2).all()
    la_only = result[result.scope.eq("LA_county_only_including_M8")]
    assert set(la_only.family) == {"M1", "M2", "M8"}
    assert la_only.paired_locations.eq(1).all() and la_only.paired_geo_ids.eq(la).all()
    assert la_only.loc[la_only.family.eq("M1"), "validation_median_location_rmse"].iloc[0] == 5


def test_evidence_rejects_later_selected_or_mismatched_origin_policies():
    frame = policy([("a", 2, 3)])
    bad = frame.assign(assessment_used_for_selection=True)
    with pytest.raises(ValueError, match="Assessment-selected"):
        summarize_policy_comparison(bad, frame, frame, CONFIG)
    bad = frame.assign(origins="2022-01|2022-07")
    with pytest.raises(ValueError, match="mismatched validation origins"):
        summarize_policy_comparison(bad, frame, frame, CONFIG)


def test_finite_family_baseline_preserves_instability_and_accuracy_tradeoff():
    tuned = policy([("a", 3, 6)], family="M2")
    baseline = policy([("a", 2, 7)], family="M2").assign(validation_stable_all=False)
    result = summarize_family_improvements(tuned, baseline, CONFIG).iloc[0]
    assert result.paired_locations == 1
    assert result.baseline_validation_stable_locations == 0
    assert result.tuned_validation_stable_locations == 1
    assert result.validation_rmse_improved_locations == 0
    assert result.assessment_rmse_improved_locations == 1


def evidence_run(tmp_path):
    canonical = {"canonical_rows": 10, "canonical_value_provenance_hash": "example-test-identity"}
    (tmp_path / "live_database_identity.json").write_text(json.dumps(canonical))
    digest = hashlib.sha256(json.dumps(CONFIG, sort_keys=True).encode()).hexdigest()
    source_version = "a"*64
    for level in ["county", "zip"]:
        folder = tmp_path / level
        folder.mkdir()
        (tmp_path / (level + "_verification.json")).write_text(json.dumps(dict(
            canonical_before=canonical, canonical_after=canonical, canonical_facts_unchanged=True,
            config_sha256=digest, source_code_sha256=source_version)))
        (folder / "run_manifest.json").write_text(json.dumps(dict(
            config=CONFIG, live_identity=canonical, partial_geography_limit=None, geographies=1)))
        pd.DataFrame({"phase": pd.Series(dtype=str)}).to_parquet(folder / "selected_later_current_forecasts.parquet", index=False)
        geo_id = "COUNTY_06037" if level == "county" else "ZIP_90001"
        geo_folder = folder / "geographies" / geo_id
        geo_folder.mkdir(parents=True)
        (geo_folder / "manifest.json").write_text(json.dumps(dict(geo_id=geo_id, geo_level=level,
            config_sha256=digest, source_code_sha256=source_version)))
        frame = policy([(geo_id, 2, 3)], level=level)
        for name in ["selected_bvar", "baseline_bvar", "selected_AR3"]:
            frame.to_csv(folder / (name + "_comparison.csv"), index=False)
    pd.DataFrame([dict(geo_id="COUNTY_06037", county_fips="06037", county_name="Los Angeles County")]).to_csv(
        tmp_path / "county/county_universe_and_exclusions.csv", index=False)
    return tmp_path


def test_build_records_source_hashes_and_rejects_partial_geography_pilots(tmp_path):
    output = evidence_run(tmp_path)
    result = build_summary(output, CONFIG)
    assert result["selected_local_policy_rows"] == 2
    assert result["assessment_used_for_selection"] is False
    assert "county/selected_bvar_comparison.csv" in result["source_sha256"]
    local = pd.read_csv(output / "summary/local_best_bvar.csv")
    assert set(local.geo_id) == {"COUNTY_06037", "ZIP_90001"}
    assert set(local.geography_name) == {"Los Angeles County", "90001"}
    assert local.target_name.eq("Home value").all()
    manifest_path = output / "zip/run_manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["partial_geography_limit"] = 1
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="Partial geography pilot"):
        build_summary(output, CONFIG)


def test_evidence_rejects_mixed_source_and_incomplete_geography_manifests(tmp_path):
    output = evidence_run(tmp_path)
    path = output / "zip/geographies/ZIP_90001/manifest.json"
    manifest = json.loads(path.read_text())
    manifest["source_code_sha256"] = "b"*64
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="Mixed geography source"):
        build_summary(output, CONFIG)
    manifest["source_code_sha256"] = "a"*64
    path.write_text(json.dumps(manifest))
    path = output / "zip/run_manifest.json"
    manifest = json.loads(path.read_text())
    manifest["geographies"] = 2
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="geography manifest count"):
        build_summary(output, CONFIG)


def test_readable_rate_settings_do_not_imply_an_absent_mortgage_predictor():
    frame = policy([("a", 2, 3), ("b", 3, 4), ("c", 4, 5)])
    frame["variables"] = ["p|i", "p|i|m", "p|i|m"]
    frame["rate_mode"] = ["level", "level", "difference"]
    frame["rate_prior_mean"] = [1., .95, 0.]
    frame["window_id"] = ["full", "rolling60", "rolling48"]
    annotated = annotate_local_choices(frame)
    assert annotated.mortgage_rate_specification.tolist() == ["Not included", "Level (prior mean 0.95)", "Monthly percentage-point changes"]
    assert annotated.window_display.tolist() == ["Full history", "5 years", "4 years"]


def test_current_unusable_fit_is_flagged_without_replacing_selected_model():
    frame = policy([("a", 2, 3), ("b", 3, 4)])
    frame = frame.assign(spec_id="M1", candidate_id="chosen", variables="p|i")
    current = frame.iloc[:1][["geo_level", "geo_id", "outcome", "horizon", "spec_id", "candidate_id"]].assign(
        phase="current", origin="2026-10", train_start="2022-11", predicted=123., stable=False, spectral_radius=1.02)
    annotated = annotate_local_choices(frame, current)
    assert annotated.candidate_id.eq("chosen").all()
    assert annotated.current_available.tolist() == [True, False]
    assert not annotated.current_usable.any()
    assert annotated.current_status.tolist() == ["blocked_unstable_current_fit", "missing_current_fit"]
    assert annotated.current_train_start.tolist() == ["2022-11", ""]


def test_display_names_preserve_postal_zip_zeros_and_explain_aggregate_scope():
    county_names = {"COUNTY_06037": "Los Angeles County", "COUNTY_06001": "Alameda County"}
    frame = pd.DataFrame(dict(geo_id=["COUNTY_06037", "ZIP_00123"], geo_level=["county", "zip"], outcome=["p", "r"]))
    result = add_display_names(frame, county_names)
    assert result.geography_name.tolist() == ["Los Angeles County", "00123"]
    assert result.target_name.tolist() == ["Home value", "Rent"]
    assert result.geo_id.tolist() == frame.geo_id.tolist()
    aggregate = pd.DataFrame(dict(geo_level=["county", "zip"], outcome=["i", "s"],
        paired_geo_ids=["COUNTY_06001|COUNTY_06037", "ZIP_90001|ZIP_90002"]))
    names = add_display_names(aggregate, county_names)
    assert names.geography_name.tolist() == ["2 matched counties", "2 matched postal ZIP codes in LA County"]
    assert names.target_name.tolist() == ["Active inventory", "Homes sold"]


def test_compact_csvs_are_exact_projections_of_audit_values(tmp_path):
    output = evidence_run(tmp_path)
    build_summary(output, CONFIG)
    folder = output / "summary"
    local = pd.read_csv(folder / "local_best_bvar.csv")
    compact = pd.read_csv(folder / "best_bvar_by_location.csv")
    assert len(compact.columns) == 22 and len(compact) == len(local)
    common = [name for name in compact if name in local]
    pd.testing.assert_frame_equal(compact[common], local[common])
    pd.testing.assert_series_equal(compact.validation_origin_start, local.train_end_min, check_names=False)
    full = pd.read_csv(folder / "paired_performance_summary.csv")
    overview = pd.read_csv(folder / "performance_overview.csv")
    assert len(overview.columns) == 17 and len(overview) == len(full)
    pd.testing.assert_series_equal(overview.tuned_later_rmse, full.tuned_assessment_median_location_rmse, check_names=False)
    pd.testing.assert_series_equal(overview.original_bvar_later_mae, full.baseline_assessment_median_location_mae, check_names=False)
    pd.testing.assert_series_equal(overview.ar3_validation_rmse, full.AR3_validation_median_location_rmse, check_names=False)
