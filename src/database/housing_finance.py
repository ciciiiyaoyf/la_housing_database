"""Register housing-finance Versions B and C in DuckDB.

This module owns only the new monthly-version objects.  In particular, it
does not create, replace, drop, or otherwise reference Version A objects.
Version C discovery exposes only observation/lineage pairs committed by a
valid completion marker.  The legacy flat pair is accepted only when it has
the same checksum-gated marker and no valid append-only partitions exist.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import duckdb

from src.common.io import sha256_file
from src.common.stored_parquet import signature


VERSION_B_OBSERVATIONS = "analytics.housing_finance_monthly_hist"
VERSION_B_LINEAGE = "metadata.housing_finance_monthly_hist_lineage"
VERSION_B_LA_VIEW = "analytics.v_la_version_b_monthly_hist"

VERSION_C_OBSERVATIONS = "analytics.housing_finance_monthly_rt"
VERSION_C_LINEAGE = "metadata.housing_finance_monthly_rt_lineage"
VERSION_C_LA_VIEW = "analytics.v_la_version_c_monthly_rt"
VERSION_C_LATEST_VIEW = "analytics.v_latest_version_c_monthly_rt"
VERSION_C_LATEST_LA_VIEW = "analytics.v_la_latest_version_c_monthly_rt"

_LA_COUNTY_FIPS = "06037"
_COMPLETION_SCHEMA_VERSION = "housing_finance_output_pair_v1"
_CUTOFF_PARTITION_PREFIX = "information_cutoff_date="
_C_PART_FILENAME = "part.parquet"
_REGISTRATION_KEYS = (
    "version_b_observation_files",
    "version_b_lineage_files",
    "version_c_observation_files",
    "version_c_lineage_files",
)


def _parquet_files(path: Path) -> list[Path]:
    """Return deterministic Parquet inputs without following an absent path."""

    if path.is_file():
        return [path] if path.suffix.casefold() == ".parquet" else []
    if not path.is_dir():
        return []
    return sorted(
        candidate
        for candidate in path.rglob("*")
        if candidate.is_file() and candidate.suffix.casefold() == ".parquet"
    )


def _relative_path(project_root: Path, path: Path) -> str | None:
    try:
        relative = path.resolve().relative_to(project_root.resolve())
    except (OSError, ValueError):
        return None
    return relative.as_posix()


def _valid_completion_marker(
    project_root: Path,
    *,
    marker_path: Path,
    observation_path: Path,
    lineage_path: Path,
    cutoff: str | None,
    version: str = "C",
) -> bool:
    """Return whether a marker commits this exact monthly output pair."""

    if not (
        marker_path.is_file()
        and observation_path.is_file()
        and lineage_path.is_file()
    ):
        return False
    try:
        payload: Any = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    expected = {
        "schema_version": _COMPLETION_SCHEMA_VERSION,
        "database_version": version,
        "information_cutoff_date": cutoff,
        "observation_path": _relative_path(project_root, observation_path),
        "lineage_path": _relative_path(project_root, lineage_path),
    }
    if any(payload.get(key) != value for key, value in expected.items()):
        return False
    try:
        return (
            payload.get("observation_sha256")
            == sha256_file(observation_path)
            and payload.get("lineage_sha256") == sha256_file(lineage_path)
        )
    except OSError:
        return False


def _cutoff_from_partition_name(name: str) -> str | None:
    if not name.startswith(_CUTOFF_PARTITION_PREFIX):
        return None
    cutoff = name.removeprefix(_CUTOFF_PARTITION_PREFIX)
    try:
        parsed = date.fromisoformat(cutoff)
    except ValueError:
        return None
    return cutoff if parsed.isoformat() == cutoff else None


def _version_c_partition_pairs(
    project_root: Path,
) -> list[tuple[Path, Path]]:
    """Find checksum-valid append-only cutoff partitions as exact pairs."""

    final_root = project_root / "data" / "final"
    observation_root = final_root / "housing_finance_monthly_rt"
    lineage_root = final_root / "housing_finance_monthly_rt_lineage"
    pairs: list[tuple[Path, Path]] = []
    if not observation_root.is_dir():
        return pairs
    for observation_path in sorted(
        observation_root.glob(
            f"{_CUTOFF_PARTITION_PREFIX}*/{_C_PART_FILENAME}"
        )
    ):
        cutoff = _cutoff_from_partition_name(observation_path.parent.name)
        if cutoff is None:
            continue
        lineage_path = (
            lineage_root / observation_path.parent.name / _C_PART_FILENAME
        )
        marker_path = observation_path.parent / "_COMPLETE.json"
        if _valid_completion_marker(
            project_root,
            marker_path=marker_path,
            observation_path=observation_path,
            lineage_path=lineage_path,
            cutoff=cutoff,
        ):
            pairs.append((observation_path, lineage_path))
    return pairs


def _safe_legacy_version_c_pair(
    project_root: Path,
) -> tuple[Path, Path] | None:
    """Return a checksum-gated flat legacy pair, never an unmarked file."""

    final_root = project_root / "data" / "final"
    observation_path = final_root / "housing_finance_monthly_rt.parquet"
    lineage_path = final_root / "housing_finance_monthly_rt_lineage.parquet"
    marker_path = final_root / "_COMPLETE.json"
    if not _valid_completion_marker(
        project_root,
        marker_path=marker_path,
        observation_path=observation_path,
        lineage_path=lineage_path,
        cutoff=None,
    ):
        return None
    return observation_path, lineage_path


def _version_c_files(project_root: Path) -> tuple[list[Path], list[Path]]:
    """Prefer valid cutoff pairs, then a checksum-gated legacy flat pair."""

    pairs = _version_c_partition_pairs(project_root)
    if not pairs:
        legacy = _safe_legacy_version_c_pair(project_root)
        if legacy is not None:
            pairs = [legacy]
    return [pair[0] for pair in pairs], [pair[1] for pair in pairs]


def _sql_path(path: Path) -> str:
    value = path.resolve().as_posix().replace("'", "''")
    return f"'{value}'"


def _replace_from_parquet(
    connection: duckdb.DuckDBPyConnection,
    table_name: str,
    paths: list[Path],
) -> None:
    sources = ", ".join(_sql_path(path) for path in paths)
    connection.execute(
        f"CREATE OR REPLACE TABLE {table_name} AS "
        f"SELECT * FROM read_parquet(["
        f"{sources}], union_by_name = true, hive_partitioning = false)"
    )


def _table_columns(
    connection: duckdb.DuckDBPyConnection,
    table_name: str,
) -> set[str]:
    return {
        str(row[1])
        for row in connection.execute(
            f"PRAGMA table_info('{table_name}')"
        ).fetchall()
    }


def _register_version_b_views(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    connection.execute(
        f"CREATE OR REPLACE VIEW {VERSION_B_LA_VIEW} AS "
        f"SELECT * FROM {VERSION_B_OBSERVATIONS} "
        f"WHERE county_fips = '{_LA_COUNTY_FIPS}'"
    )


def _register_version_c_views(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    columns = _table_columns(connection, VERSION_C_OBSERVATIONS)
    if "information_cutoff_date" in columns:
        cutoff_column = "information_cutoff_date"
    elif "as_of_date" in columns:
        # Compatibility with the first real-time generator.  New normalized
        # outputs use the shared information_cutoff_date schema contract.
        cutoff_column = "as_of_date"
    else:
        raise ValueError(
            "Version C observations require information_cutoff_date "
            "(or legacy as_of_date) to identify the latest cutoff"
        )

    connection.execute(
        f"CREATE OR REPLACE VIEW {VERSION_C_LA_VIEW} AS "
        f"SELECT * FROM {VERSION_C_OBSERVATIONS} "
        f"WHERE county_fips = '{_LA_COUNTY_FIPS}'"
    )
    connection.execute(
        f"CREATE OR REPLACE VIEW {VERSION_C_LATEST_VIEW} AS "
        f"SELECT * FROM {VERSION_C_OBSERVATIONS} "
        f"WHERE {cutoff_column} = ("
        f"SELECT max({cutoff_column}) FROM {VERSION_C_OBSERVATIONS})"
    )
    connection.execute(
        f"CREATE OR REPLACE VIEW {VERSION_C_LATEST_LA_VIEW} AS "
        f"SELECT * FROM {VERSION_C_LATEST_VIEW} "
        f"WHERE county_fips = '{_LA_COUNTY_FIPS}'"
    )


def retain_accepted_finance(live: Path, candidate: Path) -> dict[str, int]:
    """Carry accepted B/C pairs across the first, general phase of a refresh.

    The candidate's rebuilt schemas can have no local finance files, or only
    some of the original cutoff partitions. Keep the complete accepted pairs
    together, including their original lineage. Never write to the live DB.
    """
    from src.database.variable_metadata import register_variable_metadata_views

    retained = {}
    with duckdb.connect(str(candidate)) as con:
        source = live.resolve().as_posix().replace("'", "''")
        con.execute(f"ATTACH '{source}' AS accepted_finance (READ_ONLY)")
        available = dict(con.execute(
            "SELECT table_schema || '.' || table_name, table_type "
            "FROM information_schema.tables WHERE table_catalog='accepted_finance'"
        ).fetchall())
        for observations, lineage in (
            (VERSION_B_OBSERVATIONS, VERSION_B_LINEAGE),
            (VERSION_C_OBSERVATIONS, VERSION_C_LINEAGE),
        ):
            pair = (observations, lineage)
            if not any(table in available for table in pair):
                continue
            if any(available.get(table) != "BASE TABLE" for table in pair):
                raise ValueError(f"Incomplete accepted finance tables for {observations}. Restore its observation/lineage pair.")
            for table in pair:
                con.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM accepted_finance.{table}")
                retained[table] = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        con.execute("DETACH accepted_finance")
        if VERSION_B_OBSERVATIONS in retained:
            _register_version_b_views(con)
        if VERSION_C_OBSERVATIONS in retained:
            _register_version_c_views(con)
        if retained:
            register_variable_metadata_views(con)
    return retained


def has_stored_cutoff(connection: duckdb.DuckDBPyConnection, cutoff: str) -> bool:
    """Check the accepted observation and lineage tables, even on a file-light checkout."""
    tables = (VERSION_C_OBSERVATIONS, VERSION_C_LINEAGE)
    available = dict(connection.execute(
        "SELECT table_schema || '.' || table_name, table_type FROM information_schema.tables "
        "WHERE table_catalog = current_database()"
    ).fetchall())
    if not any(table in available for table in tables):
        return False
    if any(available.get(table) != "BASE TABLE" for table in tables):
        raise ValueError("Incomplete stored Version C observation and lineage tables")
    present = [
        connection.execute(
            f"SELECT 1 FROM {table} WHERE information_cutoff_date = ?::DATE LIMIT 1", [cutoff]
        ).fetchone() is not None
        for table in tables
    ]
    if present[0] != present[1]:
        raise ValueError(f"Incomplete stored Version C cutoff {cutoff}")
    return present[0]


def _verify_monthly_pair(
    root: Path, version: str, cutoff: str | None = None,
) -> tuple[Path, Path]:
    final = root / "data/final"
    if version == "B":
        observation = final / "housing_finance_monthly_hist.parquet"
        lineage = final / "housing_finance_monthly_hist_lineage.parquet"
        marker = observation.with_suffix(".complete.json")
    else:
        partition = f"information_cutoff_date={cutoff}"
        observation = final / "housing_finance_monthly_rt" / partition / _C_PART_FILENAME
        lineage = final / "housing_finance_monthly_rt_lineage" / partition / _C_PART_FILENAME
        marker = observation.parent / "_COMPLETE.json"
    if not _valid_completion_marker(
        root, marker_path=marker, observation_path=observation, lineage_path=lineage,
        cutoff=cutoff, version=version,
    ):
        raise ValueError(f"Version {version} output pair is missing or failed checksum verification")
    return observation, lineage


def verify_stored_cutoff(connection: duckdb.DuckDBPyConnection, root: Path, cutoff: str) -> None:
    """Ensure a checked or just-inserted C pair agrees with its committed Parquets."""
    observations, lineage = _verify_monthly_pair(root, "C", cutoff)
    for table, path in ((VERSION_C_OBSERVATIONS, observations), (VERSION_C_LINEAGE, lineage)):
        stored = signature(connection, f"(SELECT * FROM {table} WHERE information_cutoff_date = ?::DATE)", [cutoff])
        incoming = signature(connection, "read_parquet(?, hive_partitioning=false)", [str(path)])
        if not incoming["rows"] or stored != incoming:
            raise ValueError(f"Stored Version C {table} differs from the verified pair at cutoff {cutoff}")


def stage_monthly_finance(
    database: Path, root: Path, *, rebuild_b: bool, append_cutoff: str | None,
) -> None:
    """Update only requested finance tables in a private copy of the accepted database.

    Registering all local files again can drop prior cutoffs that exist only
    in DuckDB. Keep their exact rows and lineage, and never replace a cutoff.
    """
    with duckdb.connect(str(database)) as connection:
        connection.execute("BEGIN TRANSACTION")
        connection.execute("CREATE SCHEMA IF NOT EXISTS analytics")
        connection.execute("CREATE SCHEMA IF NOT EXISTS metadata")
        if rebuild_b:
            observations, lineage = _verify_monthly_pair(root, "B")
            _replace_from_parquet(connection, VERSION_B_OBSERVATIONS, [observations])
            _replace_from_parquet(connection, VERSION_B_LINEAGE, [lineage])
            _register_version_b_views(connection)
        if append_cutoff:
            if has_stored_cutoff(connection, append_cutoff):
                raise ValueError(f"Cannot overwrite accepted Version C cutoff {append_cutoff}")
            observations, lineage = _verify_monthly_pair(root, "C", append_cutoff)
            for table, path in ((VERSION_C_OBSERVATIONS, observations), (VERSION_C_LINEAGE, lineage)):
                source = f"read_parquet({_sql_path(path)}, hive_partitioning=false)"
                connection.execute(f"CREATE TABLE IF NOT EXISTS {table} AS SELECT * FROM {source} LIMIT 0")
                connection.execute(f"INSERT INTO {table} BY NAME SELECT * FROM {source}")
            verify_stored_cutoff(connection, root, append_cutoff)
            _register_version_c_views(connection)
        connection.execute("COMMIT")


def register_housing_finance_versions(
    connection: duckdb.DuckDBPyConnection,
    root: str | Path,
) -> dict[str, int]:
    """Load present Version B/C outputs without mutating Version A objects.

    Version B is a single revised-history artifact.  Version C is loaded only
    from cutoff partitions whose sibling ``_COMPLETE.json`` commits the exact
    observation/lineage pair and validates both checksums.  Unmarked, invalid,
    or half-written partitions are ignored.  A legacy flat pair is accepted
    only with the same checksum-gated marker and only when no valid partitions
    exist.  Missing outputs are a supported no-op, which lets the general
    database build run before either optional monthly version is materialized.

    Returns file counts for the four independently optional registrations.
    """

    project_root = Path(root)
    final_root = project_root / "data" / "final"
    c_observations, c_lineage = _version_c_files(project_root)
    files = {
        "version_b_observation_files": _parquet_files(
            final_root / "housing_finance_monthly_hist.parquet"
        ),
        "version_b_lineage_files": _parquet_files(
            final_root / "housing_finance_monthly_hist_lineage.parquet"
        ),
        "version_c_observation_files": c_observations,
        "version_c_lineage_files": c_lineage,
    }
    result = {key: len(files[key]) for key in _REGISTRATION_KEYS}
    if not any(result.values()):
        return result

    if files["version_b_observation_files"] or files[
        "version_c_observation_files"
    ]:
        connection.execute("CREATE SCHEMA IF NOT EXISTS analytics")
    if files["version_b_lineage_files"] or files["version_c_lineage_files"]:
        connection.execute("CREATE SCHEMA IF NOT EXISTS metadata")

    if files["version_b_observation_files"]:
        _replace_from_parquet(
            connection,
            VERSION_B_OBSERVATIONS,
            files["version_b_observation_files"],
        )
        _register_version_b_views(connection)
    if files["version_b_lineage_files"]:
        _replace_from_parquet(
            connection,
            VERSION_B_LINEAGE,
            files["version_b_lineage_files"],
        )
    if files["version_c_observation_files"]:
        _replace_from_parquet(
            connection,
            VERSION_C_OBSERVATIONS,
            files["version_c_observation_files"],
        )
        _register_version_c_views(connection)
    if files["version_c_lineage_files"]:
        _replace_from_parquet(
            connection,
            VERSION_C_LINEAGE,
            files["version_c_lineage_files"],
        )
    return result


__all__ = [
    "VERSION_B_LA_VIEW",
    "VERSION_B_LINEAGE",
    "VERSION_B_OBSERVATIONS",
    "VERSION_C_LATEST_LA_VIEW",
    "VERSION_C_LATEST_VIEW",
    "VERSION_C_LA_VIEW",
    "VERSION_C_LINEAGE",
    "VERSION_C_OBSERVATIONS",
    "has_stored_cutoff",
    "stage_monthly_finance",
    "verify_stored_cutoff",
    "register_housing_finance_versions",
]
