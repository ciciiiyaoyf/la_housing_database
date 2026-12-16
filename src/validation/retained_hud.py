"""Verify retained HUD-USPS evidence without exporting licensed data."""
from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from src.cleaning.hud_usps import HUD_USPS_VARIABLE_IDS
from src.common.config import ProjectConfig
from src.common.io import sha256_file
from src.database.build import (
    HUD_USPS_SOURCE_ID,
    _hud_usps_restricted_clean_tables,
    retained_hud_usps_tables,
)


def _quarter_inventory(config: ProjectConfig) -> pd.DataFrame:
    # Import locally because the catalog also invokes retention validation.
    from src.reporting.catalog import (
        HUD_USPS_ARTIFACT_ROLE_COUNTS,
        HUD_USPS_SOURCE_MANIFEST_PATH,
        _hud_usps_expected_quarters,
    )

    inventory = pd.read_csv(config.root / HUD_USPS_SOURCE_MANIFEST_PATH, dtype=str, keep_default_na=False)
    required = {"source_id", "artifact_role", "archive_period", "provider_vintage",
                "source_filename", "relative_path", "retrieved_at", "checksum_sha256"}
    if (not required.issubset(inventory)
            or not inventory.source_id.eq(HUD_USPS_SOURCE_ID).all()
            or inventory.artifact_role.value_counts().to_dict() != HUD_USPS_ARTIFACT_ROLE_COUNTS
            or inventory.source_filename.duplicated().any()
            or not inventory.checksum_sha256.str.fullmatch(r"[0-9a-fA-F]{64}").all()
            or pd.to_datetime(inventory.retrieved_at, format="mixed", utc=True, errors="coerce").isna().any()):
        raise ValueError("Incomplete or invalid HUD-USPS source inventory.")
    quarters = inventory.loc[inventory.artifact_role.eq("ncwm_standardized_2020")]
    if (set(quarters.archive_period) != _hud_usps_expected_quarters()
            or not quarters.provider_vintage.eq(quarters.archive_period.str.replace("-", "", regex=False)).all()):
        raise ValueError("HUD-USPS quarter inventory or provider vintage is invalid.")

    # An archive-free collaborator is different from a broken local archive.
    directory = config.root.resolve() / "data/restricted/hud_usps/raw"
    paths = []
    for row in inventory.itertuples():
        path = directory / row.source_filename
        if (Path(row.source_filename).name != row.source_filename or not row.source_filename
                or row.relative_path != "data/restricted/hud_usps/raw/" + row.source_filename
                or path.resolve() != path):
            raise ValueError("Invalid HUD-USPS archive path.")
        paths.append(path)
    if any(path.exists() for path in paths) or any(directory.glob(HUD_USPS_SOURCE_ID + "_*")):
        if not all(path.is_file() for path in paths):
            raise ValueError("Incomplete local HUD-USPS raw archive.")
        if any(sha256_file(path) != digest for path, digest in zip(paths, inventory.checksum_sha256)):
            raise ValueError("HUD-USPS raw archive checksum mismatch.")
    return quarters


def verify_retained_hud(
    connection: duckdb.DuckDBPyConnection, config: ProjectConfig, *, staged_clean: Path | None = None,
) -> None:
    """Require all eight measures and exact source identities for every native quarter."""
    try:
        quarters = _quarter_inventory(config)
        expected = {
            (pd.Period(row.provider_vintage, freq="Q").end_time.normalize().to_pydatetime(),
             row.source_id, row.provider_vintage, row.retrieved_at, row.source_filename,
             row.checksum_sha256, variable)
            for row in quarters.itertuples() for variable in HUD_USPS_VARIABLE_IDS
        }
        actual = connection.execute(f"""
            SELECT DISTINCT observation_date::TIMESTAMP, source_id, source_vintage, retrieved_at,
                            source_filename, checksum_sha256, variable_id
            FROM clean.{HUD_USPS_SOURCE_ID}
        """).fetchall()
        if set(actual) != expected:
            raise ValueError("Retained HUD-USPS quarterly observations do not match the official inventory.")

        # Check the stored detail even when all three generated files exist.
        # Long-only projects may have neither files nor detail tables.
        files = _hud_usps_restricted_clean_tables(config)
        retained = retained_hud_usps_tables(connection, config, restricted_files=[], staged_clean=staged_clean)
        if files and not retained:
            raise ValueError("HUD-USPS detail files have no matching stored detail tables.")
    except (OSError, duckdb.Error) as exc:
        raise ValueError("HUD-USPS retained evidence is missing or unreadable.") from exc
