"""Short terminal diagnostics for one source refresh report."""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from textwrap import shorten

import pandas as pd


def read_source_report(root: Path, since: datetime | None = None) -> pd.DataFrame | None:
    """Never attribute another attempt's failures to a preflight failure."""
    path = root / "metadata/source_refresh_status.csv"
    if not path.is_file():
        return None
    report = pd.read_csv(path, dtype=str, keep_default_na=False)
    if report.empty or "source_id" not in report:
        return None
    if since is not None:
        if "attempted_at" not in report:
            return None
        times = pd.to_datetime(report.attempted_at, utc=True, errors="coerce")
        if not times.ge(since).all():
            return None
    return report


def _safe_text(value: object) -> str:
    if pd.isna(value):
        return ""
    text = " ".join(str(value).split())
    for key in ("CENSUS_API_KEY", "HUDUSER_API_TOKEN"):
        secret = os.getenv(key, "").strip()
        if secret:
            text = text.replace(secret, "[redacted]")
    text = re.sub(r"(?i)(?:(?:request|for|with) url:?\s*)?(?:https?://\S+|/\S*\?\S+)", "", text)
    text = re.sub(r"(?i)\b(?:bearer|basic)\s+\S+", "[redacted]", text)
    text = re.sub(
        r"""(?ix)\b(?:[\w-]*token|[\w-]*key|password|secret|authorization)["']?\s*[:=]\s*["']?[^\s,'"]+""",
        "[redacted]", text,
    )
    return text.strip()


def _reason(row: dict, status: str, clean: str) -> str:
    action, detail, error = (
        _safe_text(row.get(field)) for field in ("action_required", "detail", "clean_refresh_detail")
    )
    if status == "local_verification_failed":
        return shorten(detail or error or action, width=250, placeholder="...")
    if clean == "accepted_data_unavailable":
        # Keep the provider failure and the separate missing/corrupt file visible.
        cause = detail.partition("No readable accepted source product")[0].strip()
        product = (error or action).partition("Restore/provision")[0].strip()
        product = re.sub(r"^Cannot retain accepted data for [^:]+: ", "", product)
        product = re.sub(r"^.*[/\\](data[/\\](?:clean|interim|restricted)[/\\])", r"\1", product)
        return " ".join(filter(None, [
            shorten(cause, width=150, placeholder="..."),
            "No readable accepted copy.", shorten(product, width=125, placeholder="..."),
        ]))
    # A controller exception often just refers back to this report.
    error = re.sub(r"^.+? failed; previous accepted products retained: ", "", error)
    if "SourceRefreshBlocked:" in error or error.startswith("Clean coverage cannot clear"):
        error = ""
    if status == "automatic_refresh_failed":
        reason = detail or error or action
    elif status == "clean_endpoint_regression_or_truncation" or "failed" in clean:
        reason = error or detail or action
    elif action.startswith(("Retry or inspect", "Inspect the new provider", "Check the source report")):
        reason = detail or error or action
    else:
        reason = action or detail or error
    fallback = (clean or status or "refresh blocked").replace("_", " ")
    return shorten(reason or fallback, width=215, placeholder="...")


def _retained_through(row: dict) -> str:
    if row.get("clean_refresh_status") not in {"failed_retained_previous", "retained_previous_not_refreshed"}:
        return ""
    value = _safe_text(row.get("refreshed_clean_latest_observation"))
    date = pd.to_datetime(value, errors="coerce")
    return "" if pd.isna(date) else f" | Retained through {date.date().isoformat()}"


def _group_acs_key_failures(rows: list[dict]) -> list[dict]:
    """Combine identical key errors only for display of a previous attempt."""
    groups = {}
    result = []
    for row in rows:
        status = row.get("refresh_status")
        clean = row.get("clean_refresh_status")
        if (status == "automatic_refresh_failed" and clean == "failed_retained_previous"
                and re.fullmatch(r"census_acs_5year_b[0-9]{5}", _safe_text(row.get("source_id")))):
            reason = _safe_text(row.get("detail")) or _safe_text(row.get("action_required"))
            if "CENSUS_API_KEY" in reason:
                group = groups.setdefault((reason, _retained_through(row)), [])
                group.append(row)
                if len(group) > 1:
                    continue
        result.append(row)
    for group in groups.values():
        if len(group) > 1:
            tables = ", ".join(row["source_id"].removeprefix("census_acs_5year_") for row in group)
            group[0].update(source_id=f"{len(group)} ACS tables - census_acs_5year_{{{tables}}}", dataset_name="")
    return result


def source_issue_lines(report: pd.DataFrame | None, *, report_only: bool = False) -> list[str]:
    """Keep one line per source in refresh logs, even when --report groups them."""
    if report is None or report.empty:
        return []
    lines = []
    unreached = 0
    rows = report.to_dict("records")
    if report_only:
        rows = _group_acs_key_failures(rows)
    for row in rows:
        status = _safe_text(row.get("refresh_status"))
        clean = _safe_text(row.get("clean_refresh_status"))
        if status == "not_started" and clean in {"", "not_started"}:
            unreached += 1
            continue
        if ("failed" in status or "failed" in clean or clean == "accepted_data_unavailable"
                or status == "clean_endpoint_regression_or_truncation"):
            outcome = "Failed"
        elif clean == "partial_update_retained_history":
            outcome = "Partial update"
        elif (status.startswith(("manual", "provider_release", "not_attempted", "skipped", "historical"))
              or clean == "retained_previous_not_refreshed"):
            outcome = "Skipped"
        elif "blocked" in clean or str(row.get("is_blocking")).strip().lower() in {"true", "1", "yes"}:
            outcome = "Failed"
        elif _safe_text(row.get("action_required")):
            outcome = "Review"
        else:
            continue
        source = _safe_text(row.get("source_id")) or "Unknown source"
        name = _safe_text(row.get("dataset_name"))
        label = f"{source} ({name})" if name and name != source else source
        retained = _retained_through(row) if report_only else ""
        lines.append(f"{outcome} - {label} - {_reason(row, status, clean)}{retained}")
    if unreached:
        lines.append(f"Refresh stopped before reaching {unreached} more source{'s' if unreached != 1 else ''}.")
    return lines
