"""Guard and failure-policy regressions for the live-DuckDB Stata handoff."""
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from stata import export_tuned as exporter


def config():
    return dict(as_of="2026-12-11", output_directory="output/study", lags=[1, 3, 6],
        prior_lambdas=[.05, .2, .5], rate_modes=["level", "difference"], rate_prior_means=[1., .95],
        seasonal_options=[False, True], common_holdback=6, minimum_response_rows=36,
        windows=[dict(window_id="full", months=None, floor="2015-01"),
                 dict(window_id="rolling60", months=60, floor="2015-01"),
                 dict(window_id="rolling48", months=48, floor="2015-01")],
        horizons=[3, 6, 12], validation_origins=["2022-01"], assessment_origins=["2024-12"])


def test_hash_binding_rejects_changed_manifest_even_with_updated_internal_hash(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"output_sha256": {"selected_bvar.parquet": "a" * 64}}))
    accepted = exporter.sha256(path)
    path.write_text(json.dumps({"output_sha256": {"selected_bvar.parquet": "b" * 64}}))
    with pytest.raises(ValueError, match="changed or unverified"):
        exporter._checked(path, accepted, {})


def test_live_finance_panel_change_rejects_saved_fixtures(tmp_path):
    live = pd.DataFrame({"p": [100., 101.]}, index=pd.period_range("2020-01", periods=2, freq="M"))
    saved = tmp_path / "saved.csv"
    live.rename_axis("month").to_csv(saved)
    exporter._same_finance_panel(live, saved)
    changed = live.copy()
    changed.iloc[1, 0] = 102.
    with pytest.raises(AssertionError):
        exporter._same_finance_panel(changed, saved)


def test_live_database_change_rejects_study_before_export(tmp_path, monkeypatch):
    cfg = config()
    (tmp_path / "resolved_config.json").write_text(json.dumps(cfg))
    (tmp_path / "live_database_identity.json").write_text(json.dumps({"canonical_rows": 1}))
    monkeypatch.setattr(exporter, "identity", lambda _: {"canonical_rows": 2})
    with pytest.raises(ValueError, match="Live DuckDB differs"):
        exporter.verify_run(tmp_path, cfg, tmp_path / "live.duckdb")


@pytest.mark.parametrize("outside,filtered", [(True, False), (False, True)])
def test_output_scope_guards_run_before_any_database_read(tmp_path, monkeypatch, outside, filtered):
    cfg = config()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/forecasting_tuning.json").write_text(json.dumps(cfg))
    monkeypatch.setattr(exporter, "identity", lambda _: pytest.fail("Guard should precede database access"))
    with pytest.raises(ValueError, match="beneath|Filtered exports"):
        exporter.export(tmp_path, output_dir=tmp_path / "unsafe" if outside else None,
                        geo_level="county" if filtered else None)


def test_existing_handoff_requires_explicit_replace_and_valid_marker(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "config/forecasting_tuning.json").write_text(json.dumps(config()))
    output = tmp_path / "output/study/stata_input"
    output.mkdir(parents=True)
    monkeypatch.setattr(exporter, "identity", lambda _: pytest.fail("Guard should precede database access"))
    for replace in [False, True]:
        with pytest.raises(ValueError, match="Output already exists"):
            exporter.export(tmp_path, replace=replace)


def test_policy_job_dedup_preserves_missing_and_unstable_current_selections():
    cfg = config()
    panel = pd.DataFrame({"p": 100. + np.arange(142), "r": 10. + np.arange(142)},
                         index=pd.period_range("2015-01", periods=142, freq="M"))
    missing = panel.copy()
    missing.loc[pd.Period("2023-11", "M"), "r"] = np.nan
    panels, policies, rows = {}, [], []
    for gid, outcome, values in [("ZIP_91301", "r", missing), ("ZIP_91767", "p", panel)]:
        for variant in ["observed", "current_macro"]:
            panels[("zip", gid, variant)] = values
        fields = dict(geo_level="zip", geo_id=gid, spec_id="zip_M1_price_rent", candidate_id="candidate_" + gid,
            outcome=outcome, horizon=12, family="M1", variables=outcome, window_id="full", lag=1,
            prior_lambda=.2, rate_mode="level", rate_prior_mean=1., seasonal=False, estimator="BVAR",
            selection_policy="strict_stable", phase="validation")
        for role in ["core_primary", "core_fixed_baseline"]:
            policies.append(fields | {"policy_role": role})
        for phase, origin in [("validation", "2022-01"), ("assessment", "2024-12"), ("current", "2026-10")]:
            if gid == "ZIP_91301" and phase == "current":
                continue
            radius = 1.003657 if gid == "ZIP_91767" and phase == "current" else .8
            rows.append(fields | dict(phase=phase, origin=origin, train_start="2015-01", predicted=150., actual=151.,
                origin_value=140., response_rows=78, spectral_radius=radius, stable=radius < 1,
                target_month=str(pd.Period(origin, "M") + 12)))
    _, jobs, reference, choices, mapping, excluded, unavailable = exporter._reference_schedule(
        pd.DataFrame(rows), pd.DataFrame(policies), panels, cfg)
    assert len(jobs) == 5  # shared primary/baseline jobs are estimated once
    assert len(reference) == 5 and len(mapping) == 10
    assert len(choices[choices.policy_role.eq("core_primary")]) == 2
    assert not choices.current_available.astype(bool).any()
    assert set(unavailable.reason) == {"missing_current_fit", "unstable_current_dynamics"}
    assert excluded.reason.str.contains("2023-11:r").all()
    unstable = reference[reference.geo_id.eq("ZIP_91767") & reference.phase.eq("current")]
    assert len(unstable) == 1 and unstable.companion_radius.iloc[0] == 1.003657
