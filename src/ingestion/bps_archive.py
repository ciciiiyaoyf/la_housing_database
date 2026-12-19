"""Immutable acquisition of official monthly Census BPS ASCII archives."""

from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin

import pandas as pd
import requests

from src.common.config import ProjectConfig, SourceConfig
from src.common.io import append_csv, exclude_rejected_bps_responses, is_bps_ascii_payload, sha256_file
from src.ingestion.bps_revisions import checked_this_quarter, write_revision_checks

USER_AGENT = "UCLA housing research data pipeline/0.2"
_THREAD_LOCAL = threading.local()


def _session() -> requests.Session:
    session = getattr(_THREAD_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        session.headers.update({"User-Agent": USER_AGENT})
        _THREAD_LOCAL.session = session
    return session


def _archive_coordinates(source: SourceConfig) -> tuple[str, str, str]:
    match = re.match(
        r"^(https://www2\.census\.gov/econ/bps/(County|State)/)(?:co|st)\d{4}c\.txt$",
        source.download_url,
        flags=re.IGNORECASE,
    )
    if not match:
        raise ValueError(
            f"BPS archive URL does not match the documented Census pattern: "
            f"{source.download_url}"
        )
    geography = match.group(2).lower()
    prefix = "co" if geography == "county" else "st"
    return match.group(1), prefix, geography


def _targets(
    source: SourceConfig, start_date: str, end_date: str
) -> list[dict[str, str]]:
    base_url, prefix, geography = _archive_coordinates(source)
    periods = pd.period_range(
        pd.Timestamp(start_date).to_period("M"),
        pd.Timestamp(end_date).to_period("M"),
        freq="M",
    )
    return [
        {
            "source_id": source.source_id,
            "geography": geography,
            "archive_period": str(period),
            "download_url": (
                f"{base_url}{prefix}{period.strftime('%y%m')}c.txt"
            ),
        }
        for period in periods
    ]


def _latest_published_period(source: SourceConfig) -> pd.Period:
    """Discover the newest current-month file from the official Census directory."""
    base_url, prefix, _ = _archive_coordinates(source)
    response = _session().get(base_url, timeout=120)
    response.raise_for_status()
    periods: list[pd.Period] = []
    for href in re.findall(r'''href\s*=\s*["']([^"']+)["']''', response.text, re.I):
        match = re.fullmatch(
            re.escape(base_url + prefix) + r"(\d{2})(\d{2})c\.txt",
            urljoin(base_url, href),
        )
        if match and 1 <= int(match[2]) <= 12:
            period = pd.Period(year=2000 + int(match[1]), month=int(match[2]), freq="M")
            if period <= pd.Timestamp.now().to_period("M"):
                periods.append(period)
    if not periods:
        raise RuntimeError(f"Official BPS directory has no recognized monthly links: {base_url}")
    return max(periods)


def _existing_archive_files(config: ProjectConfig, source_id: str) -> pd.DataFrame:
    manifest_path = config.root / "metadata" / "raw_file_manifest.csv"
    if not manifest_path.exists():
        return pd.DataFrame()
    frame = exclude_rejected_bps_responses(pd.read_csv(manifest_path, dtype=str))
    frame = frame.loc[frame["source_id"].eq(source_id)].copy()
    if frame.empty:
        return frame
    if "archive_period" not in frame:
        frame["archive_period"] = None
    inferred = frame["download_url"].str.extract(
        r"/(?:co|st)(\d{2})(\d{2})c\.txt$", expand=True
    )
    inferred_period = inferred[0].map(
        lambda year: f"{2000 + int(year):04d}" if pd.notna(year) else None
    ) + "-" + inferred[1]
    frame["archive_period"] = frame["archive_period"].fillna(inferred_period)
    frame["_retrieved"] = pd.to_datetime(
        frame["retrieved_at"], utc=True, errors="coerce", format="mixed"
    )
    latest = (
        frame.loc[frame["archive_period"].notna()]
        .sort_values("_retrieved")
        .groupby("archive_period", as_index=False)
        .tail(1)
    )
    valid = [
        is_bps_ascii_payload(config.root / str(row.relative_path))
        and sha256_file(config.root / str(row.relative_path)) == str(row.checksum_sha256)
        for row in latest.itertuples()
    ]
    return latest.loc[valid]


def _protected_checksum(config: ProjectConfig, source_id: str, period: str) -> str | None:
    if source_id != "census_bps_county":
        return None
    pins = config.pipeline["census_bps"].get("retained_county_months", {})
    if period not in pins:
        return None
    checksum = pins[period]["checksum_sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", checksum):
        raise ValueError(f"Invalid protected county BPS checksum for {period}")
    return checksum


def _retry_delay(response: requests.Response | None, attempt: int) -> float | None:
    """Honor short provider waits. Defer long or invalid waits to a later refresh."""
    delay = 1 + 2 * attempt
    if response is None:
        return delay
    if response.status_code not in {408, 429, 500, 502, 503, 504}:
        return None
    header = response.headers.get("Retry-After", "").strip()
    if header:
        try:
            seconds = (int(header) if header.isdecimal() else
                       (parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None
        return max(delay, seconds) if seconds <= 30 else None
    return delay


def _download_one(
    config: ProjectConfig,
    source: SourceConfig,
    target: dict[str, str],
    raw_dir: Path,
) -> tuple[dict | None, dict]:
    retrieved_at = datetime.now(timezone.utc)
    period_token = target["archive_period"].replace("-", "")
    temp = raw_dir / (
        f".{source.source_id}.{period_token}.{retrieved_at:%Y%m%dT%H%M%S%fZ}.part"
    )
    coverage = {
        **target,
        "retrieved_at": retrieved_at.isoformat(),
        "download_status": "failed",
        "http_status": None,
        "relative_path": None,
        "checksum_sha256": None,
        "detail": None,
    }
    try:
        max_attempts = int(config.pipeline["census_bps"].get("download_attempts", 3))
        if not 1 <= max_attempts <= 5:
            raise ValueError("BPS download_attempts must be between 1 and 5")
        stream = target["geography"] == "county"
        for attempt in range(max_attempts):
            coverage["http_status"] = None
            try:
                with _session().get(
                    target["download_url"],
                    stream=stream,
                    timeout=(10, 30 if stream else 5),
                ) as response:
                    coverage["http_status"] = response.status_code
                    if response.status_code == 404:
                        coverage["download_status"] = "not_published"
                        coverage["detail"] = "Official archive URL returned HTTP 404."
                        return None, coverage
                    response.raise_for_status()
                    # A connection can fail after the headers arrived. Start each
                    # attempt from byte zero and archive only a completed transfer.
                    with temp.open("wb") as handle:
                        if stream:
                            for chunk in response.iter_content(
                                chunk_size=int(config.pipeline["download_chunk_bytes"])
                            ):
                                if chunk:
                                    handle.write(chunk)
                        else:
                            handle.write(response.content)
                break
            except (requests.Timeout, requests.ConnectionError, requests.HTTPError,
                    requests.exceptions.ChunkedEncodingError) as exc:
                delay = _retry_delay(exc.response, attempt)
                if delay is None or attempt == max_attempts - 1:
                    raise
                time.sleep(delay)
        checksum = sha256_file(temp)
        filename = (
            f"{source.source_id}_{period_token}_{retrieved_at:%Y%m%dT%H%M%S%fZ}_"
            f"{checksum[:12]}.txt"
        )
        destination = raw_dir / filename
        if destination.exists():
            raise FileExistsError(f"Refusing to replace immutable BPS archive: {destination}")
        temp.replace(destination)
        valid_payload = is_bps_ascii_payload(destination)
        detail = None
        if not valid_payload:
            with destination.open("rb") as handle:
                rejected = b"<title>request rejected</title>" in handle.read(1024).lower()
            detail = ("Census returned a Request Rejected HTML page instead of the monthly file."
                      if rejected else "Response did not contain the documented two-row BPS ASCII header.")
        else:
            pin = _protected_checksum(config, source.source_id, target["archive_period"])
            if pin and checksum != pin:
                valid_payload = False
                detail = "Protected county BPS checksum changed. Manual review required."
                logging.getLogger("la_housing.download.bps").warning(
                    "%s %s %s", source.source_id, target["archive_period"], detail
                )
        format_version = (
            "county_ascii_2000_30col"
            if target["geography"] == "county"
            else "state_ascii_2000_29col"
        )
        record = {
            "source_id": source.source_id,
            "provider": source.provider,
            "dataset_name": source.dataset_name,
            "source_page_url": source.source_page_url,
            "download_url": target["download_url"],
            "native_frequency": source.native_frequency,
            "geography_levels": "|".join(source.geography_levels),
            "retrieved_at": retrieved_at.isoformat(),
            "data_vintage": retrieved_at.date().isoformat(),
            "source_filename": destination.name,
            "relative_path": destination.relative_to(config.root).as_posix(),
            "byte_size": destination.stat().st_size,
            "checksum_sha256": checksum,
            "archive_period": target["archive_period"],
            "archive_format_version": format_version,
            "license_or_use_notes": source.license_or_use_notes,
            "revision_notes": source.revision_notes,
            "ingestion_status": (
                "downloaded" if valid_payload else "rejected_response"
            ),
        }
        coverage.update(
            {
                "download_status": (
                    "downloaded" if valid_payload else "rejected_response"
                ),
                "relative_path": record["relative_path"],
                "checksum_sha256": checksum,
                "detail": detail,
            }
        )
        return record, coverage
    except Exception as exc:
        coverage["detail"] = f"{type(exc).__name__}: {exc}"
        return None, coverage
    finally:
        if temp.exists():
            temp.unlink()


def _recover_unmanifested_files(
    config: ProjectConfig,
    source: SourceConfig,
    raw_dir: Path,
) -> int:
    """Register complete immutable files left by an interrupted batch."""
    manifest_path = config.root / "metadata" / "raw_file_manifest.csv"
    known_paths: set[str] = set()
    if manifest_path.exists():
        manifest = pd.read_csv(manifest_path, dtype=str)
        known_paths = set(manifest.get("relative_path", pd.Series(dtype=str)).dropna())
    _, prefix, geography = _archive_coordinates(source)
    pattern = re.compile(
        rf"^{re.escape(source.source_id)}_(\d{{6}})_(\d{{8}}T\d{{6}}(?:\d{{6}})?Z)_"
        r"([0-9a-f]{12})\.txt$"
    )
    records: list[dict] = []
    for path in raw_dir.glob(f"{source.source_id}_*.txt"):
        relative = path.relative_to(config.root).as_posix()
        if relative in known_paths:
            continue
        match = pattern.match(path.name)
        if not match:
            continue
        period_token, retrieved_token, checksum_prefix = match.groups()
        checksum = sha256_file(path)
        if not checksum.startswith(checksum_prefix):
            continue
        archive_period = f"{period_token[:4]}-{period_token[4:]}"
        retrieved_at = datetime.strptime(
            retrieved_token, "%Y%m%dT%H%M%SZ" if len(retrieved_token) == 16 else "%Y%m%dT%H%M%S%fZ"
        ).replace(tzinfo=timezone.utc)
        status = "recovered_after_interrupted_batch" if is_bps_ascii_payload(path) else "rejected_response"
        pin = _protected_checksum(config, source.source_id, archive_period)
        if pin and checksum != pin:
            status = "rejected_response"
            logging.getLogger("la_housing.download.bps").warning(
                "Protected county BPS %s checksum differs in %s. Manual review required.", archive_period, path
            )
        base_url, _, _ = _archive_coordinates(source)
        records.append(
            {
                "source_id": source.source_id,
                "provider": source.provider,
                "dataset_name": source.dataset_name,
                "source_page_url": source.source_page_url,
                "download_url": (
                    f"{base_url}{prefix}"
                    f"{pd.Period(archive_period).strftime('%y%m')}c.txt"
                ),
                "native_frequency": source.native_frequency,
                "geography_levels": "|".join(source.geography_levels),
                "retrieved_at": retrieved_at.isoformat(),
                "data_vintage": retrieved_at.date().isoformat(),
                "source_filename": path.name,
                "relative_path": relative,
                "byte_size": path.stat().st_size,
                "checksum_sha256": checksum,
                "archive_period": archive_period,
                "archive_format_version": (
                    "county_ascii_2000_30col"
                    if geography == "county"
                    else "state_ascii_2000_29col"
                ),
                "license_or_use_notes": source.license_or_use_notes,
                "revision_notes": source.revision_notes,
                "ingestion_status": status,
            }
        )
    if records:
        append_csv(manifest_path, records)
    return len(records)


def _failed_months(rows: list[dict]) -> str:
    """Keep the first few causes visible even in a shortened terminal message."""
    errors = []
    for row in sorted(rows, key=lambda item: item["archive_period"])[:3]:
        status = row.get("http_status")
        if re.fullmatch(r"[45]\d{2}(?:\.0)?", str(status)):
            reason = f"HTTP {str(status)[:3]}"
        elif row["download_status"] == "rejected_response":
            detail = str(row.get("detail"))
            reason = ("Census rejected the request" if "Request Rejected" in detail
                      else "checksum changed, manual review required" if "Manual review" in detail
                      else "invalid BPS header")
        else:
            error = str(row.get("detail") or "").partition(":")[0]
            reason = error if re.fullmatch(r"[A-Za-z]+", error) else row["download_status"]
        errors.append(f"{row['archive_period']} ({reason})")
    if len(rows) > len(errors):
        errors.append(f"{len(rows) - len(errors)} more")
    return ", ".join(errors)


def previous_bps_failures(root: Path, row: dict) -> str:
    """Recover month details for old reports only within a matching download batch."""
    path = root / "output/coverage/bps_archive_download.csv"
    if (row.get("source_id") not in {"census_bps_county", "census_bps_state"}
            or "Required published BPS periods could not be acquired" not in str(row.get("detail"))
            or not row.get("latest_raw_path") or not row.get("latest_checksum_sha256")):
        return ""
    try:
        coverage = pd.read_csv(path, dtype=str, keep_default_na=False)
        batch = coverage.loc[coverage["source_id"].eq(row["source_id"])]
        times = pd.to_datetime(batch["retrieved_at"], utc=True, errors="coerce", format="mixed")
        start = pd.to_datetime(row["attempted_at"], utc=True)
        end = pd.to_datetime(row["latest_retrieved_at"], utc=True)
        # This file also contains other attempts. Require the same last file,
        # timestamp and checksum before associating any failures with this run.
        anchor = (batch["relative_path"].eq(row["latest_raw_path"])
                  & batch["checksum_sha256"].eq(row["latest_checksum_sha256"])
                  & times.eq(end))
        if anchor.sum() != 1:
            return ""
        missing = batch.loc[times.between(start, end)
                            & batch["archive_period"].str.fullmatch(r"\d{4}-\d{2}")
                            & batch["download_status"].isin({"failed", "rejected_response", "not_published"})]
        return _failed_months(missing.to_dict("records"))
    except (OSError, KeyError, TypeError, ValueError):
        # Optional diagnostic only. Keep the original error when not provable.
        return ""


def download_bps_archive(
    config: ProjectConfig,
    source: SourceConfig,
    *,
    force: bool,
    start_date: str | None,
    end_date: str | None,
    refresh_latest: bool = False,
) -> dict:
    """Download or reuse every documented monthly current-period archive file."""
    logger = logging.getLogger("la_housing.download.bps")
    started = datetime.now(timezone.utc)
    archive_config = config.pipeline["census_bps"]
    effective_start = start_date or str(archive_config["archive_start_date"])
    effective_end = (
        end_date
        or source.selected_end_date
        or pd.Timestamp.now().date().isoformat()
    )
    if refresh_latest:
        latest = _latest_published_period(source)
        requested = pd.Timestamp(end_date).to_period("M") if end_date else latest
        effective_end = min(requested, latest).end_time.date().isoformat()
        if pd.Timestamp(effective_start).to_period("M") > min(requested, latest):
            raise ValueError("No published BPS month is within the requested dates")
    targets = _targets(source, effective_start, effective_end)
    raw_dir = config.root / "data" / "raw" / "census_bps"
    raw_dir.mkdir(parents=True, exist_ok=True)
    recovered = _recover_unmanifested_files(config, source, raw_dir)
    if recovered:
        logger.info(
            "Registered %s previously unlisted archive files for %s",
            recovered,
            source.source_id,
        )
    existing = _existing_archive_files(config, source.source_id)
    existing_by_period = {
        str(row["archive_period"]): row for _, row in existing.iterrows()
    }
    records: list[dict] = []
    coverage: list[dict] = []
    pending: list[dict[str, str]] = []
    lookback = int(archive_config.get("revision_lookback_months", 24))
    if lookback < 1:
        raise ValueError("BPS revision_lookback_months must be positive")
    recent = {target["archive_period"] for target in targets[-lookback:]}
    for target in targets:
        period = target["archive_period"]
        prior = existing_by_period.get(period)
        pin = _protected_checksum(config, source.source_id, period)
        if pin and prior is not None and (
            prior["checksum_sha256"] != pin or prior["download_url"] != target["download_url"]
        ):
            raise ValueError(f"Protected county BPS {period} archive differs. Manual review required.")
        reuse = prior is not None and not force
        if refresh_latest:
            if force:
                target["revision_check"] = "forced"
            elif pin and prior is not None:
                target["revision_check"] = "protected"
            elif period in recent:
                target["revision_check"] = "recent"
                reuse = False
            elif prior is not None and checked_this_quarter(prior, target["download_url"], started):
                target["revision_check"] = "already_checked"
            else:
                target["revision_check"] = "quarterly"
                reuse = False
        if reuse:
            coverage.append(
                {
                    **target,
                    "retrieved_at": prior["retrieved_at"],
                    "download_status": "reused",
                    "http_status": None,
                    "relative_path": prior["relative_path"],
                    "checksum_sha256": prior["checksum_sha256"],
                    "detail": "Reused latest immutable local archive.",
                }
            )
        else:
            pending.append(target)
    workers = int(archive_config.get("download_workers", 4))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(_download_one, config, source, target, raw_dir): target
            for target in pending
        }
        for future in as_completed(futures):
            record, result = future.result()
            coverage.append(result)
            if record is not None:
                records.append(record)
    if records:
        append_csv(config.root / "metadata" / "raw_file_manifest.csv", records)
    if refresh_latest:
        write_revision_checks(config.root, source.source_id, started, coverage)
    coverage_frame = pd.DataFrame(coverage).sort_values(
        ["source_id", "archive_period"]
    )
    current = coverage_frame
    coverage_path = config.root / "output" / "coverage" / "bps_archive_download.csv"
    if coverage_path.exists():
        prior_coverage = pd.read_csv(coverage_path, dtype=str)
        current_keys = set(
            zip(
                coverage_frame["source_id"],
                coverage_frame["archive_period"],
                strict=True,
            )
        )
        prior_coverage = prior_coverage.loc[
            [
                (row.source_id, row.archive_period) not in current_keys
                for row in prior_coverage.itertuples()
            ]
        ]
        coverage_frame = pd.concat(
            [prior_coverage, coverage_frame], ignore_index=True, sort=False
        )
    coverage_frame.to_csv(coverage_path, index=False)
    retention = {}
    if refresh_latest:
        # Inspect this run only: the cumulative coverage file also retains older
        # requests that may have targeted an as-yet unpublished future month.
        incomplete = [
            row for row in coverage
            if row["download_status"] not in {"downloaded", "reused"}
        ]
        if (incomplete and config.pipeline.get("_allow_county_month_retention")
                and source.source_id == "census_bps_county" and not force
                and all(row["download_status"] == "rejected_response"
                        and row["archive_period"] in archive_config.get("retained_county_months", {})
                        and row["archive_period"] < targets[-1]["archive_period"]
                        for row in incomplete)):
            # The cleaner must independently verify the accepted observations.
            # Keep the actual failure in the raw coverage report and manifest.
            retention = {
                "retained_periods": sorted(row["archive_period"] for row in incomplete),
                "required_periods": [target["archive_period"] for target in targets],
                "archive_issue": _failed_months(incomplete),
            }
        elif incomplete:
            raise RuntimeError(
                f"Required published BPS periods missing for {source.source_id}: "
                f"{_failed_months(incomplete)}. See output/coverage/bps_archive_download.csv"
            )
    successful = current.loc[current["download_status"].isin({"downloaded", "reused"})]
    failed = current.loc[current["download_status"].eq("failed")]
    if successful.empty:
        raise RuntimeError(f"No BPS archive files available for {source.source_id}")
    if not failed.empty:
        logger.warning(
            "%s BPS archive downloads failed for %s",
            len(failed),
            source.source_id,
        )
    logger.info(
        "BPS archive %s: %s downloaded, %s reused, %s not published, %s failed",
        source.source_id,
        sum(item["download_status"] == "downloaded" for item in coverage),
        sum(item["download_status"] == "reused" for item in coverage),
        sum(item["download_status"] == "not_published" for item in coverage),
        sum(item["download_status"] == "failed" for item in coverage),
    )
    return {
        "source_id": source.source_id,
        "archive_start": successful["archive_period"].min(),
        "archive_end": successful["archive_period"].max(),
        "archive_files": len(successful),
        "new_files": sum(row["download_status"] == "downloaded" for row in coverage),
        "ingestion_status": "partial_archive_pending_verification" if retention else "downloaded",
        **retention,
    }
