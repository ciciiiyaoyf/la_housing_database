"""Check fixed editions in an existing workspace without asserting provider freshness."""
from __future__ import annotations

from datetime import date
import os

import duckdb

from src.common.config import ProjectConfig, SourceConfig
from src.common.finance_checkpoint import _inside
from src.common.io import sha256_file
from src.common.stored_parquet import restore, signature
from src.validation.retained_sources import HUD, _signature, _verify_lineage, require_physical_tables

GROUP = "local_editions"
AHS = "census_ahs_2023_ca_table14a"
REASONS = {
    AHS: "Census publishes this table through Table Creator.",
    "cdc_wonder_natality_county": "The WONDER API excludes county births. The 2025 release is outside this edition.",
    "cdc_wonder_ucd_1999_2020_la_county": "Historical county deaths through 2017 avoid overlapping the next series.",
    "cdc_wonder_ucd_2018_2024_county": "The WONDER API excludes county deaths.",
    HUD: "New HUD-USPS data require authorized access.",
}


def use_local(config: ProjectConfig, sid: str, source_filter: str | None) -> bool:
    if sid not in REASONS or sid not in config.pipeline.get("source_groups", {}).get(GROUP, ()):
        return False
    if source_filter == GROUP:
        return True
    # Explicit single-source requests retain their existing acquisition rules.
    return source_filter is None and (sid != HUD or not os.getenv("HUDUSER_API_TOKEN", "").strip())


def _annual_coverage(con, source, config):
    sid = source.source_id
    county = None if sid == AHS else "06037"
    years = range(int(source.selected_start_date[:4]), int(source.selected_end_date[:4]) + 1)
    expected = {
        (date(year, 12, 31), variable, "STATE_06" if sid == AHS else "COUNTY_06037", "06", county, sid, True)
        for year in years for variable in source.key_variables
    }
    rows = con.execute(f"""
        SELECT observation_date::DATE, variable_id, geo_id, state_fips, county_fips, source_id,
               isfinite(value::DOUBLE)
        FROM clean.{sid}
    """).fetchall()
    if len(rows) != len(expected) or set(rows) != expected:
        raise ValueError(f"Incomplete or inconsistent annual coverage for {sid}")
    _verify_lineage(con, sid, original_allowed=True)
    # The collaborator may have the observations and their identity only.
    # Where the provider export exists, verify its bytes as well.
    for name, digest in con.execute(f"SELECT DISTINCT source_filename, checksum_sha256 FROM clean.{sid}").fetchall():
        folder = config.root / "data/raw" / source.raw_subdir
        path = _inside(config.root, folder / name)
        if path.parent != folder or (path.exists() and sha256_file(path) != digest):
            raise ValueError(f"Invalid archive path or checksum for {sid}")


def verify_local_edition(config: ProjectConfig, source: SourceConfig, *, restore_missing=False) -> None:
    """Verify the accepted source, its fact rows, provenance and generated input."""
    sid = source.source_id
    if sid not in REASONS:
        raise ValueError(f"Unsupported local edition {sid}")
    database = config.root / config.pipeline["database_path"]
    rel = f"data/clean/{sid}.parquet"
    path = _inside(config.root, config.root / rel)
    table = f"clean.{sid}"
    with duckdb.connect(str(database), read_only=True) as con:
        require_physical_tables(con, sid)
        expected = _signature(con, table)
        if not expected[0] or expected != _signature(
            con, "analytics.fact_housing_observation WHERE source_id=?", [sid]
        ):
            raise ValueError(f"Accepted clean and fact observations differ for {sid}")
        if sid != HUD:
            _annual_coverage(con, source, config)

        def validate_file(candidate):
            if _signature(con, "read_parquet(?)", [str(candidate)]) != expected:
                raise ValueError(f"{rel} differs from the accepted database. File preserved.")
            if sid == HUD:
                from src.validation.retained_hud import verify_retained_hud
                verify_retained_hud(con, config, staged_clean=candidate)

        if path.exists():
            validate_file(path)
        elif restore_missing:
            restore(con, config.root, rel, table, signature(con, table), validate=validate_file)
        else:
            raise FileNotFoundError(f"Missing {rel}. A refresh can restore it from verified DuckDB rows.")
