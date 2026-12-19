"""Load the prior Zillow facts and registration scope for release validation."""
from __future__ import annotations

import duckdb
import pandas as pd

from src.cleaning.common import OBSERVATION_COLUMNS
from src.cleaning.zillow import ZILLOW_SOURCE_IDS
from src.common.config import ProjectConfig

ZILLOW_APPEND_SOURCES = ZILLOW_SOURCE_IDS  # Legacy caller compatibility.
ZILLOW_HISTORY_POLICIES = ("latest_verified_history", "append_only")


def zillow_history_policy(config: ProjectConfig, source_id: str) -> str:
    policies = config.pipeline.get("source_history_update_policies", {})
    if not isinstance(policies, dict):
        raise ValueError("source_history_update_policies must be a mapping")
    for name, policy in policies.items():
        if name not in ZILLOW_SOURCE_IDS or policy not in ZILLOW_HISTORY_POLICIES:
            raise ValueError(f"Unsupported source history update policy: {name}={policy}")
    return policies.get(source_id, "replace")


def validate_zillow_refresh_dates(
    config: ProjectConfig,
    source_filter: str | None,
    start_date: str | None,
    end_date: str | None,
) -> None:
    """Reject global rebuild bounds that could truncate accepted Zillow history."""
    if not start_date and not end_date:
        return
    selected = config.selected_sources(source_filter)
    if any(
        source.source_id in ZILLOW_SOURCE_IDS
        and zillow_history_policy(config, source.source_id) in ZILLOW_HISTORY_POLICIES
        for source in selected
    ):
        raise ValueError(
            "Zillow history refresh does not accept --start-date or --end-date: "
            "these shared rebuild filters would truncate accepted history. "
            "Refresh the full history, then filter queries or exports."
        )


def load_accepted_zillow_history(
    config: ProjectConfig, source_id: str,
) -> tuple[pd.DataFrame, set[str]]:
    """Read observations and approved geography from live DuckDB, never raw files.

    The prior state is a coverage baseline, independent of any regenerated
    Parquet. Its values must never fill holes in a newer Zillow release.
    """
    if source_id not in ZILLOW_SOURCE_IDS:
        raise ValueError(f"Not an active Zillow source: {source_id}")
    database = config.root / config.pipeline["database_path"]
    if not database.is_file():
        raise FileNotFoundError(
            "Zillow history validation requires the existing accepted DuckDB. "
            "Provision the project state before refreshing."
        )
    columns = ", ".join(f'"{name}"' for name in OBSERVATION_COLUMNS)
    with duckdb.connect(str(database), read_only=True) as connection:
        accepted = connection.execute(
            f"SELECT {columns} FROM analytics.fact_housing_observation "
            "WHERE source_id = ? ORDER BY geo_id, variable_id, observation_date",
            [source_id],
        ).df()
        if "_zip_" in source_id:
            approved = connection.execute(
                "SELECT geo_id FROM metadata.geography WHERE geo_type = 'postal_zip' "
                "AND county_fips = '06037'"
            ).fetchall()
        else:
            approved = connection.execute(
                "SELECT geo_id FROM metadata.geography WHERE geo_type = 'county' "
                "AND state_fips = '06'"
            ).fetchall()
    if accepted.empty:
        raise ValueError(
            f"No accepted DuckDB history exists for {source_id}; an explicit initial "
            "source bootstrap is required before refresh."
        )
    return accepted, {str(row[0]) for row in approved}
