"""Contract/reconciliation tests; these do not execute or validate Stata syntax."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from stata.audit_contract import inspect_contract
from stata.reconcile_points import reconcile


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def fixture_contract(tmp_path: Path) -> Path:
    root = tmp_path / "inputs"
    write_csv(root / "data/variable_contract.csv", [{"alias": "p", "transform": "logdiff100"}])
    rows = []
    for index in range(72):
        year, month = 2020 + index // 12, index % 12 + 1
        rows.append({"geo_level": "zip", "geo_id": "ZIP_00123", "month": f"{year}-{month:02d}", "p": 100 + index})
    write_csv(root / "data/model_panel.csv", rows)
    write_csv(root / "model_specifications.csv", [{"spec_id": "M1_L3", "family": "M1", "variables": "p", "lags": 3, "lambda": .2, "window_months": 60, "model_type": "BVAR"}])
    write_csv(root / "forecast_jobs.csv", [{"job_id": "1", "geo_level": "zip", "geo_id": "ZIP_00123", "spec_id": "M1_L3", "origin_month": "2025-12", "phase": "current", "horizon": 15, "train_start": "2020-01", "outcomes": "p", "issue_month": "2026-12", "reference_target_date": "2027-03"}])
    write_csv(root / "selected_models.csv", [{"geo_level": "zip", "geo_id": "ZIP_00123", "outcome": "p", "horizon": 15, "spec_id": "M1_L3"}])
    write_csv(root / "python_reference_forecasts.csv", [{"job_id": "1", "outcome": "p", "forecast": 180, "n_train": 53}])
    (root / "input_manifest.json").write_text(json.dumps({"source": "synthetic test fixture, not observations"}), encoding="utf-8")
    return root


def mutate(path: Path, change) -> None:
    with path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    change(rows)
    write_csv(path, rows)


def test_dynamic_horizon_and_leading_zeros_are_preserved(tmp_path: Path) -> None:
    report = inspect_contract(fixture_contract(tmp_path))
    assert report["approved_jobs"] == 1
    assert report["geography_counts"]["zip"] == 1
    assert report["stata_executed"] is False
    assert report["syntax_compiled_in_stata"] is False
    assert report["cross_platform_reconciled"] is False


def test_missing_training_input_is_structural_error(tmp_path: Path) -> None:
    root = fixture_contract(tmp_path)
    mutate(root / "data/model_panel.csv", lambda rows: rows[-2].update(p=""))
    with pytest.raises(ValueError, match="Invalid training value"):
        inspect_contract(root)


def test_rolling_window_does_not_require_discarded_observations(tmp_path: Path) -> None:
    root = fixture_contract(tmp_path)
    mutate(root / "data/model_panel.csv", lambda rows: rows[0].update(p=""))
    assert inspect_contract(root)["approved_jobs"] == 1


def test_shared_county_control_cannot_be_zip_target(tmp_path: Path) -> None:
    root = fixture_contract(tmp_path)
    write_csv(root / "data/variable_contract.csv", [{"alias": "ci", "transform": "logdiff100"}])
    mutate(root / "data/model_panel.csv", lambda rows: [row.update(ci=row.pop("p")) for row in rows])
    mutate(root / "model_specifications.csv", lambda rows: rows[0].update(variables="ci"))
    mutate(root / "forecast_jobs.csv", lambda rows: rows[0].update(outcomes="ci"))
    with pytest.raises(ValueError, match="Shared county controls"):
        inspect_contract(root)


def test_mismatched_target_month_is_rejected(tmp_path: Path) -> None:
    root = fixture_contract(tmp_path)
    mutate(root / "forecast_jobs.csv", lambda rows: rows[0].update(reference_target_date="2027-02"))
    with pytest.raises(ValueError, match="Reference target"):
        inspect_contract(root)


def test_manifest_checksum_mismatch_is_rejected(tmp_path: Path) -> None:
    root = fixture_contract(tmp_path)
    (root / "input_manifest.json").write_text(json.dumps({"files": {"forecast_jobs.csv": {"sha256": "bad"}}}), encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        inspect_contract(root)


def test_repeated_current_job_requires_distinct_policy_context(tmp_path: Path) -> None:
    root = fixture_contract(tmp_path)
    mutate(root / "forecast_jobs.csv", lambda rows: rows.append(rows[0] | {"job_id": "2"}))
    mutate(root / "python_reference_forecasts.csv", lambda rows: rows.append(rows[0] | {"job_id": "2"}))
    with pytest.raises(ValueError, match="Duplicate scheduled forecast"):
        inspect_contract(root)


def test_original_and_operational_job_ids_remain_separate(tmp_path: Path) -> None:
    root = fixture_contract(tmp_path)
    def add_policy(rows):
        rows[0]["source_phase"] = ""
        rows.append(rows[0] | {"job_id": "2", "source_phase": "operational"})
    mutate(root / "forecast_jobs.csv", add_policy)
    mutate(root / "python_reference_forecasts.csv", lambda rows: rows.append(rows[0] | {"job_id": "2"}))
    report = inspect_contract(root)
    assert report["approved_jobs"] == 2
    assert report["scheduled_outcomes"] == 2


def test_missing_native_output_is_pending_never_passed(tmp_path: Path) -> None:
    root = fixture_contract(tmp_path)
    report = reconcile(root / "python_reference_forecasts.csv", tmp_path / "absent.csv")
    assert report["status"] == "pending_native_stata_execution"
    assert report["cross_platform_reconciled"] is False


def test_reconciliation_requires_exact_keys_and_response_count(tmp_path: Path) -> None:
    root = fixture_contract(tmp_path)
    native = tmp_path / "native.csv"
    write_csv(native, [{"job_id": "1", "outcome": "p", "forecast": 180.000001, "n_train": 53}])
    assert reconcile(root / "python_reference_forecasts.csv", native)["cross_platform_reconciled"]
    mutate(native, lambda rows: rows[0].update(n_train=52))
    assert not reconcile(root / "python_reference_forecasts.csv", native)["cross_platform_reconciled"]
    mutate(native, lambda rows: rows[0].update(job_id="2", n_train=53))
    report = reconcile(root / "python_reference_forecasts.csv", native)
    assert report["missing_native_keys"] == [("1", "p")]
    assert report["extra_native_keys"] == [("2", "p")]


def test_reconciliation_rejects_material_forecast_difference(tmp_path: Path) -> None:
    root = fixture_contract(tmp_path)
    native = tmp_path / "native.csv"
    write_csv(native, [{"job_id": "1", "outcome": "p", "forecast": 181, "n_train": 53}])
    report = reconcile(root / "python_reference_forecasts.csv", native)
    assert not report["cross_platform_reconciled"]
    assert report["discrepancies"][0]["field"] == "forecast"
