"""Load the authoritative accepted Zillow history for append-only cleaning."""
from __future__ import annotations

import duckdb
import pandas as pd

from src.cleaning.common import OBSERVATION_COLUMNS
from src.common.config import ProjectConfig

ZILLOW_APPEND_SOURCES = frozenset({
    "zillow_county_zhvi", "zillow_zip_zhvi",
    "zillow_county_zori_smoothed_sa", "zillow_zip_zori_smoothed_sa",
})


def zillow_history_policy(config: ProjectConfig, source_id: str) -> str:
    policies = config.pipeline.get("source_history_update_policies", {})
    if not isinstance(policies, dict):
        raise ValueError("source_history_update_policies must be a mapping")
    for name, policy in policies.items():
        if name not in ZILLOW_APPEND_SOURCES or policy != "append_only":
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
        source.source_id in ZILLOW_APPEND_SOURCES
        and zillow_history_policy(config, source.source_id) == "append_only"
        for source in selected
    ):
        raise ValueError(
            "Append-only Zillow refresh does not accept --start-date or --end-date: "
            "these shared rebuild filters would truncate accepted history. "
            "Refresh the full history, then filter queries or exports."
        )


def load_accepted_zillow_history(
    config: ProjectConfig, source_id: str,
) -> tuple[pd.DataFrame, set[str]]:
    """Read observations and approved geography from live DuckDB, never raw files.

    A missing database is an explicit provisioning error. An append-only rebuild
    cannot reconstruct accepted, possibly mixed-vintage history from the newest
    raw file alone. Restore the accepted project state before cleaning.
    """
    if source_id not in ZILLOW_APPEND_SOURCES:
        raise ValueError(f"Not an active Zillow source: {source_id}")
    database = config.root / config.pipeline["database_path"]
    if not database.is_file():
        raise FileNotFoundError(
            "Append-only Zillow cleaning requires the existing accepted DuckDB. "
            "Provision/restore the accepted project state; do not replace its "
            "history with the newest raw file."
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
            "source bootstrap is required before append-only refresh."
        )
    return accepted, {str(row[0]) for row in approved}
