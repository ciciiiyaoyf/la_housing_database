"""Validate exported native-Stata inputs without executing or compiling Stata.

This module uses the standard library and never queries/changes DuckDB. The
project exporter, not this checker, is responsible for supplying live-DB inputs.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_BASE = Path(__file__).resolve().parents[1] / "output/forecasting/finalization_2026_12_10"
REQUIRED = {
    "data/variable_contract.csv": {"alias"},
    "data/model_panel.csv": {"geo_level", "geo_id", "month"},
    "model_specifications.csv": {"spec_id", "family", "variables", "lags", "lambda", "window_months", "model_type"},
    "forecast_jobs.csv": {"job_id", "geo_level", "geo_id", "spec_id", "origin_month", "phase", "horizon", "train_start", "outcomes"},
    "selected_models.csv": {"geo_level", "geo_id", "outcome", "horizon", "spec_id"},
    "python_reference_forecasts.csv": {"job_id", "outcome", "forecast"},
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def month_number(value: str) -> int:
    if not re.fullmatch(r"\d{4}-\d{2}(?:-\d{2})?", value or ""):
        raise ValueError(f"Invalid month/date: {value!r}")
    parsed = datetime.strptime(value, "%Y-%m-%d" if len(value) == 10 else "%Y-%m")
    return parsed.year * 12 + parsed.month - 1


def read_csv(path: Path, required: set[str]) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames or []
        if len(fields) != len(set(fields)):
            raise ValueError(f"Duplicate column names: {path.name}")
        if not required.issubset(fields):
            raise ValueError(f"Missing columns in {path.name}: {sorted(required-set(fields))}")
        rows = list(reader)
    if any(None in row for row in rows):
        raise ValueError(f"Malformed CSV row: {path.name}")
    return fields, rows


def integer(value: str, minimum: int, maximum: int) -> int:
    numeric = float(value)
    if not math.isfinite(numeric) or numeric != int(numeric) or not minimum <= numeric <= maximum:
        raise ValueError(f"Expected integer in [{minimum},{maximum}], received {value!r}")
    return int(numeric)


def numeric(value: str) -> float | None:
    if value is None or value.strip() in {"", "."}:
        return None
    answer = float(value)
    if not math.isfinite(answer):
        raise ValueError(f"Nonfinite numeric value {value!r}")
    return answer


def unique(rows: list[dict[str, str]], columns: tuple[str, ...], label: str) -> None:
    keys = [tuple(row[column] for column in columns) for row in rows]
    if len(keys) != len(set(keys)):
        raise ValueError(f"Duplicate {label} key on {columns}")


def geography(level: str, identifier: str) -> None:
    prefix = {"zip": "ZIP_", "county": "COUNTY_"}.get(level)
    if prefix is None or not re.fullmatch(prefix + r"\d{5}", identifier):
        raise ValueError(f"Invalid geography identity: {(level, identifier)!r}")


def pipe_list(value: str, label: str) -> list[str]:
    result = value.split("|")
    if any(not item for item in result) or len(result) != len(set(result)):
        raise ValueError(f"Empty or duplicate token in {label}: {value!r}")
    return result


def inspect_contract(input_dir: Path, *, require_manifest: bool = True) -> dict[str, Any]:
    """Raise on structural faults; return explicitly non-execution evidence."""
    input_dir = Path(input_dir)
    datasets = {name: read_csv(input_dir / name, required) for name, required in REQUIRED.items()}
    inventory = {name: {"sha256": sha256(input_dir / name), "rows": len(data[1])} for name, data in datasets.items()}
    contract_fields, contract = datasets["data/variable_contract.csv"]
    transform_field = "transform" if "transform" in contract_fields else "transformation"
    if transform_field not in contract_fields or not contract:
        raise ValueError("A nonempty transform/transformation dictionary is required")
    unique(contract, ("alias",), "variable dictionary")
    transforms: dict[str, str] = {}
    for row in contract:
        alias, transform = row["alias"], row[transform_field]
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,19}", alias):
            raise ValueError(f"Invalid or long Stata alias: {alias!r}")
        if transform not in {"logdiff100", "level"}:
            raise ValueError(f"Unsupported transformation: {transform!r}")
        transforms[alias] = transform
    panel_fields, panel = datasets["data/model_panel.csv"]
    if not set(transforms).issubset(panel_fields):
        raise ValueError("Panel lacks one or more contracted variable aliases")
    panel_index: dict[tuple[str, str, int], dict[str, float | None]] = {}
    dates: dict[tuple[str, str], list[int]] = {}
    for row in panel:
        geography(row["geo_level"], row["geo_id"])
        geo = row["geo_level"], row["geo_id"]
        month = month_number(row["month"])
        key = *geo, month
        if key in panel_index:
            raise ValueError(f"Duplicate geography/month: {key}")
        panel_index[key] = {alias: numeric(row[alias]) for alias in transforms}
        dates.setdefault(geo, []).append(month)
    for geo, months in dates.items():
        if max(months) - min(months) + 1 != len(months):
            raise ValueError(f"Panel calendar contains a gap: {geo}")
    _, spec_rows = datasets["model_specifications.csv"]
    unique(spec_rows, ("spec_id",), "specification")
    specs: dict[str, dict[str, Any]] = {}
    for row in spec_rows:
        names = pipe_list(row["variables"], "variables")
        if len(row["spec_id"]) > 244 or not row["spec_id"]:
            raise ValueError("Empty or overlong specification ID")
        if not set(names).issubset(transforms):
            raise ValueError(f"Unknown variables in {row['spec_id']}")
        lag = integer(row["lags"], 1, 6)
        window = integer(row["window_months"], 0, 60)
        if lag not in {1, 3, 6} or window not in {0, 60}:
            raise ValueError("Unsupported lag/window contract")
        if row["model_type"] not in {"BVAR", "AR", "NAIVE"}:
            raise ValueError("Unsupported model_type")
        lam = numeric(row["lambda"])
        if row["model_type"] == "BVAR" and (lam is None or lam <= 0):
            raise ValueError("BVAR prior lambda must be positive")
        specs[row["spec_id"]] = {**row, "names": names, "lag": lag, "window": window}
    _, jobs = datasets["forecast_jobs.csv"]
    if not jobs:
        raise ValueError("The frozen job schedule is empty")
    unique(jobs, ("job_id",), "job")
    warnings: list[str] = []
    requested_keys: set[tuple[str, str]] = set()
    current_keys: set[tuple[str, str, str, int, str, str]] = set()
    scheduled_outcomes: dict[tuple, set[str]] = {}
    for job in jobs:
        if not re.fullmatch(r"\d+", job["job_id"]):
            raise ValueError("job_id must be an integer string for deterministic Stata seeds")
        integer(job["job_id"], 1, 2147483647 - 20261209)
        geography(job["geo_level"], job["geo_id"])
        if job["spec_id"] not in specs:
            raise ValueError(f"Job refers to unknown specification: {job['spec_id']}")
        spec = specs[job["spec_id"]]
        phase = job["phase"]
        if phase not in {"validation", "retrospective", "current", "exploratory"}:
            raise ValueError(f"Unknown job phase: {phase}")
        source_phase = job.get("source_phase", "")
        if source_phase not in {"", "operational"} or (source_phase == "operational" and phase != "current"):
            raise ValueError("Operational source policy must remain a separate current-job context")
        if re.match(r"M6(?:$|[_-])", spec["family"], re.IGNORECASE):
            raise ValueError("M6 is discontinued for this iteration")
        outcomes = pipe_list(job["outcomes"], "outcomes")
        if not set(outcomes).issubset(spec["names"]):
            raise ValueError("Requested outcomes must be endogenous model variables")
        if job["geo_level"] == "zip" and set(outcomes) & {"ci", "cs", "cn", "cu"}:
            raise ValueError("Shared county controls cannot be represented as ZIP targets")
        horizon = integer(job["horizon"], 1, 60)
        origin, start = month_number(job["origin_month"]), month_number(job["train_start"])
        if start > origin:
            raise ValueError("Training starts after forecast origin")
        if spec["window"]:
            start = max(start, origin - spec["window"] + 1)
        if job.get("issue_month"):
            issue = month_number(job["issue_month"])
            if phase == "current" and origin > issue:
                raise ValueError("Current job uses observations after its issue month")
        if job.get("reference_target_date") and month_number(job["reference_target_date"]) != origin + horizon:
            raise ValueError("Reference target does not equal origin plus horizon")
        for month in range(start, origin + 1):
            values = panel_index.get((job["geo_level"], job["geo_id"], month))
            if values is None:
                raise ValueError(f"Missing training month for job {job['job_id']}")
            for alias in spec["names"]:
                value = values[alias]
                if value is None or (transforms[alias] == "logdiff100" and value <= 0):
                    raise ValueError(f"Invalid training value for job {job['job_id']}, variable {alias}")
        n_response = origin - start + 1 - 7
        q = 1 + len(spec["names"]) * spec["lag"]
        minimum = max(36, spec["lag"] + 13 if spec["model_type"] == "AR" else q + 12)
        if spec["model_type"] != "NAIVE" and n_response < minimum:
            warnings.append(f"Job {job['job_id']}: only {n_response} responses; native fit requires {minimum}")
        observation_key = (job["geo_level"], job["geo_id"], job["spec_id"], phase, source_phase, horizon, job["origin_month"][:7])
        already = scheduled_outcomes.setdefault(observation_key, set())
        if already.intersection(outcomes):
            raise ValueError(f"Duplicate scheduled forecast keys: {observation_key}")
        already.update(outcomes)
        for outcome in outcomes:
            requested_keys.add((job["job_id"], outcome))
            if phase == "current":
                current_key = job["geo_level"], job["geo_id"], outcome, horizon, job["spec_id"], source_phase
                if current_key in current_keys:
                    raise ValueError("Multiple current origins for the same frozen specification key")
                current_keys.add(current_key)
    _, selected = datasets["selected_models.csv"]
    unique(selected, ("geo_level", "geo_id", "outcome", "horizon"), "selected map")
    for row in selected:
        geography(row["geo_level"], row["geo_id"])
        horizon = integer(row["horizon"], 1, 60)
        if row["spec_id"] not in specs or row["outcome"] not in specs[row["spec_id"]]["names"]:
            raise ValueError("Selected map refers to an unknown specification/outcome")
        key = row["geo_level"], row["geo_id"], row["outcome"], horizon, row["spec_id"], ""
        if key not in current_keys:
            warnings.append(f"Frozen selection has no current job: {key}")
    operational_path = input_dir / "operational_selected_models.csv"
    operational_rows = 0
    if operational_path.exists():
        _, operational = read_csv(operational_path, {"geo_level", "geo_id", "outcome", "selection_horizon", "spec_id", "march_2027_horizon"})
        unique(operational, ("geo_level", "geo_id", "outcome", "selection_horizon"), "operational policy map")
        operational_rows = len(operational)
        inventory["operational_selected_models.csv"] = {"sha256": sha256(operational_path), "rows": operational_rows}
        for row in operational:
            geography(row["geo_level"], row["geo_id"])
            if not row["spec_id"]:
                continue  # Blocked operational policies remain explicit rows.
            if row["spec_id"] not in specs:
                raise ValueError("Unknown operational specification")
            horizons = {integer(row["selection_horizon"], 1, 60), integer(row["march_2027_horizon"], 1, 60)}
            for horizon in horizons:
                key = row["geo_level"], row["geo_id"], row["outcome"], horizon, row["spec_id"], "operational"
                if key not in current_keys:
                    warnings.append(f"Operational policy has no current job: {key}")
    _, reference = datasets["python_reference_forecasts.csv"]
    unique(reference, ("job_id", "outcome"), "Python point reference")
    for row in reference:
        if (row["job_id"], row["outcome"]) not in requested_keys or numeric(row["forecast"]) is None:
            raise ValueError("Python reference has an unscheduled or missing forecast")
    manifest_path = input_dir / "input_manifest.json"
    manifest_hash = None
    if require_manifest or manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if not isinstance(manifest, dict):
            raise ValueError("Input provenance manifest must be a JSON object")
        manifest_hash = sha256(manifest_path)
        # Accept either file->digest records or file->metadata with sha256.
        declared = manifest.get("files", manifest.get("input_files", manifest.get("csv_sha256", {})))
        if isinstance(declared, dict):
            for name, record in declared.items():
                expected = record.get("sha256") if isinstance(record, dict) else record
                if name in inventory and isinstance(expected, str) and expected != inventory[name]["sha256"]:
                    raise ValueError(f"Input checksum disagrees with provenance manifest: {name}")
    return {
        "status": "static_contract_passed_native_execution_not_performed",
        "stata_executed": False, "syntax_compiled_in_stata": False,
        "cross_platform_reconciled": False,
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_directory": str(input_dir.resolve()), "input_files": inventory,
        "manifest_sha256": manifest_hash, "approved_jobs": len(jobs),
        "native_source_sha256": {path.name: sha256(path) for path in sorted(Path(__file__).parent.glob("*.do"))},
        "scheduled_outcomes": len(requested_keys), "reference_outcomes": len(reference),
        "operational_policy_rows": operational_rows,
        "geography_counts": {level: sum(geo[0] == level for geo in dates) for level in ("zip", "county")},
        "warnings": warnings,
        "limitation": "CSV/coverage checks do not compile Mata, execute Stata, verify licensing, or establish forecast performance.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=DEFAULT_BASE / "stata_input")
    parser.add_argument("--output", type=Path, default=DEFAULT_BASE / "stata_static_contract_audit.json")
    args = parser.parse_args()
    try:
        report = inspect_contract(args.input_dir)
    except (ValueError, OSError, KeyError) as exc:
        report = {"status": "static_contract_failed", "stata_executed": False, "error": str(exc)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("status", "stata_executed", "approved_jobs", "error") if key in report}, indent=2))
    return 0 if report["status"].startswith("static_contract_passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
