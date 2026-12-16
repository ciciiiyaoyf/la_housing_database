"""Verify retained observations independently of completeness of local archives."""
from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import re

import duckdb
import pandas as pd

from src.cleaning.common import OBSERVATION_COLUMNS
from src.common.refresh_summary import read_source_report
from src.common.transformation_log import current_run_id


HUD = "hud_usps_ncwm_quarterly"
ABSENT = {"raw_snapshot_present", "manifest_present", "checksum_present", "retrieval_timestamp_present"}
RETAINED = {"failed_retained_previous", "retained_previous_not_refreshed"}
LOCAL_STATUS = "verified_local_edition"
UNSELECTED_STATUS = "retained_outside_selection"


def _signature(con, relation, args=()):
    # These sources report numeric measures. A reported integer can be stored
    # as 12 in clean and "12.0" in the combined fact. Reject nonnumeric text.
    columns = ", ".join(
        f'"{col}"::DOUBLE' if col in {"value", "reported_value"} else f'"{col}"'
        for col in OBSERVATION_COLUMNS
    )
    return con.execute(f"""
        SELECT count(*), bit_xor(h), sum(h::HUGEINT), min(d), max(d)
        FROM (SELECT hash({columns}) AS h, observation_date AS d FROM {relation})
    """, args).fetchone()


def _verify_lineage(con, sid, *, original_allowed=False):
    # A filename or the presence of a clean table alone cannot prove origin.
    bad = con.execute(f"""
        WITH origins AS (
            SELECT DISTINCT source_id, source_vintage AS data_vintage, retrieved_at,
                            source_filename, checksum_sha256 FROM clean."{sid}"
        )
        SELECT count(*) FROM (
            SELECT o.* FROM origins o LEFT JOIN raw.file_manifest m
              USING (source_id, data_vintage, retrieved_at, source_filename, checksum_sha256)
            GROUP BY ALL
            HAVING count(m.source_id) <> 1
                OR count(*) FILTER (WHERE m.ingestion_status='retained_from_accepted_database'
                    OR (? AND m.ingestion_status IN ('downloaded', 'manually_imported'))) <> 1
                OR o.source_id <> ? OR trim(o.source_filename)='' OR trim(o.data_vintage)=''
                OR try_cast(o.retrieved_at AS TIMESTAMPTZ) IS NULL
                OR NOT regexp_full_match(o.checksum_sha256, '[a-fA-F0-9]{{64}}')
        )
    """, [original_allowed, sid]).fetchone()[0]
    if bad:
        raise ValueError("Missing, invalid or ambiguous retained file identities in DuckDB")


def require_physical_tables(con, sid):
    physical = con.execute("""
        SELECT count(*) FROM information_schema.tables WHERE table_catalog=current_database()
        AND table_type='BASE TABLE' AND ((table_schema='clean' AND table_name=?)
        OR (table_schema='analytics' AND table_name='fact_housing_observation'))
    """, [sid]).fetchone()[0]
    if physical != 2:
        raise ValueError("Physical clean and fact tables required")


def _verify_copy(config, con, prior, sid, row):
    rel = f"data/clean/{sid}.parquet"
    status = row.get("clean_refresh_status")
    local = (status == LOCAL_STATUS and sid in config.pipeline.get("source_groups", {}).get("local_editions", ()))
    unselected = status == UNSELECTED_STATUS and sid.startswith("census_acs_5year_")
    if not (local or unselected or status in RETAINED) or any(
        row.get(k) for k in ("latest_raw_path", "latest_checksum_sha256", "latest_retrieved_at")
    ) or str(row.get("archive_verified")).lower() != "false":
        raise ValueError("Source was not retained with absent local archives")
    if not re.fullmatch("[a-z0-9_]+", sid):
        raise ValueError("Invalid source identifier")
    table = f'clean."{sid}"'
    for db in (con,) if con is prior else (con, prior):
        require_physical_tables(db, sid)
    expected = _signature(prior, table)
    if not expected[0] or expected[3] is None:
        raise ValueError("Empty or undated accepted observations")
    for prefix in ("prior", "refreshed"):
        if (row.get(f"{prefix}_clean_path") != rel
                or int(row[f"{prefix}_clean_row_count"]) != expected[0]
                or pd.Timestamp(row[f"{prefix}_clean_first_observation"]) != expected[3]
                or pd.Timestamp(row[f"{prefix}_clean_latest_observation"]) != expected[4]):
            raise ValueError("Recorded retained coverage differs from accepted data")
    facts = "analytics.fact_housing_observation WHERE source_id=?"
    if (prior is not con and (_signature(con, table) != expected or _signature(prior, facts, [sid]) != expected)
            or _signature(con, facts, [sid]) != expected
            or _signature(con, "read_parquet(?)", [str(config.root / rel)]) != expected
            or _signature(con, "read_parquet(?) WHERE source_id=?",
                          [str(config.root / "data/final/fact_housing_observation.parquet"), sid]) != expected):
        raise ValueError("Clean, fact, Parquet or previously accepted observations differ")
    if sid == HUD:
        from src.validation.retained_hud import verify_retained_hud
        verify_retained_hud(con, config)
    else:
        _verify_lineage(con, sid)


def check_raw_inventory(config, failures: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Keep the raw inventory unchanged. Split analytical blockers from verified retention."""
    empty = failures.iloc[:0].copy()
    allowed = set(config.pipeline.get("retained_observation_sources", ()))
    if failures.empty or not allowed or config.pipeline.get("source_refresh_failure_policy") != "retain_accepted_continue":
        return failures, empty
    database = config.root / config.pipeline["database_path"]
    if not database.is_file():
        return failures, empty
    errors, warnings = [], []
    with ExitStack() as stack:
        con = stack.enter_context(duckdb.connect(str(database), read_only=True))
        prior = con
        run = current_run_id(config.root)
        if run:
            live = config.pipeline.get("_accepted_database_path")
            if not live or Path(live).resolve() == database.resolve():
                return failures, empty
            prior = stack.enter_context(duckdb.connect(str(live), read_only=True))
        if not run or run.startswith("integrated_refresh_"):
            # Both standalone validation and the finance phase consume the
            # previously accepted general run. A finance candidate still has
            # to match the separate prior database and the working files.
            try:
                runs = prior.execute("SELECT source_run_id FROM metadata.transformation_publication").fetchall()
            except duckdb.Error:
                return failures, empty
            if len(runs) != 1 or not runs[0][0]:
                return failures, empty
            run = runs[0][0]
        report = read_source_report(config.root)
        if report is None or "refresh_run_id" not in report or not report.refresh_run_id.eq(run).all():
            return failures, empty
        for record in failures.to_dict("records"):
            sid = record["source_id"]
            missing = set(str(record.get("issue", "")).split("|"))
            rows = report.loc[report.source_id.eq(sid)]
            if sid not in allowed or missing != ({"raw_snapshot_present"} if sid == HUD else ABSENT) or len(rows) != 1:
                errors.append(record)
                continue
            try:
                _verify_copy(config, con, prior, sid, rows.iloc[0].to_dict())
            except (OSError, ValueError, TypeError, KeyError, duckdb.Error) as exc:
                errors.append({**record, "retention_check": str(exc)})
            else:
                warnings.append({**record, "retention_check": "verified_accepted_observations_only"})
    return (pd.DataFrame(errors) if errors else empty, pd.DataFrame(warnings) if warnings else empty)
