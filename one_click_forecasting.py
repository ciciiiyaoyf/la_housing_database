"""Run the project's Python forecasts from the local DuckDB, without downloading data."""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
GUIDE = "docs/forecasting_walkthrough.md"


def steps(root: Path, workers: int, tuned_as_of: date | None):
    """Keep each experiment in its own process. Several stages write the same macro layer."""
    recent = json.loads((root / "config/forecasting_recent_windows.json").read_text(encoding="utf-8"))
    recent_dir = recent["output_directory"]
    tuning = ["scripts/rerun_tuned.py", "--workers", str(workers)]
    if tuned_as_of:
        tuning.extend(["--as-of", tuned_as_of.isoformat()])
    return [
        ("Validate the workspace", ["run_pipeline.py", "--stage", "validate"]),
        ("Historical univariate exercises", [
            "run_forecasting.py", "--output", "output/forecasting/historical/week1"]),
        ("Historical LA payment comparison (10% and 20% down)", [
            "run_payment_forecasting.py", "--output", "output/forecasting/historical/payment"]),
        ("Fixed county, ZIP and finance models, then macro interpolation", [
            "run_final_forecasting.py", "--stage", "all"]),
        ("Fixed-model accuracy and published-input freshness", ["run_model_scorecard.py"]),
        ("Full, 60-month and 48-month training windows", [
            "run_recent_forecasting.py", "--stage", "all"]),
        ("Compare model and window pairs on matched locations", [
            "-m", "src.forecasting.recent_evidence", "--run", recent_dir,
            "--output", f"{recent_dir}/joint_review"]),
        ("Tune BVAR models, evaluate benchmarks and summarize", tuning),
    ]


def check_housing(connection, cutoff: str) -> None:
    """Count observed targets within the model geography, never registration rows alone."""
    counties, la, zips = connection.execute("""
        WITH coverage AS (
            SELECT geo_id,
                   countif(variable_id = 'zhvi') > 0 AS price,
                   countif(variable_id = 'active_inventory') > 0 AS inventory
            FROM analytics.fact_housing_observation
            WHERE value IS NOT NULL AND observation_date <= ?::DATE
              AND variable_id IN ('zhvi', 'active_inventory')
            GROUP BY geo_id
        )
        SELECT countif(price AND inventory AND geo_id IN (
                   SELECT geo_id FROM metadata.geography WHERE geo_type='county' AND state_fips='06')),
               countif(price AND inventory AND geo_id='COUNTY_06037'),
               countif(price AND geo_id IN (
                   SELECT 'ZIP_' || postal_zip FROM metadata.geography WHERE county_fips='06037'))
        FROM coverage
    """, [cutoff]).fetchone()
    print(f"Through {cutoff}: {counties} CA counties with price and inventory, "
          f"{zips} LA postal ZIPs with home values. Each fit checks its own history.")
    if not la or not counties or not zips:
        raise ValueError("Missing LA County home values/inventory or LA postal ZIP home values.")


def preflight(root: Path, tuned_as_of: date | None) -> int:
    """Check live inputs without creating a database, persisting estimates or fitting."""
    database = root / "database/housing.duckdb"
    if not database.is_file():
        raise FileNotFoundError(f"Missing {database}. Provision the full working project first.")

    import duckdb
    import pandas as pd
    from scripts.rerun_tuned import rerun
    from src.forecasting import final_m7, interpolation, payment_bvar, recent_finance

    fixed = json.loads((root / "config/forecasting_finalization.json").read_text(encoding="utf-8"))
    if tuned_as_of:
        tuning = json.loads((root / "config/forecasting_tuning.json").read_text(encoding="utf-8"))
        last_origin = pd.Period(max(tuning["validation_origins"]), freq="M")
        last_target = (last_origin + max(tuning["horizons"])).end_time.date()
        if tuned_as_of < last_target:
            raise ValueError(f"The final tuning validation target ends on {last_target}. "
                             "Choose a later --tuned-as-of date.")
    macro = fixed["interpolation"]
    if not macro["enabled"]:
        raise ValueError("The fixed scorecard requires the enabled interpolation stage.")
    with duckdb.connect(str(database), read_only=True) as connection:
        check_housing(connection, fixed["as_of"])
        interpolation._build_expected(connection, interpolation.read_config(root / macro["configuration"]))

    status = rerun(root, check=True, as_of=tuned_as_of)
    if status:
        print("Full workflow requires the finance inputs above. For a partial county/ZIP run, "
              "use scripts/rerun_tuned.py separately.", file=sys.stderr)
        return status
    panel, _, _ = payment_bvar.load_payment_inputs(database)
    if str(panel.dropna(how="all").index.max()) > fixed["as_of"][:7]:
        raise ValueError("Payment data extend beyond the fixed M5 study month. "
                         "Review the dated study or use scripts/rerun_tuned.py separately.")
    recent_finance.audit_m6(database)
    final_m7.load_inputs(database)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Print commands without opening DuckDB")
    mode.add_argument("--check", action="store_true", help="Check live inputs without writing or fitting")
    parser.add_argument("--workers", type=int, default=4, help="Parallel tuning workers (default 4)")
    parser.add_argument("--tuned-as-of", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="Change only the tuned study cutoff (default is the reviewed date)")
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers must be positive")
    if sys.platform == "win32" and args.workers > 61:
        parser.error("Windows supports at most 61 tuning workers")

    try:
        plan = steps(ROOT, args.workers, args.tuned_as_of)
        if not args.dry_run:
            import duckdb

            print("Checking the local DuckDB and finance inputs...", flush=True)
            try:
                status = preflight(ROOT, args.tuned_as_of)
            except duckdb.Error as exc:
                print(f"DuckDB check failed. {exc}\nClose other database clients and check "
                      f"the working project. See {GUIDE}.", file=sys.stderr)
                return 1
            if status:
                return status
            if args.check:
                print("Input checks passed. Full validation and model fits were not run.")
                return 0
        for number, (label, command) in enumerate(plan, start=1):
            print(f"\n[{number}/{len(plan)}] {label}", flush=True)
            print("python", *command, flush=True)
            if not args.dry_run:
                result = subprocess.run([sys.executable, *command], cwd=ROOT)
                if result.returncode:
                    print(f"Stopped at step {number} ({label}), exit {result.returncode}. "
                          f"See {GUIDE} for recovery.", file=sys.stderr)
                    return result.returncode
    except ImportError as exc:
        print(f"{exc}. Install requirements.txt with the project Python.", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"Forecasting stopped. {exc} See {GUIDE}.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted. The full workflow did not finish.", file=sys.stderr)
        return 130
    if not args.dry_run:
        print(f"All Python steps finished. Results are under {ROOT / 'output/forecasting'}.")
        print("Use the rerun directory printed above for tuned results. Check coverage and failures.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
