"""Per-period evidence for quarterly Census BPS revision checks."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd


def checked_this_quarter(record: dict | pd.Series, url: str, started: datetime) -> bool:
    """Count only a verified archive of this exact official URL in this UTC quarter.

    The caller verifies the file and checksum first. Using individual receipts
    lets an interrupted check resume, without crediting any failed or omitted
    periods on the strength of a later period's successful download.
    """
    retrieved = pd.to_datetime(record.get("retrieved_at"), utc=True, errors="coerce")
    quarter_start = started.replace(
        month=1 + 3 * ((started.month - 1) // 3), day=1,
        hour=0, minute=0, second=0, microsecond=0,
    )
    return (
        str(record.get("ingestion_status")) == "downloaded"
        and str(record.get("download_url")) == url
        and pd.notna(retrieved)
        and quarter_start <= retrieved <= started
    )


def write_revision_checks(root: Path, source_id: str, started: datetime, rows: list[dict]) -> None:
    """Replace one source's last attempted range, retaining other BPS sources."""
    path = root / "output" / "coverage" / "bps_revision_checks.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    report = pd.DataFrame(rows).assign(source_id=source_id, check_started_at=started.isoformat())
    report = report.reindex(columns=[
        "source_id", "archive_period", "check_started_at", "revision_check",
        "download_status", "retrieved_at", "download_url", "relative_path",
        "checksum_sha256", "detail",
    ])
    if path.exists():
        previous = pd.read_csv(path, dtype=str)
        report = pd.concat([previous.loc[previous.source_id.ne(source_id)], report], ignore_index=True)
    temp = path.with_suffix(".csv.tmp")
    report.sort_values(["source_id", "archive_period"]).to_csv(temp, index=False)
    temp.replace(path)
