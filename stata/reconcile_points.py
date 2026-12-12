"""Compare actual native-Stata point outputs with the frozen Python fixture.

This is a comparison utility, not a Stata runner. No native result file means
pending, never success. Monte Carlo interval equality is deliberately excluded.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from datetime import datetime, timezone
from pathlib import Path

try:
    from .audit_contract import DEFAULT_BASE, TUNED_CONTRACT, _tuned_manifest, numeric, read_csv, sha256, unique
except ImportError:
    from audit_contract import DEFAULT_BASE, TUNED_CONTRACT, _tuned_manifest, numeric, read_csv, sha256, unique


def reconcile(reference_path: Path, native_path: Path, *, rtol: float = 1e-7,
              geo_level: str | None = None, geo_id: str | None = None,
              jobs_path: Path | None = None, native_status_path: Path | None = None) -> dict:
    if not math.isfinite(rtol) or rtol <= 0:
        raise ValueError("rtol must be positive and finite")
    if not native_path.is_file():
        return {"status": "pending_native_stata_execution", "native_output_present": False,
                "cross_platform_reconciled": False,
                "reason": "No native Stata forecast output exists. Python/static checks are not Stata execution."}
    if reference_path.resolve() == native_path.resolve():
        raise ValueError("The Python reference file cannot be used as native Stata output")
    tuned = False
    receipt_hash = None
    manifest_path = reference_path.parent / "input_manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        tuned = manifest.get("contract_version") == TUNED_CONTRACT
        if tuned:
            _, bundle_digest = _tuned_manifest(reference_path.parent, manifest)
            status_path = native_status_path or native_path.parent / "native_run_status.csv"
            if not status_path.is_file():
                return {"status": "pending_native_stata_execution", "native_output_present": True,
                    "cross_platform_reconciled": False,
                    "reason": "A tuned handoff requires the native completion receipt bound to this input bundle. CSV point values alone do not establish native execution."}
            _, receipts = read_csv(status_path, {"native_commands_finished", "script_chain_finished",
                "contract_version", "input_bundle_sha256"})
            if len(receipts) != 1:
                raise ValueError("Native execution receipt must have exactly one row")
            receipt = receipts[0]
            if (numeric(receipt["native_commands_finished"]) != 1 or numeric(receipt["script_chain_finished"]) != 1
                    or receipt["contract_version"] != TUNED_CONTRACT
                    or receipt["input_bundle_sha256"] != bundle_digest):
                raise ValueError("Native execution receipt is incomplete or belongs to a different input bundle")
            receipt_hash = sha256(status_path)
    native_fields, native = read_csv(native_path, {"job_id", "outcome", "forecast"})
    reference_fields, reference = read_csv(reference_path, {"job_id", "outcome", "forecast"})
    if tuned:
        required = {"model", "geo_level", "geo_id", "spec_id", "origin_month", "target_month", "horizon",
                    "phase", "input_variant", "n_train", "companion_radius"}
        if not required.issubset(native_fields) or not required.issubset(reference_fields):
            raise ValueError("Tuned point reconciliation requires full model/date/input/stability metadata")
    if geo_level or geo_id:
        if jobs_path is None:
            raise ValueError("Filtered reconciliation requires the frozen forecast_jobs.csv")
        _, jobs = read_csv(jobs_path, {"job_id", "geo_level", "geo_id"})
        allowed = {row["job_id"] for row in jobs
                   if (not geo_level or row["geo_level"] == geo_level)
                   and (not geo_id or row["geo_id"] == geo_id)}
        native = [row for row in native if row["job_id"] in allowed]
        reference = [row for row in reference if row["job_id"] in allowed]
    unique(native, ("job_id", "outcome"), "native output")
    unique(reference, ("job_id", "outcome"), "Python reference")
    nmap = {(row["job_id"], row["outcome"]): row for row in native}
    pmap = {(row["job_id"], row["outcome"]): row for row in reference}
    missing, extra = sorted(pmap.keys()-nmap.keys()), sorted(nmap.keys()-pmap.keys())
    discrepancies: list[dict] = []
    numeric_fields = [name for name in ("forecast", "actual", "origin_level", "n_train", "n_raw", "companion_radius", "prior_lambda", "rate_prior_mean")
                      if name in native_fields and name in reference_fields]
    categorical_fields = [name for name in ("model", "geo_level", "geo_id", "spec_id", "origin_month", "target_month", "horizon",
                          "phase", "input_variant", "rate_mode", "seasonal", "lags", "window_months", "actual_train_start", "response_start")
                          if name in native_fields and name in reference_fields]
    max_forecast_abs_difference = 0.0
    for key in sorted(nmap.keys() & pmap.keys()):
        for field in categorical_fields:
            observed, expected = nmap[key][field].strip(), pmap[key][field].strip()
            if field in {"horizon", "seasonal", "lags", "window_months"}:
                agrees = numeric(observed) == numeric(expected)
            elif field in {"origin_month", "target_month", "actual_train_start", "response_start"}:
                agrees = observed[:7] == expected[:7]
            else:
                agrees = observed == expected
            if not agrees:
                discrepancies.append({"job_id": key[0], "outcome": key[1], "field": field, "native": observed, "python": expected})
        for field in numeric_fields:
            observed, expected = numeric(nmap[key][field]), numeric(pmap[key][field])
            if observed is None or expected is None:
                agrees = observed is None and expected is None and field != "forecast"
                difference = None
            else:
                difference = abs(observed-expected)
                agrees = difference <= rtol * max(1.0, abs(expected))
                if field in {"n_train", "n_raw"}:
                    agrees = observed == expected
                if field == "companion_radius":
                    agrees = agrees and ((observed < 1) == (expected < 1))
                if field == "forecast":
                    max_forecast_abs_difference = max(max_forecast_abs_difference, difference)
            if not agrees:
                discrepancies.append({"job_id": key[0], "outcome": key[1], "field": field,
                                      "native": observed, "python": expected, "absolute_difference": difference})
    passed = bool(reference) and not missing and not extra and not discrepancies
    return {
        "status": "point_forecasts_reconciled" if passed else "point_reconciliation_failed",
        "native_output_present": True, "cross_platform_reconciled": passed,
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "reference_sha256": sha256(reference_path), "native_sha256": sha256(native_path),
        "native_receipt_sha256": receipt_hash,
        "contract_version": TUNED_CONTRACT if tuned else "legacy_frozen_v1",
        "reference_rows": len(reference), "native_rows": len(native),
        "matched_rows": len(nmap.keys() & pmap.keys()),
        "tolerance": f"abs(native-reference) <= {rtol}*max(1,abs(reference)); n_train exact",
        "max_forecast_absolute_difference": max_forecast_abs_difference,
        "missing_native_keys": missing, "extra_native_keys": extra,
        "discrepancies": discrepancies,
        "scope": "Deterministic point outputs and shared metadata only. This does not validate posterior bands, model selection, vintage availability, or causal interpretation.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, default=DEFAULT_BASE / "stata_input/python_reference_forecasts.csv")
    parser.add_argument("--native", type=Path, default=DEFAULT_BASE / "stata_results/all_forecasts.csv")
    parser.add_argument("--jobs", type=Path, default=DEFAULT_BASE / "stata_input/forecast_jobs.csv")
    parser.add_argument("--native-status", type=Path, help="Native receipt; defaults beside --native for tuned handoffs")
    parser.add_argument("--output", type=Path, default=DEFAULT_BASE / "stata_point_reconciliation.json")
    parser.add_argument("--rtol", type=float, default=1e-7)
    parser.add_argument("--geo-level", choices=("county", "zip"))
    parser.add_argument("--geo-id")
    args = parser.parse_args()
    try:
        report = reconcile(args.reference, args.native, rtol=args.rtol, geo_level=args.geo_level,
                           geo_id=args.geo_id, jobs_path=args.jobs, native_status_path=args.native_status)
    except (ValueError, KeyError, OSError) as exc:
        report = {"status": "point_reconciliation_failed", "cross_platform_reconciled": False, "error": str(exc)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("status", "cross_platform_reconciled", "matched_rows", "error") if key in report}, indent=2))
    return 0 if report.get("cross_platform_reconciled") else 2 if report["status"] == "pending_native_stata_execution" else 1


if __name__ == "__main__":
    raise SystemExit(main())
