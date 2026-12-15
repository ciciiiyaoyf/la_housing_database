"""Internal forecasting sequence for the one-click workflow."""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path

from src.forecasting import (
    final_county,
    final_evidence,
    final_m7,
    final_operational,
    final_zip,
    finalization,
    interpolation_run,
    payment_bvar,
    recent_run,
    week1,
)
from stata.audit_contract import inspect_contract


def run_fixed(root: Path, destination: Path) -> None:
    """Fit the fixed study and extend exactly that baseline with interpolation."""
    root = root.resolve()
    destination = (root / destination).resolve()
    database = root / "database/housing.duckdb"
    fixed = destination / "fixed"
    payment = destination / "payment20"
    extension = destination / "interpolation"
    config = json.loads((root / "config/forecasting_finalization.json").read_text(encoding="utf-8"))
    if (config["lag"], config["prior_lambda"], config["common_holdback"], config["training_floor"]) != (
        3, 0.2, 6, "2015-01"
    ):
        raise ValueError("Frozen finalization contract changed. Review the specification before running.")
    if not config.get("interpolation", {}).get("enabled"):
        raise ValueError("The full study requires the authorized interpolation extension.")
    config["output_directory"] = fixed.relative_to(root).as_posix()
    config["m5_source_directory"] = payment.relative_to(root).as_posix()
    config["interpolation"]["output_directory"] = extension.relative_to(root).as_posix()
    fixed.mkdir(parents=True, exist_ok=True)
    (fixed / "resolved_config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")

    as_of = config["as_of"]
    target = config["example_target"]
    print("Fitting fixed ZIP models", flush=True)
    final_zip.run_zip(database, fixed / "zip", issue_month=config["issue_month"], as_of=as_of)
    print("Fitting fixed county models", flush=True)
    final_county.run_county(database, fixed / "county", as_of=as_of, example_target=target)
    print("Fitting payment and debt comparisons", flush=True)
    payment_bvar.run_payment_experiment(database, root / "config/forecasting_m5_finalization.yaml", payment)
    finalization.retain_m5(root, fixed / "m5", source=payment, as_of=as_of)
    final_m7.run(database, fixed / "m7", as_of=as_of)
    print("Producing operational forecasts and the fixed Stata package", flush=True)
    final_operational.run(
        database, fixed / "zip", fixed / "zip/config.json", fixed / "operational",
        issue_date=as_of, example_target=target,
    )
    finalization.assemble(root, fixed, as_of=as_of)
    audit = inspect_contract(fixed / "stata_input")
    (fixed / "stata_static_contract_audit.json").write_text(
        json.dumps(audit, indent=2, default=str), encoding="utf-8"
    )
    final_evidence.export_summary(root, fixed)
    finalization.package_delivery(root, fixed, as_of=as_of)

    print("Running the interpolation study against this run's fixed forecasts", flush=True)
    interpolation_run.run(
        root, baseline=fixed, output=extension, config=root / config["interpolation"]["configuration"]
    )


def run(root: Path, destination: Path, *, workers: int, tuned_as_of: date | None) -> None:
    """Run every study in order, stopping if any dependency fails."""
    from . import tuning

    root = root.resolve()
    destination = (root / destination).resolve()
    database = root / "database/housing.duckdb"
    print("Running historical benchmarks", flush=True)
    week1.run_week1(database, root / "config/forecasting_week1.yaml", destination / "historical/week1")
    print("Running the historical payment experiment", flush=True)
    payment_bvar.run_payment_experiment(
        database, root / "config/forecasting_m5_payment.yaml", destination / "historical/payment"
    )
    run_fixed(root, destination)
    print("Comparing recent training windows", flush=True)
    recent_run.run(root, root / "config/forecasting_recent_windows.json", output=destination / "recent")
    print("Tuning and evaluating BVAR models", flush=True)
    tuning.run(root, destination / "tuned", workers=workers, as_of=tuned_as_of)
