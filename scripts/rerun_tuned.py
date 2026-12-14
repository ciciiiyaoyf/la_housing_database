"""Run the reviewed tuning workflow in a separate local directory."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

import duckdb

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.forecasting.final_m7 import CUTOFF, DEBT_VARIABLE
from src.forecasting.recent_finance import M6_VARIABLE
from src.forecasting.recent_run import identity
from src.forecasting.tuning_run import code_fingerprint


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def input_dates(database, cutoff):
    """Show which target observations are actually available at the cutoff."""
    with duckdb.connect(str(database), read_only=True) as con:
        rows = con.execute("""
            WITH endpoints AS (
                SELECT geo_id, variable_id, max(observation_date)::DATE AS last_date
                FROM analytics.fact_housing_observation
                WHERE value IS NOT NULL AND observation_date <= ?::DATE
                  AND (geo_id = 'COUNTY_06037' OR starts_with(geo_id, 'ZIP_'))
                  AND variable_id IN ('zhvi','zori_smoothed_sa','active_inventory','homes_sold')
                GROUP BY geo_id, variable_id
            )
            SELECT IF(geo_id = 'COUNTY_06037', 'LA County', 'LA ZIP') AS area,
                   variable_id, max(last_date), count(*), countif(last_date = latest)
            FROM (SELECT *, max(last_date) OVER (
                PARTITION BY variable_id, geo_id = 'COUNTY_06037') AS latest FROM endpoints)
            GROUP BY 1, 2 ORDER BY 1, 2
        """, [cutoff]).fetchall()
    print("Most recent nonmissing inputs (locations at that date / locations with any history):")
    for area, variable, latest, total, current in rows:
        print(f"  {area} {variable}  {latest}  {current}/{total}")


def missing_finance(database):
    """Require actual LA inputs for the combined M5/M6/M7 stage."""
    missing = []
    with duckdb.connect(str(database), read_only=True) as con:
        tables = {row[0] for row in con.execute(
            "SELECT table_schema || '.' || table_name FROM information_schema.tables"
        ).fetchall()}
        for table, variable, count in (
            ("analytics.housing_finance_monthly_rt", M6_VARIABLE, "count(value)"),
            ("analytics.housing_finance_monthly_rt", DEBT_VARIABLE, "count(value)"),
            ("metadata.housing_finance_monthly_rt_lineage", DEBT_VARIABLE, "count(*)"),
        ):
            if table not in tables or not con.execute(
                f"SELECT {count} FROM {table} WHERE county_fips='06037' AND variable_id=? "
                "AND information_cutoff_date=CAST(? AS DATE)", [variable, CUTOFF]
            ).fetchone()[0]:
                missing.append(f"{table} / {variable} at {CUTOFF}")
        if "analytics.county_monthly_panel" not in tables or not con.execute(
            "SELECT count(*) FROM analytics.county_monthly_panel WHERE county_fips='06037' "
            "AND mortgage_payment_20pct_down IS NOT NULL AND mortgage_payment_10pct_down IS NOT NULL"
        ).fetchone()[0]:
            missing.append("analytics.county_monthly_panel / LA mortgage payments")
    return missing


def rerun(root, *, workers=4, as_of=None, resume=None, check=False):
    database = root / "database/housing.duckdb"
    base = root / "output/forecasting"
    review = base / "tuned_review"
    config = read_json(root / "config/forecasting_tuning.json")
    if config != read_json(review / "resolved_config.json"):
        raise ValueError("The tuning grid differs from the reviewed configuration.")
    reviewed_date = config["as_of"]
    if resume:
        output = (root / resume).resolve()
        if output.parent != base.resolve() or not output.name.startswith("rerun_"):
            raise ValueError("Resume requires an existing output/forecasting/rerun_* directory.")
        prior = read_json(output / "request.json")
        as_of = as_of or date.fromisoformat(prior["as_of"])
    else:
        output = base / datetime.now(timezone.utc).strftime("rerun_%Y%m%dT%H%M%S%fZ")

    live = identity(database)
    reviewed = read_json(review / "live_database_identity.json")
    config["as_of"] = as_of.isoformat() if as_of else reviewed_date
    config["output_directory"] = output.relative_to(root).as_posix()
    gaps = missing_finance(database)
    request = dict(as_of=config["as_of"], live=live, reviewed=reviewed, reviewed_as_of=reviewed_date,
                   config=config, source_code_sha256=code_fingerprint(), missing_finance=gaps)
    print(f"Reviewed facts ({reviewed_date} cutoff): {reviewed}")
    print(f"Live facts ({config['as_of']} cutoff): {live}")
    input_dates(database, config["as_of"])
    if live != reviewed or reviewed_date != config["as_of"]:
        print("Data fingerprint or date differs. Treat this as a new comparison.")
    else:
        print("Canonical fact fingerprint and date match. Compare results separately.")
    if gaps:
        print("Partial run. Skipping the combined M5/M6/M7 stage. Missing:", *gaps, sep="\n  ")
    if resume and prior != request:
        raise ValueError("Run settings, inputs or source changed. Start a new run without --resume.")
    if check:
        return 2 if gaps else 0

    config_file = output / "config.json"
    if resume:
        if read_json(config_file) != config:
            raise ValueError("Saved tuning configuration changed. Start a new run without --resume.")
    else:
        output.mkdir(parents=True)
        config_file.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        (output / "request.json").write_text(json.dumps(request, indent=2) + "\n", encoding="utf-8")
    print(f"Run directory (also used with --resume): {config['output_directory']}", flush=True)
    for stage in ("inputs", "county", "zip", "finance", "summarize"):
        if stage == "finance" and gaps:
            continue
        print(f"Starting {stage}...", flush=True)
        command = [sys.executable, "run_tuned_forecasting.py", "--config", str(config_file),
                   "--stage", stage, "--workers", str(workers)]
        if resume:
            command.append("--resume")
        subprocess.run(command, cwd=root, check=True)
    print(f"County and ZIP summaries: {output / 'summary'}")
    if gaps:
        print("Partial completion. Finance inputs were missing. See request.json.")
    return 2 if gaps else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--as-of", type=date.fromisoformat, help="Observation cutoff YYYY-MM-DD (default: reviewed cutoff)")
    parser.add_argument("--resume", type=Path, help="Resume a rerun directory printed by this script")
    parser.add_argument("--check", action="store_true", help="Compare facts and inspect finance inputs without fitting or writing")
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("workers must be positive")
    try:
        return rerun(ROOT, **vars(args))
    except (ValueError, OSError, duckdb.Error, subprocess.CalledProcessError) as exc:
        print(f"Rerun stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
