"""Synthetic handoff checks; these tests never execute or impersonate Stata."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from stata.audit_contract import TUNED_CONTRACT, input_bundle_digest, inspect_contract, read_csv, sha256
from stata.reconcile_points import reconcile


def write_csv(path: Path, rows: list[dict], fields: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields or list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def mutate(path: Path, operation) -> None:
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        fields, rows = list(reader.fieldnames), list(reader)
    operation(rows)
    write_csv(path, rows, fields)


def seal(root: Path) -> dict:
    files = {p.relative_to(root).as_posix(): sha256(p) for p in root.rglob("*")
             if p.is_file() and p.name not in {"run_contract.csv", "input_manifest.json"}}
    write_csv(root / "run_contract.csv", [{"contract_version": TUNED_CONTRACT,
        "input_bundle_sha256": input_bundle_digest(files)}])
    files["run_contract.csv"] = sha256(root / "run_contract.csv")
    manifest = {"contract_version": TUNED_CONTRACT, "files": files,
        "live_database_identity": {"fixture": "SYNTHETIC TEST DATA, NOT OBSERVATIONS"},
        "frozen_artifacts_sha256": {"fixture": "synthetic"}, "validation_origins": ["2023-10"],
        "assessment_origins": ["2025-09"]}
    (root / "input_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


def fixture_contract(tmp_path: Path) -> Path:
    root = tmp_path / "input"
    write_csv(root / "data/variable_contract.csv", [
        {"alias": "p", "transform": "logdiff100"},
        {"alias": "m", "transform": "level"},
        {"alias": "u", "transform": "level"},
    ])
    rows = []
    for variant in ["observed", "current_macro"]:
        for index in range(84):
            month = f"{2020+index//12}-{1+index%12:02d}"
            rows.append({"geo_level": "county", "geo_id": "COUNTY_06037", "input_variant": variant,
                "month": month, "p": 100+index+.01*index**2, "m": 2+.03*index+.02*(index%3-1),
                "u": "" if month == "2025-10" and variant == "observed" else 5+.01*index})
    write_csv(root / "data/model_panel.csv", rows)
    write_csv(root / "model_specifications.csv", [{"spec_id": "M2_tuned", "family": "M2",
        "variables": "p|m|u", "lags": 1, "lambda": .5, "window_months": 48, "model_type": "BVAR",
        "study": "tuning", "rate_mode": "difference", "rate_prior_mean": 0, "seasonal": 1,
        "holdback": 6, "minimum_responses": 36}])
    jobs = []
    for job_id, origin, start, phase, variant in [
        ("1", "2023-10", "2020-01", "validation", "observed"),
        ("2", "2026-10", "2022-11", "current", "current_macro"),
    ]:
        jobs.append({"job_id": job_id, "geo_level": "county", "geo_id": "COUNTY_06037",
            "spec_id": "M2_tuned", "origin_month": origin, "train_start": start,
            "phase": phase, "input_variant": variant, "horizon": 3, "outcomes": "p"})
    write_csv(root / "forecast_jobs.csv", jobs)
    selected = {"geo_level": "county", "geo_id": "COUNTY_06037", "outcome": "p", "horizon": 3, "spec_id": "M2_tuned"}
    write_csv(root / "selected_models.csv", [selected])
    write_csv(root / "policy_selection.csv", [selected | {"policy_id": "primary", "policy_role": "primary"}])
    write_csv(root / "policy_job_map.csv", [{"policy_id": "primary", "job_id": x["job_id"], "outcome": "p"} for x in jobs])
    write_csv(root / "excluded_jobs.csv", [], ["geo_level", "geo_id", "spec_id", "phase", "origin_month", "horizon", "outcome", "reason"])
    write_csv(root / "current_unavailable.csv", [], ["geo_level", "geo_id", "outcome", "horizon", "spec_id", "reason"])
    write_csv(root / "expected_origins.csv", [{"scope": "core", "phase": "validation", "origin_month": "2023-10"},
        {"scope": "core", "phase": "assessment", "origin_month": "2025-09"}])
    references = []
    for job in jobs:
        references.append({"job_id": job["job_id"], "outcome": "p", "forecast": 180,
            "model": "BVAR", "geo_level": "county", "geo_id": "COUNTY_06037", "spec_id": "M2_tuned",
            "origin_month": job["origin_month"], "target_month": "2024-01" if job["job_id"] == "1" else "2027-01",
            "horizon": 3, "phase": job["phase"], "input_variant": job["input_variant"],
            "actual": 170 if job["phase"] == "validation" else "",
            "n_train": 39 if job["job_id"] == "1" else 41, "companion_radius": .9})
    write_csv(root / "python_reference_forecasts.csv", references)
    seal(root)
    return root


def native_fixture(root: Path, tmp_path: Path) -> Path:
    """Explicit synthetic native-shaped data to exercise the comparison logic."""
    native = tmp_path / "synthetic_native" / "all_forecasts.csv"
    native.parent.mkdir()
    native.write_bytes((root / "python_reference_forecasts.csv").read_bytes())
    _, control = read_csv(root / "run_contract.csv", set())
    write_csv(native.parent / "native_run_status.csv", [control[0] | {"native_commands_finished": 1, "script_chain_finished": 1}])
    return native


def test_tuned_settings_and_separate_macro_layer(tmp_path):
    report = inspect_contract(fixture_contract(tmp_path))
    assert report["approved_jobs"] == 2
    assert report["geography_counts"]["county"] == 1
    assert report["warnings"] == []
    assert report["stata_executed"] is False
    assert report["input_bundle_sha256"]


@pytest.mark.parametrize("change, message", [
    ({"rate_prior_mean": .95}, "zero rate prior"),
    ({"rate_mode": "level", "rate_prior_mean": 0}, "levels require"),
    ({"seasonal": 2}, "Expected integer"),
    ({"holdback": 3}, "Expected integer"),
    ({"window_months": 36}, "Unsupported lag/window"),
])
def test_invalid_tuned_setting_rejected(tmp_path, change, message):
    root = fixture_contract(tmp_path)
    mutate(root / "model_specifications.csv", lambda rows: rows[0].update(change))
    seal(root)
    with pytest.raises(ValueError, match=message):
        inspect_contract(root)


@pytest.mark.parametrize("alias", ["p", "m", "u"])
def test_macro_layer_cannot_rewrite_observed_or_housing_values(tmp_path, alias):
    root = fixture_contract(tmp_path)
    def change(rows):
        next(row for row in rows if row["input_variant"] == "current_macro" and row["month"] == "2025-09")[alias] = 999
    mutate(root / "data/model_panel.csv", change)
    seal(root)
    with pytest.raises(ValueError, match="Unauthorized current macro"):
        inspect_contract(root)


def test_macro_layer_cannot_enter_historical_validation(tmp_path):
    root = fixture_contract(tmp_path)
    mutate(root / "forecast_jobs.csv", lambda rows: rows[0].update(input_variant="current_macro"))
    seal(root)
    with pytest.raises(ValueError, match="unavailable to historical"):
        inspect_contract(root)


def test_missing_selected_current_fit_requires_explicit_status(tmp_path):
    root = fixture_contract(tmp_path)
    mutate(root / "forecast_jobs.csv", lambda rows: rows.pop())
    mutate(root / "python_reference_forecasts.csv", lambda rows: rows.pop())
    mutate(root / "policy_job_map.csv", lambda rows: rows.pop())
    seal(root)
    with pytest.raises(ValueError, match="explicit unavailability"):
        inspect_contract(root)
    write_csv(root / "current_unavailable.csv", [{"geo_level": "county", "geo_id": "COUNTY_06037",
        "outcome": "p", "horizon": 3, "spec_id": "M2_tuned", "reason": "Synthetic missing-input test"}])
    seal(root)
    assert inspect_contract(root)["warnings"] == []


def test_complete_file_inventory_and_hashes_required(tmp_path):
    root = fixture_contract(tmp_path)
    (root / "extra.csv").write_text("unrecorded\n1\n")
    with pytest.raises(ValueError, match="file inventory"):
        inspect_contract(root)
    seal(root)
    (root / "extra.csv").write_text("modified\n2\n")
    with pytest.raises(ValueError, match="checksum"):
        inspect_contract(root)


def test_primary_validation_requires_stability(tmp_path):
    root = fixture_contract(tmp_path)
    mutate(root / "python_reference_forecasts.csv", lambda rows: rows[0].update(companion_radius=1.01))
    seal(root)
    with pytest.raises(ValueError, match="strictly stable validation"):
        inspect_contract(root)


def test_finite_unstable_assessment_is_retained_without_changing_selection(tmp_path):
    root = fixture_contract(tmp_path)
    mutate(root / "forecast_jobs.csv", lambda rows: rows.append(rows[0] | {
        "job_id": "3", "phase": "assessment", "origin_month": "2025-09", "train_start": "2021-10"}))
    mutate(root / "python_reference_forecasts.csv", lambda rows: rows.append(rows[0] | {
        "job_id": "3", "phase": "assessment", "origin_month": "2025-09", "target_month": "2025-12",
        "n_train": 41, "companion_radius": 1.01}))
    mutate(root / "policy_job_map.csv", lambda rows: rows.append(rows[0] | {"job_id": "3"}))
    seal(root)
    assert inspect_contract(root)["approved_jobs"] == 3


def test_naive_zero_lag_and_unused_zero_rate_prior_are_preserved(tmp_path):
    root = fixture_contract(tmp_path)
    mutate(root / "model_specifications.csv", lambda rows: rows.append(rows[0] | {
        "spec_id": "NAIVE", "family": "NAIVE", "model_type": "NAIVE", "variables": "p",
        "lags": 0, "lambda": "", "rate_mode": "level", "rate_prior_mean": 0, "seasonal": 0}))
    mutate(root / "forecast_jobs.csv", lambda rows: rows.append(rows[1] | {"job_id": "3", "spec_id": "NAIVE"}))
    mutate(root / "python_reference_forecasts.csv", lambda rows: rows.append(rows[1] | {
        "job_id": "3", "spec_id": "NAIVE", "model": "NAIVE", "companion_radius": 0}))
    mutate(root / "policy_selection.csv", lambda rows: rows.append(rows[0] | {
        "policy_id": "NAIVE", "policy_role": "no_change", "spec_id": "NAIVE"}))
    mutate(root / "policy_job_map.csv", lambda rows: rows.append({"policy_id": "NAIVE", "job_id": "3", "outcome": "p"}))
    seal(root)
    assert inspect_contract(root)["approved_jobs"] == 3


def test_unstable_current_primary_requires_explicit_unavailability(tmp_path):
    root = fixture_contract(tmp_path)
    mutate(root / "python_reference_forecasts.csv", lambda rows: rows[1].update(companion_radius=1.01))
    seal(root)
    with pytest.raises(ValueError, match="Unstable current primary"):
        inspect_contract(root)
    write_csv(root / "current_unavailable.csv", [{"geo_level": "county", "geo_id": "COUNTY_06037",
        "outcome": "p", "horizon": 3, "spec_id": "M2_tuned", "reason": "Synthetic unstable-current test"}])
    seal(root)
    assert inspect_contract(root)["approved_jobs"] == 2


def test_python_reference_alone_is_not_native_execution(tmp_path):
    root = fixture_contract(tmp_path)
    native = tmp_path / "copied.csv"
    native.write_bytes((root / "python_reference_forecasts.csv").read_bytes())
    result = reconcile(root / "python_reference_forecasts.csv", native)
    assert result["status"] == "pending_native_stata_execution"
    assert result["cross_platform_reconciled"] is False
    with pytest.raises(ValueError, match="Python reference file"):
        reconcile(root / "python_reference_forecasts.csv", root / "python_reference_forecasts.csv")


def test_native_receipt_binds_full_input_bundle(tmp_path):
    root = fixture_contract(tmp_path)
    native = native_fixture(root, tmp_path)
    assert reconcile(root / "python_reference_forecasts.csv", native)["cross_platform_reconciled"]
    mutate(native.parent / "native_run_status.csv", lambda rows: rows[0].update(input_bundle_sha256="different"))
    with pytest.raises(ValueError, match="different input bundle"):
        reconcile(root / "python_reference_forecasts.csv", native)


def test_reconciliation_checks_native_input_variant_and_stability(tmp_path):
    root = fixture_contract(tmp_path)
    native = native_fixture(root, tmp_path)
    mutate(native, lambda rows: rows[1].update(input_variant="observed"))
    report = reconcile(root / "python_reference_forecasts.csv", native)
    assert any(x["field"] == "input_variant" for x in report["discrepancies"])
    mutate(native, lambda rows: rows[1].update(input_variant="current_macro", companion_radius=1.01))
    report = reconcile(root / "python_reference_forecasts.csv", native)
    assert any(x["field"] == "companion_radius" for x in report["discrepancies"])
