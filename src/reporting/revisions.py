"""Compare a validated refresh candidate with the previous accepted DuckDB.

Reports live beside their run receipt. Readers must check that publication
committed before attributing any comparison to an accepted refresh.
"""
from __future__ import annotations

import csv
from collections import Counter
import json
from pathlib import Path
import re

import duckdb

FACT = "analytics.fact_housing_observation"
IRS = "irs_soi_county_migration"
FACT_KEY = "source_id, variable_id, geo_id, observation_date"
# Most panels are keyed by date and geography. These products have different grains.
KEYS = {
    "irs_migration_lineage": "geo_id, observation_date, variable_id, migration_direction",
    "county_monthly_panel": "date, county_fips",
    "zip_monthly_panel": "date, postal_zip",
    "homebuying_cost_scenarios": "date, geo_id, scenario_name",
    "metro_quarterly_panel": "quarter_end",
    "nine_constructions": "row_type, source_row_key",
    "zip_market_regime_quarterly": "quarter_end, postal_zip",
    "la_zip_market_regime_summary_quarterly": "quarter_end, regime_id",
    "la_zip_market_regime_transitions_quarterly": "quarter_end, from_regime_id, to_regime_id",
    "housing_finance_monthly_hist": "county_fips, month, variable_id, estimate_variant",
    "housing_finance_monthly_rt": "information_cutoff_date, county_fips, month, variable_id, estimate_variant",
}


def _literal(path: Path) -> str:
    return "'" + str(path.resolve()).replace("'", "''") + "'"


def _export(con, path: Path, query: str) -> None:
    con.execute(f"COPY ({query}) TO {_literal(path)} (FORMAT CSV, HEADER)")


def _tables(con, db: str) -> set[str]:
    return {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_catalog=? AND table_schema='analytics'",
        [db],
    ).fetchall()}


def _prepare_facts(con, db: str, tables: set[str]) -> None:
    # A repeated key would turn a comparison into a many-to-many join.
    if con.execute(f"""
        SELECT 1 FROM {db}.{FACT} GROUP BY {FACT_KEY}
        HAVING count(*) > 1 OR source_id IS NULL OR variable_id IS NULL
            OR geo_id IS NULL OR observation_date IS NULL LIMIT 1
    """).fetchone():
        raise ValueError(f"Ambiguous observation key in {db} revision input")
    # Only the net IRS rows have two source files. Do not infer historical
    # filenames from newer archives when a legacy database recorded just one.
    has_lineage = "irs_migration_lineage" in tables
    pair = ""
    files = "f.source_filename"
    digests = "f.checksum_sha256"
    if has_lineage:
        pair = f"""LEFT JOIN (
            SELECT {FACT_KEY},
                   string_agg(source_filename, '|' ORDER BY migration_direction) AS files,
                   string_agg(checksum_sha256, '|' ORDER BY migration_direction) AS digests
            FROM {db}.analytics.irs_migration_lineage GROUP BY {FACT_KEY}
        ) p USING ({FACT_KEY})"""
        files = "coalesce(p.files, f.source_filename)"
        digests = "coalesce(p.digests, f.checksum_sha256)"
    con.execute(f"""
        CREATE TEMP VIEW {db}_obs AS
        SELECT {FACT_KEY}, f.unit, f.value, {files} AS files, {digests} AS digests,
               f.source_vintage, f.retrieved_at
        FROM {db}.{FACT} f {pair}
    """)


def _fact_changes(con, out: Path) -> dict:
    # Compare values before attaching filenames. This also keeps a routine
    # re-download with an updated timestamp out of the revision counts.
    con.execute(f"""
        CREATE TEMP TABLE changes AS
        WITH endpoints AS (
            SELECT source_id, variable_id, max(observation_date) AS last_date
            FROM previous_obs GROUP BY 1,2
        ), joined AS (
            SELECT {FACT_KEY}, a.unit AS old_unit, b.unit AS new_unit,
                   a.value AS old_value, b.value AS new_value,
                   a.source_id IS NOT NULL AS had_row, b.source_id IS NOT NULL AS has_row
            FROM previous_obs a FULL OUTER JOIN current_obs b USING ({FACT_KEY})
            WHERE a.source_id IS NULL OR b.source_id IS NULL OR a.value IS DISTINCT FROM b.value
               OR a.unit IS DISTINCT FROM b.unit OR a.source_id='{IRS}'
        )
        SELECT j.*, CASE
            WHEN NOT has_row AND old_value IS NULL THEN 'removed_blank'
            WHEN NOT has_row THEN 'removed'
            WHEN NOT had_row AND new_value IS NULL THEN 'added_blank'
            WHEN NOT had_row AND (last_date IS NULL OR observation_date>last_date) THEN 'new_observation'
            WHEN NOT had_row THEN 'historical_addition'
            WHEN old_unit IS DISTINCT FROM new_unit THEN 'unit_changed'
            WHEN old_value IS NOT DISTINCT FROM new_value THEN 'check_lineage'
            WHEN old_value IS NULL THEN 'backfilled'
            WHEN new_value IS NULL THEN 'newly_missing'
            ELSE 'revised' END AS kind
        FROM joined j LEFT JOIN endpoints USING(source_id, variable_id)
    """)
    # Detect legacy misattribution independently of the file's timestamp.
    con.execute(f"""
        CREATE TEMP TABLE detail AS
        SELECT {FACT_KEY}, old_unit, new_unit,
               CASE WHEN kind='check_lineage' THEN 'lineage_corrected' ELSE kind END AS change_type,
               old_value, new_value,
               CASE WHEN kind='revised' THEN new_value-old_value END AS difference,
               a.files AS previous_files, b.files AS current_files,
               a.digests AS previous_checksums, b.digests AS current_checksums,
               a.source_vintage AS previous_vintage, b.source_vintage AS current_vintage,
               a.retrieved_at AS previous_retrieval, b.retrieved_at AS current_retrieval
        FROM changes c LEFT JOIN previous_obs a USING ({FACT_KEY})
            LEFT JOIN current_obs b USING ({FACT_KEY})
        WHERE kind!='check_lineage'
           OR (starts_with(variable_id,'irs_soi_net_') AND NOT contains(a.files,'|') AND contains(b.files,'|'))
           OR (starts_with(variable_id,'irs_soi_in_') AND contains(a.files,'_outflow_') AND contains(b.files,'_inflow_'))
           OR (starts_with(variable_id,'irs_soi_out_') AND contains(a.files,'_inflow_') AND contains(b.files,'_outflow_'))
    """)
    _export(con, out / "observations.csv", """
        SELECT * FROM detail ORDER BY source_id,variable_id,abs(difference) DESC NULLS LAST,geo_id,observation_date
    """)
    _export(con, out / "largest_revisions.csv", """
        SELECT * FROM detail WHERE change_type='revised'
        QUALIFY row_number() OVER (
            PARTITION BY source_id,variable_id,old_unit ORDER BY abs(difference) DESC,geo_id,observation_date
        )=1 ORDER BY source_id,variable_id,old_unit
    """)
    kinds = ("revised", "backfilled", "newly_missing", "removed", "historical_addition",
             "new_observation", "added_blank", "removed_blank", "lineage_corrected", "unit_changed")
    counts = ", ".join(f"count(*) FILTER (WHERE change_type='{k}') AS {k}" for k in kinds)
    _export(con, out / "variables.csv", f"""
        WITH coverage AS (
            SELECT source_id, variable_id, count(*) AS previous_rows, count(value) AS previous_values
                FROM previous_obs GROUP BY 1,2
        ), updated AS (
            SELECT source_id, variable_id, count(*) AS current_rows, count(value) AS current_values
                FROM current_obs GROUP BY 1,2
        )
        SELECT source_id,variable_id,coalesce(previous_rows,0) AS previous_rows,
            coalesce(previous_values,0) AS previous_values,coalesce(current_rows,0) AS current_rows,
            coalesce(current_values,0) AS current_values, {counts}, max(abs(difference)) AS largest_absolute_revision
        FROM coverage FULL JOIN updated USING(source_id,variable_id)
            LEFT JOIN detail USING(source_id,variable_id)
        GROUP BY ALL ORDER BY source_id,variable_id
    """)
    _export(con, out / "files.csv", """
        SELECT * FROM (
            SELECT 'previous' AS snapshot,source_id,files,digests,source_vintage,retrieved_at,
                min(observation_date) AS first_date,max(observation_date) AS last_date,count(*) AS observations
            FROM previous_obs GROUP BY ALL
            UNION ALL
            SELECT 'current',source_id,files,digests,source_vintage,retrieved_at,
                min(observation_date),max(observation_date),count(*) FROM current_obs GROUP BY ALL
        ) ORDER BY source_id,snapshot,first_date,files
    """)
    totals = dict(zip(kinds, con.execute(f"SELECT {counts} FROM detail").fetchone()))
    totals["affected_variables"] = con.execute(
        "SELECT count(DISTINCT (source_id,variable_id)) FROM detail"
    ).fetchone()[0]
    return totals

def _products(con, out: Path, products: set[str], prior: set[str], current: set[str]) -> list[str]:
    """Actual numeric cell differences, not an inference about which input caused them."""
    affected = []
    with (out / "products.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["table", "added_rows", "removed_rows", "changed_cells",
                         "changed_numeric_columns", "added_numeric_columns", "removed_numeric_columns"])
        for name in sorted(products & (prior | current)):
            if name not in prior or name not in current:
                side = "current" if name in current else "previous"
                n = con.execute(f"SELECT count(*) FROM {side}.analytics.{name}").fetchone()[0]
                writer.writerow([name, n if name in current else 0, n if name in prior else 0, "", "", "", ""])
                affected.append(name)
                continue
            keys = KEYS.get(name, "date, geo_id")
            def measures(db):
                fields = con.execute(f"DESCRIBE {db}.analytics.{name}").fetchall()
                return {k for k, t, *_ in fields if k not in keys.split(", ")
                        and t.startswith(("DOUBLE", "FLOAT", "INTEGER", "BIGINT", "SMALLINT",
                                          "TINYINT", "DECIMAL", "BOOLEAN"))}
            old, new = measures("previous"), measures("current")
            shared = sorted(old & new)
            expressions = []
            for column in shared:
                col = '"' + column.replace('"', '""') + '"'
                expressions.append(f"count(*) FILTER (WHERE a.present AND b.present AND "
                                   f"a.{col} IS DISTINCT FROM b.{col})")
            query = f"""
                SELECT count(*) FILTER (WHERE a.present IS NULL),
                       count(*) FILTER (WHERE b.present IS NULL)
                       {', ' + ','.join(expressions) if expressions else ''}
                FROM (SELECT true AS present, * FROM previous.analytics.{name}) a
                FULL JOIN (SELECT true AS present, * FROM current.analytics.{name}) b USING ({keys})
            """
            added, removed, *diffs = con.execute(query).fetchone()
            changed = [c for c, n in zip(shared, diffs) if n]
            writer.writerow([name, added, removed, sum(diffs), "|".join(changed),
                             "|".join(sorted(new-old)), "|".join(sorted(old-new))])
            if added or removed or changed or old != new:
                affected.append(name)
    return affected


def _period_checks(root: Path, out: Path, accepted_ids, bounded: bool) -> dict:
    """Archive only coverage for sources accepted in this particular refresh."""
    totals = {}
    columns = ["source_id", "archive_period", "migration_direction", "revision_check",
               "download_status", "retrieved_at", "download_url", "relative_path", "checksum_sha256"]
    with (out / "period_checks.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for name in ("bps_revision_checks.csv", "irs_soi_migration_download.csv"):
            bps = name.startswith("bps")
            selected = {s for s in accepted_ids if (s.startswith("census_bps_") if bps else s == IRS)}
            if not selected:
                continue
            with (root / "output/coverage" / name).open(encoding="utf-8-sig", newline="") as source:
                for row in csv.DictReader(source):
                    if not bps:
                        row.update(source_id=IRS, revision_check="selected_pairs" if bounded else "all_published_pairs")
                    sid = row["source_id"]
                    if sid in selected:
                        writer.writerow(row)
                        totals.setdefault(sid, Counter())[row["download_status"]] += 1
    return totals


def build_revision_report(live: Path, candidate: Path, run_dir: Path, *, finance: bool = False,
                          accepted_ids=(), bounded: bool = False) -> dict:
    """Stage reports with the candidate. A failed publication never becomes a reported success."""
    from src.database.build import OPTIONAL_PARQUET_TABLES, PARQUET_TABLES

    out = run_dir / "revisions"
    out.mkdir()
    report = {"run_id": run_dir.name, "directory": f"output/refresh/{run_dir.name}/revisions"}
    with duckdb.connect() as con:
        con.execute("SET threads=4")
        con.execute(f"SET temp_directory={_literal(out / 'spill')}")
        con.execute(f"ATTACH {_literal(live)} AS previous (READ_ONLY)")
        con.execute(f"ATTACH {_literal(candidate)} AS current (READ_ONLY)")
        prior, current = _tables(con, "previous"), _tables(con, "current")
        if finance:
            products = {"housing_finance_monthly_hist", "housing_finance_monthly_rt"}
        else:
            products = {t.split(".")[-1] for t in (PARQUET_TABLES | OPTIONAL_PARQUET_TABLES)
                        if t.startswith("analytics.") and t != FACT}
            _prepare_facts(con, "previous", prior)
            _prepare_facts(con, "current", current)
            report["observations"] = _fact_changes(con, out)
            report["period_checks"] = _period_checks(run_dir.parents[2], out, accepted_ids, bounded)
        report["changed_products"] = _products(con, out, products, prior, current)
    return report


def show_revision_report(root: Path, run_id: str) -> None:
    """Only read a receipt for the requested run, including on --report."""
    if not re.fullmatch(r"(?:refresh_independent|integrated_refresh)_[0-9]{8}T[0-9]{12}Z", run_id):
        return
    path = root / "output/refresh" / run_id / "publication.json"
    if not path.is_file():
        return
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
        info = receipt.get("revisions")
        if not info or not receipt.get("published") or info["run_id"] != run_id:
            return
        if "observations" in info:
            for sid, totals in sorted(info.get("period_checks", {}).items()):
                print(f"  {sid}  " + ", ".join(f"{n} {status}" for status, n in sorted(totals.items())))
            counts = info["observations"]
            print(f"Historical revisions: {counts['revised']:,} numeric changes, "
                  f"{counts['backfilled']:,} backfilled, {counts['newly_missing']:,} newly missing, "
                  f"{counts['removed']:,} reported values removed, {counts['historical_addition']:,} "
                  f"historical additions, {counts['lineage_corrected']:,} IRS attribution corrections.")
            print(f"New observations: {counts['new_observation']:,}. "
                  f"Changed source variables including additions: {counts['affected_variables']:,}.")
        print(f"Changed products: {', '.join(info['changed_products']) or 'none'}. "
              f"Revision files: {info['directory']}/")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print(f"Revision receipt unavailable for {run_id}.")
