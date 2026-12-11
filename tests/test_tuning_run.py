"""Execution boundaries for the live BVAR grid; deliberately tiny fixtures."""
import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from src.forecasting import tuning_run


def config():
    return dict(
        as_of="2026-12-11", output_directory="tuning_result",
        lags=[3], prior_lambdas=[.05, .2], rate_modes=["level", "difference"],
        rate_prior_means=[1., .95], seasonal_options=[False],
        common_holdback=6, minimum_response_rows=36,
        windows=[dict(window_id="full", months=None, floor="2015-01")],
        horizons=[3, 6], validation_origins=["2022-01", "2022-04"],
        assessment_origins=["2024-12", "2025-03"],
    )


def panel():
    rng = np.random.default_rng(862)
    dates = pd.period_range("2015-01", "2026-11", freq="M")
    result = pd.DataFrame(index=dates)
    for name, base in [("p", 300000.), ("r", 1500.), ("i", 1000.), ("s", 600.), ("n", 800.)]:
        result[name] = base * np.exp(np.cumsum(rng.normal(.002, .01, len(dates))))
    result["m"] = 5 + rng.normal(0, .1, len(dates)).cumsum()
    result.loc["2026-11", "p"] = np.nan
    result.loc["2026-10":, "s"] = np.nan
    return result


def small_specifications(monkeypatch):
    monkeypatch.setattr(tuning_run, "specifications", lambda level: [dict(
        spec_id="county_M1_price_only", family="M1", cohort="price_only",
        variables=["p", "i"], outcomes=["p", "i"],
    )])


def test_variants_retain_baseline_without_duplicate_irrelevant_rate_choices():
    settings = config()
    settings["lags"] = [1, 3]
    settings["seasonal_options"] = [False, True]
    for variables, expected in [(["p", "i"], 8), (["p", "i", "m"], 24)]:
        spec = dict(spec_id="fixture", family="M2", cohort="price_only", variables=variables)
        rows = []
        for window, lag, seasonal, mode, priors in tuning_run.variants(spec, settings):
            rows.extend(tuning_run.setting(spec, window, lag, lam, mode, mean, seasonal) for lam, mean in priors)
        assert len(rows) == expected
        assert len({row["candidate_id"] for row in rows}) == expected
        baseline = [row for row in rows if row["baseline"]]
        assert len(baseline) == 1 and baseline[0]["prior_lambda"] == .2
        if "m" not in variables:
            assert {row["rate_mode"] for row in rows} == {"level"}
            assert {row["rate_prior_mean"] for row in rows} == {1.}


def test_worker_retains_baseline_metadata_and_selects_validation_only(tmp_path, monkeypatch):
    small_specifications(monkeypatch)
    report = tuning_run.evaluate_geography("COUNTY_06037", panel(), "county", config(), tmp_path)
    scores = tuning_run.read_frame(tmp_path / "validation_scores.parquet")
    assert report["selected_bvar"] == 4
    assert scores.phase.eq("validation").all()
    assert {"variables", "baseline"}.issubset(scores.columns)
    baseline = tuning_run.read_frame(tmp_path / "baseline_bvar.parquet")
    assert len(baseline) == 4 and baseline.baseline.all()
    assert baseline.variables.eq("p|i").all()
    selected = tuning_run.read_frame(tmp_path / "selected_bvar.parquet")
    assert selected.estimator.eq("BVAR").all()
    assert not selected.assessment_used_for_selection.any()
    assert scores[scores.estimator.eq("AR3")].baseline.eq(False).all()


def test_validation_predictions_do_not_read_future_panel_values(tmp_path, monkeypatch):
    small_specifications(monkeypatch)
    original, changed = panel(), panel()
    changed.loc["2022-05":, ["p", "i", "r", "s"]] *= 1.7
    first, second = tmp_path / "first", tmp_path / "second"
    tuning_run.evaluate_geography("COUNTY_06037", original, "county", config(), first)
    tuning_run.evaluate_geography("COUNTY_06037", changed, "county", config(), second)
    a = tuning_run.read_frame(first / "validation_forecasts.parquet")
    b = tuning_run.read_frame(second / "validation_forecasts.parquet")
    keys = ["candidate_id", "origin", "outcome", "horizon"]
    a, b = a.sort_values(keys).reset_index(drop=True), b.sort_values(keys).reset_index(drop=True)
    assert a[keys].equals(b[keys])
    np.testing.assert_array_equal(a.predicted, b.predicted)
    assert not np.allclose(a.actual, b.actual)


def test_selected_later_current_paths_keep_target_dates_and_never_reselect(tmp_path, monkeypatch):
    small_specifications(monkeypatch)
    raw = panel()
    directory = tmp_path / "geographies" / "COUNTY_06037"
    tuning_run.evaluate_geography("COUNTY_06037", raw, "county", config(), directory)
    frozen = (directory / "selected_bvar.parquet").read_bytes()
    overlay_origins = []

    def overlay(frame, gid, aliases, origin, layer):
        overlay_origins.append(str(origin))
        return frame.copy(), pd.DataFrame()

    monkeypatch.setattr(tuning_run, "overlay_panel", overlay)
    tuning_run.evaluate_choices({"COUNTY_06037": raw}, "county", tmp_path, config(), None)
    assert (directory / "selected_bvar.parquet").read_bytes() == frozen
    forecasts = tuning_run.read_frame(tmp_path / "selected_later_current_forecasts.parquet")
    assert set(forecasts.phase) == {"assessment", "current"}
    assert set(overlay_origins) == {"2026-09", "2026-10"}
    current = forecasts[forecasts.phase.eq("current")]
    assert set(current[current.outcome.isin(["p", "i"])].origin) == {"2026-10"}
    assert set(current[current.outcome.eq("s")].origin) == {"2026-09"}
    for row in forecasts.itertuples():
        assert row.target_month == str(pd.Period(row.origin, "M") + row.horizon)
        assert row.train_end == row.origin
    comparison = pd.read_csv(tmp_path / "selected_bvar_comparison.csv")
    assert comparison.assessment_complete.all()
    assert comparison.assessment_n.eq(len(config()["assessment_origins"])).all()
    assert not comparison.assessment_used_for_selection.any()


def test_config_rejects_validation_target_overlap():
    settings = config()
    tuning_run.validate_config(settings)
    settings["assessment_origins"] = ["2022-10", "2025-03"]
    with pytest.raises(ValueError, match="overlap"):
        tuning_run.validate_config(settings)


def _saved_run(tmp_path, settings):
    output = tmp_path / settings["output_directory"]
    output.mkdir()
    tuning_run.dump(output / "resolved_config.json", settings)
    live = dict(canonical_rows=25, canonical_value_provenance_hash="fixture")
    tuning_run.dump(output / "live_database_identity.json", live)
    cfg = tmp_path / "config.json"
    tuning_run.dump(cfg, settings)
    return output, cfg, live


def test_changed_config_is_rejected_before_overwriting_saved_run(tmp_path, monkeypatch):
    output, cfg, live = _saved_run(tmp_path, config())
    original = (output / "resolved_config.json").read_bytes()
    changed = config() | {"prior_lambdas": [.2, .5]}
    tuning_run.dump(cfg, changed)
    monkeypatch.setattr(tuning_run, "identity", lambda database: live)
    with pytest.raises(ValueError, match="Changed tuning grid"):
        tuning_run.run(tmp_path, cfg, "inputs")
    assert (output / "resolved_config.json").read_bytes() == original
    assert not (output / "inputs_verification.json").exists()


def test_changed_live_source_is_rejected_before_loading_or_reusing_panels(tmp_path, monkeypatch):
    output, cfg, live = _saved_run(tmp_path, config())
    original = (output / "live_database_identity.json").read_bytes()
    monkeypatch.setattr(tuning_run, "identity", lambda database: live | {"canonical_rows": 26})
    monkeypatch.setattr(tuning_run.final_county, "load_inputs", lambda *a, **kw: pytest.fail("must reject before source loading"))
    with pytest.raises(ValueError, match="Live database changed"):
        tuning_run.run(tmp_path, cfg, "county", resume=True)
    assert (output / "live_database_identity.json").read_bytes() == original
    assert not (output / "county_verification.json").exists()


def test_database_change_during_stage_prevents_success_receipt(tmp_path, monkeypatch):
    settings = config()
    cfg = tmp_path / "config.json"
    tuning_run.dump(cfg, settings)
    values = iter([dict(canonical_rows=25), dict(canonical_rows=26)])
    monkeypatch.setattr(tuning_run, "identity", lambda database: next(values))
    monkeypatch.setattr(tuning_run, "prepare_layer", lambda *args: None)
    with pytest.raises(ValueError, match="Canonical facts changed during tuning"):
        tuning_run.run(tmp_path, cfg, "inputs")
    assert not (tmp_path / settings["output_directory"] / "inputs_verification.json").exists()


def test_resume_rejects_a_changed_completed_artifact(tmp_path, monkeypatch):
    small_specifications(monkeypatch)
    output, cfg, live = _saved_run(tmp_path, config())
    raw = panel()
    directory = output / "county" / "geographies" / "COUNTY_06037"
    tuning_run.evaluate_geography("COUNTY_06037", raw, "county", config(), directory)
    (directory / "validation_scores.parquet").write_bytes(b"changed artifact")
    monkeypatch.setattr(tuning_run, "identity", lambda database: live)
    monkeypatch.setattr(tuning_run.final_county, "load_inputs", lambda *args, **kwargs: ({"COUNTY_06037": raw}, pd.DataFrame()))
    with pytest.raises(ValueError, match="Changed or mixed completed geography"):
        tuning_run.run(tmp_path, cfg, "county", workers=1, resume=True)
    assert not (output / "county_verification.json").exists()


@pytest.mark.parametrize("changed", ["geo_id", "geo_level", "source_code_sha256", "panel_sha256", "missing_hash"])
def test_resume_manifest_is_bound_to_geography_source_panel_and_all_artifacts(tmp_path, monkeypatch, changed):
    settings = config()
    output, cfg, live = _saved_run(tmp_path, settings)
    raw = panel()
    directory = output / "county" / "geographies" / "COUNTY_06037"
    directory.mkdir(parents=True)
    required = {name + ".parquet" for name in tuning_run.CHOICE_FILES} | {
        "validation_scores.parquet", "validation_forecasts.parquet", "fit_diagnostics.parquet", "failures.parquet",
    }
    for name in required:
        tuning_run.save_frame(pd.DataFrame({"fixture": [1]}), directory / name)
    saved = dict(
        geo_id="COUNTY_06037", geo_level="county", source_code_sha256="fixture-source",
        panel_sha256=tuning_run.panel_fingerprint(raw),
        config_sha256=hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest(),
        output_sha256={name: tuning_run.digest(directory / name) for name in required},
    )
    if changed == "missing_hash":
        saved["output_sha256"].pop("validation_scores.parquet")
    else:
        saved[changed] = "changed"
    tuning_run.dump(directory / "manifest.json", saved)
    monkeypatch.setattr(tuning_run, "code_fingerprint", lambda: "fixture-source")
    monkeypatch.setattr(tuning_run, "identity", lambda database: live)
    monkeypatch.setattr(tuning_run.final_county, "load_inputs", lambda *args, **kwargs: ({"COUNTY_06037": raw}, pd.DataFrame()))
    with pytest.raises(ValueError, match="Changed or mixed completed geography"):
        tuning_run.run(tmp_path, cfg, "county", workers=1, resume=True)
    assert not (output / "county_verification.json").exists()


def test_source_change_during_stage_prevents_success_receipt(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    tuning_run.dump(cfg, config())
    hashes = iter(["before", "after"])
    monkeypatch.setattr(tuning_run, "code_fingerprint", lambda: next(hashes))
    monkeypatch.setattr(tuning_run, "identity", lambda database: dict(canonical_rows=25))
    monkeypatch.setattr(tuning_run, "prepare_layer", lambda *args: None)
    with pytest.raises(ValueError, match="source code changed during tuning"):
        tuning_run.run(tmp_path, cfg, "inputs")
    assert not (tmp_path / config()["output_directory"] / "inputs_verification.json").exists()


def test_short_or_missing_history_produces_empty_choices_without_fabricated_scores(tmp_path, monkeypatch):
    small_specifications(monkeypatch)
    raw = panel() * np.nan
    directory = tmp_path / "geographies" / "COUNTY_06037"
    report = tuning_run.evaluate_geography("COUNTY_06037", raw, "county", config(), directory)
    assert report["fits"] == 0 and report["selected_bvar"] == 0
    assert report["failures"] > 0
    assert tuning_run.read_frame(directory / "validation_scores.parquet").empty
    result = tuning_run.evaluate_choices({"COUNTY_06037": raw}, "county", tmp_path, config(), None)
    assert result["later_current_forecasts"] == 0


def test_unstable_original_baseline_is_retained_only_as_flagged_sensitivity(tmp_path, monkeypatch):
    small_specifications(monkeypatch)
    tuning_run.evaluate_geography("COUNTY_06037", panel(), "county", config(), tmp_path)
    forecasts = tuning_run.read_frame(tmp_path / "validation_forecasts.parquet")
    forecasts.loc[forecasts.estimator.eq("BVAR"), "stable"] = False
    forecasts.loc[forecasts.estimator.eq("BVAR"), "spectral_radius"] = 1.02
    results = tuning_run._score_and_select(forecasts, config(), tmp_path)
    assert results["selected_bvar"].empty and results["baseline_bvar"].empty
    finite_baseline = results["family_finite_baseline_bvar"]
    assert len(finite_baseline) == 4
    assert finite_baseline.baseline.all()
    assert finite_baseline.selection_policy.eq("finite_only_sensitivity").all()
    assert not finite_baseline.stable_all.any()


def test_panel_fingerprint_changes_for_observations_calendar_or_variable_mapping():
    raw = panel()
    baseline = tuning_run.panel_fingerprint(raw)
    changed = raw.copy()
    changed.loc["2020-01", "p"] += .01
    assert tuning_run.panel_fingerprint(changed) != baseline
    assert tuning_run.panel_fingerprint(raw.rename(columns={"p": "different_variable"})) != baseline
    assert tuning_run.panel_fingerprint(raw.iloc[::-1]) != baseline
    assert tuning_run.panel_fingerprint(raw.copy()) == baseline
