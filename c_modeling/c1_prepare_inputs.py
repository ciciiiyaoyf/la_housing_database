"""Check live coverage, finance dependencies, lineage and structural QA before fitting."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import subprocess
import sys

import duckdb
import pandas as pd

from src.forecasting import final_m7, interpolation, payment_bvar, recent_finance
from src.forecasting.final_m7 import CUTOFF, DEBT_VARIABLE
from src.forecasting.recent_finance import M6_VARIABLE
from src.forecasting.recent_run import identity
from c_modeling import tuning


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


def run(root: Path, *, tuned_as_of: date | None) -> dict:
    database = root / "database/housing.duckdb"
    if not database.is_file():
        raise FileNotFoundError(f"Missing {database}. Provision the full working project first.")

    fixed = json.loads((root / "config/forecasting_finalization.json").read_text(encoding="utf-8"))
    grid = tuning.settings(root, tuned_as_of)
    last_origin = pd.Period(max(grid["validation_origins"]), freq="M")
    last_target = (last_origin + max(grid["horizons"])).end_time.date()
    if date.fromisoformat(grid["as_of"]) < last_target:
        raise ValueError(f"The final tuning validation target ends on {last_target}. "
                         "Choose a later --tuned-as-of date.")
    macro = fixed["interpolation"]
    if not macro["enabled"]:
        raise ValueError("The fixed scorecard requires the enabled interpolation stage.")
    with duckdb.connect(str(database), read_only=True) as connection:
        check_housing(connection, fixed["as_of"])
        interpolation._build_expected(connection, interpolation.read_config(root / macro["configuration"]))

    input_dates(database, grid["as_of"])
    gaps = missing_finance(database)
    if gaps:
        raise ValueError("Missing required finance inputs or lineage:\n  " + "\n  ".join(gaps))
    panel, _, _ = payment_bvar.load_payment_inputs(database)
    if str(panel.dropna(how="all").index.max()) > fixed["as_of"][:7]:
        raise ValueError("Payment data extend beyond the fixed M5 study month. Review the dated study.")
    recent_finance.audit_m6(database)
    final_m7.load_inputs(database)
    before = identity(database)
    reviewed = json.loads((root / "output/forecasting/tuned_review/live_database_identity.json").read_text())
    if before != reviewed or (tuned_as_of and grid["as_of"] != tuning.settings(root, None)["as_of"]):
        print("Compare this run separately from the reviewed study. The inputs or cutoff differ.")
    sys.stdout.flush()
    # Release the validator's large working frames before fitting the ZIP models.
    subprocess.run([sys.executable, "run_pipeline.py", "--stage", "validate"], cwd=root, check=True)
    if identity(database) != before:
        raise ValueError("Canonical observations changed during input checks.")
    return before
