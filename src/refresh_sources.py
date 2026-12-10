"""Refresh independent sources while retaining accepted products on source failure.

This controller accepts source-clean outputs, not a published database. Its caller
must rebuild and validate the combined products before publishing them. Raw files,
download manifests and acquisition evidence are never rolled back.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import shutil
import tempfile

import pandas as pd
import pyarrow.parquet as pq

from src.cleaning import clean_sources
from src.cleaning.zillow_history import zillow_history_policy
from src.common.config import ProjectConfig
from src.ingestion.download import LOCAL_FILE_SOURCE_IDS
from src.ingestion.refresh import (
    REFRESH_STATUS_COLUMNS, _archive_status, _clean_path, _clean_signature,
    _latest_records, _provider_review_holds, _signature_fields,
    refresh_latest_sources, verify_refreshed_clean_outputs,
)


@dataclass(frozen=True)
class SourceRefreshSummary:
    accepted_ids: tuple[str, ...]
    action_ids: tuple[str, ...]
    failed_ids: tuple[str, ...]
    report: pd.DataFrame
    run_id: str


class AcceptedSourceUnavailable(RuntimeError):
    """A failed or skipped source has no readable accepted product to retain."""


class SourceCheckpointError(RuntimeError):
    """Generated products could not be safely checkpointed or restored."""


def _generated_paths(root: Path, source_id: str) -> list[Path]:
    paths = [_clean_path(root, source_id)]
    if source_id == "redfin_zip_monthly":
        paths.extend([
            root / "data/clean/redfin_zip_monthly_la_county.metadata.json",
            root / "data/interim/redfin_zip_monthly_observations.parquet",
            *(root / "output/coverage" / name for name in (
                "redfin_zip_source_audit.csv", "redfin_zip_source_null_counts.csv",
                "redfin_zip_coverage.csv", "redfin_zip_unmatched.csv",
            )),
        ])
    elif source_id == "ca_hdis_system_performance":
        paths.extend(root / "data/interim" / f"{source_id}_{part}.parquet" for part in ("native", "dictionary"))
    elif source_id == "hsh_county_quarterly_reports":
        paths = [root / "data/interim/hsh_quarterly_reports"]
    elif source_id == "hud_usps_ncwm_quarterly":
        paths.extend([
            root / "data/restricted/hud_usps/active",
            root / "output/qa/hud_usps_warnings.csv",
            root / "output/qa/hud_usps_zip_allocation_coverage.csv",
        ])
    elif source_id.startswith("census_bps_") and source_id != "census_bps_county_annual_final":
        paths.extend(root / "output/coverage" / name for name in (
            "bps_archive_coverage.csv", "bps_archive_period_report.csv",
        ))
    elif source_id == "irs_soi_county_migration":
        paths.append(root / "output/coverage/irs_soi_migration_clean_coverage.csv")
    elif source_id.startswith("zillow_"):
        paths.append(root / "output/coverage" / f"{source_id}_append_only.json")
    paths.extend([
        root / "metadata/transformation_log.csv",
        root / "metadata/source_clean_coverage_baseline.csv",
    ])
    return paths


def _safe_generated_path(root: Path, path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise SourceCheckpointError(f"Refusing to restore a non-generated path outside the project: {path}")
    directories = [root / part for part in (
        "data/clean", "data/interim", "data/restricted/hud_usps/active",
        "output/coverage", "output/qa",
    )]
    files = [root / "metadata" / name for name in (
        "transformation_log.csv", "source_clean_coverage_baseline.csv",
    )]
    if resolved not in {p.resolve() for p in files} and not any(
        resolved.is_relative_to(p.resolve()) for p in directories
    ):
        raise SourceCheckpointError(f"Refusing to restore a non-generated path: {path}")
    return resolved


class _Checkpoint:
    def __init__(self, root: Path, source_id: str):
        self.root = root
        self.paths = [_safe_generated_path(root, path) for path in _generated_paths(root, source_id)]
        parent = root / "output/refresh/checkpoints"
        parent.mkdir(parents=True, exist_ok=True)
        self.directory = Path(tempfile.mkdtemp(prefix="source_", dir=parent))
        self.entries: list[tuple[Path, Path, bool]] = []
        try:
            for index, path in enumerate(self.paths):
                backup = self.directory / str(index)
                existed = path.exists()
                self.entries.append((path, backup, existed))
                if path.is_dir():
                    shutil.copytree(path, backup)
                elif existed:
                    shutil.copy2(path, backup)
        except Exception as exc:
            self._cleanup()
            raise SourceCheckpointError(f"Could not checkpoint {source_id}: {exc}") from exc

    def _cleanup(self) -> None:
        parent = (self.root / "output/refresh/checkpoints").resolve()
        if not parent.is_relative_to(self.root.resolve()) or not self.directory.resolve().is_relative_to(parent):
            raise SourceCheckpointError("Checkpoint cleanup escaped its dedicated directory")
        try:
            shutil.rmtree(self.directory)
        except OSError as exc:
            raise SourceCheckpointError(f"Could not remove checkpoint {self.directory}: {exc}") from exc

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is not None:
            try:
                for path, backup, existed in self.entries:
                    _safe_generated_path(self.root, path)
                    if path.is_dir():
                        shutil.rmtree(path)
                    elif path.exists():
                        path.unlink()
                    if existed:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        if backup.is_dir():
                            shutil.copytree(backup, path)
                        else:
                            shutil.copy2(backup, path)
            except Exception as restore_error:
                # Preserve the checkpoint for recovery if restoration was incomplete.
                raise SourceCheckpointError(
                    f"Generated-product restoration failed; checkpoint retained at {self.directory}: {restore_error}"
                ) from restore_error
        self._cleanup()
        return False


def _require_retained_source(config: ProjectConfig, source_id: str) -> None:
    required: list[tuple[Path, bool]] = [(_clean_path(config.root, source_id), True)]
    if source_id == "ca_hdis_system_performance":
        required = [(_clean_path(config.root, source_id), False)] + [
            (config.root / "data/interim" / f"{source_id}_{part}.parquet", True)
            for part in ("native", "dictionary")
        ]
    elif source_id == "hsh_county_quarterly_reports":
        required.append((config.root / "data/interim/hsh_quarterly_reports/reports.parquet", True))
    elif source_id == "redfin_zip_monthly":
        required.append((config.root / "data/interim/redfin_zip_monthly_observations.parquet", True))
    try:
        for path, nonempty in required:
            if not path.is_file():
                raise FileNotFoundError(path)
            parquet = pq.ParquetFile(path)
            if nonempty and parquet.metadata.num_rows == 0:
                raise ValueError(f"Accepted product is empty: {path}")
            # Read all row groups so a readable footer cannot hide corrupt data.
            for _ in parquet.iter_batches(batch_size=65536):
                pass
    except Exception as exc:
        raise AcceptedSourceUnavailable(
            f"Cannot retain accepted data for {source_id}: {exc}. "
            "Restore/provision the accepted project state before a partial refresh."
        ) from exc


def _initial_row(config, source, run_id, attempted_at, record):
    path, verified = _archive_status(config.root, record)
    signature = _clean_signature(config.root, source.source_id)
    return {
        "refresh_run_id": run_id, "attempted_at": attempted_at,
        "source_id": source.source_id, "provider": source.provider,
        "dataset_name": source.dataset_name, "native_frequency": source.native_frequency,
        "geography_levels": "|".join(source.geography_levels),
        "auto_download": source.auto_download, "access_method": source.access_method,
        "source_page_url": source.source_page_url, "download_url": source.download_url,
        "refresh_status": "not_started", "is_blocking": True,
        "action_required": "Refresh did not reach this source yet.",
        "prior_retrieved_at": str((record or {}).get("retrieved_at", "")),
        "latest_retrieved_at": str((record or {}).get("retrieved_at", "")),
        "latest_source_vintage": str((record or {}).get("data_vintage", "")),
        "latest_raw_path": path, "latest_checksum_sha256": str((record or {}).get("checksum_sha256", "")),
        "archive_verified": verified, **_signature_fields("prior", signature),
        "clean_refresh_status": "not_started", "clean_refresh_detail": "",
        "detail": "",
    }


def _source_report(config: ProjectConfig, source_id: str, fallback: dict) -> dict:
    path = config.root / "metadata/source_refresh_status.csv"
    if path.is_file():
        frame = pd.read_csv(path, dtype=str).fillna("")
        rows = frame.loc[frame.source_id.eq(source_id)]
        if len(rows) == 1:
            return rows.iloc[0].to_dict()
    return dict(fallback)


def refresh_sources_independently(
    config: ProjectConfig, source_filter: str | None = None,
    start_date: str | None = None, end_date: str | None = None,
    local_file: str | None = None,
) -> SourceRefreshSummary:
    """Strictly clean eligible sources and retain accepted data for other sources.

    A retained-source failure is recorded, not hidden. A missing retained product,
    invalid configuration, checkpoint failure or interruption is fatal. The caller
    chooses exit code 2 for completed publication with ``action_ids`` and must keep
    explicitly selected source/group refresh semantics strict if desired.
    """
    selected = config.selected_sources(source_filter)
    holds = _provider_review_holds(config)
    if "source_history_update_policies" in config.pipeline:
        # Validate the whole method mapping before classifying provider errors.
        zillow_history_policy(config, "zillow_county_zhvi")
    if local_file and (source_filter not in LOCAL_FILE_SOURCE_IDS or len(selected) != 1):
        raise ValueError("--local-file requires one explicitly selected supported manual-import source")
    attempted_at = datetime.now(timezone.utc).isoformat()
    run_id = "refresh_independent_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    latest = _latest_records(config.root)
    rows = {
        source.source_id: _initial_row(config, source, run_id, attempted_at, latest.get(source.source_id))
        for source in selected
    }
    accepted: list[str] = []
    actions: list[str] = []
    failed: list[str] = []
    report_path = config.root / "metadata/source_refresh_status.csv"

    def publish_report():
        report = pd.DataFrame(rows.values()).reindex(columns=REFRESH_STATUS_COLUMNS).fillna("")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = report_path.with_suffix(".csv.tmp")
        report.to_csv(temporary, index=False)
        temporary.replace(report_path)
        return report

    def require_retained(source_id, row):
        try:
            _require_retained_source(config, source_id)
        except AcceptedSourceUnavailable as exc:
            row.update(
                is_blocking=True, clean_refresh_status="accepted_data_unavailable",
                clean_refresh_detail=str(exc),
                action_required=str(exc),
                detail="No readable accepted source product is available; publication must stop.",
            )
            raise

    publish_report()
    for source in selected:
        sid = source.source_id
        row = rows[sid]
        try:
            if sid in holds or (not source.auto_download and not local_file):
                row.update(
                    refresh_status="provider_release_review_required" if sid in holds else "manual_release_check_required",
                    is_blocking=True,
                    action_required=holds.get(sid) or source.manual_reason or "Check/import the latest official provider release.",
                    clean_refresh_status="retained_previous_not_refreshed",
                    detail="No acquisition or cleaning attempted; existing accepted products retained.",
                )
                actions.append(sid)
                require_retained(sid, row)
                row.update(_signature_fields("refreshed", _clean_signature(config.root, sid)))
                continue
            phase = "acquisition"
            try:
                refresh_latest_sources(
                    config, source_filter=sid, start_date=start_date,
                    end_date=end_date, local_file=local_file,
                )
                row.update(_source_report(config, sid, row))
                phase = "cleaning"
                with _Checkpoint(config.root, sid):
                    clean_sources(config, source_filter=sid, strict=True)
                    phase = "clean verification"
                    verify_refreshed_clean_outputs(config, source_filter=sid)
                    row.update(_source_report(config, sid, row))
                accepted.append(sid)
                if str(row.get("action_required", "")).strip():
                    actions.append(sid)
            except SourceCheckpointError as exc:
                row.update(
                    is_blocking=True, clean_refresh_status="checkpoint_or_restore_failed",
                    clean_refresh_detail=str(exc), action_required=str(exc),
                )
                raise
            except Exception as exc:
                row.update(_source_report(config, sid, row))
                detail = f"{phase} failed; previous accepted products retained: {type(exc).__name__}: {exc}"
                row.update(
                    is_blocking=True, clean_refresh_status="failed_retained_previous",
                    clean_refresh_detail=detail,
                    action_required=str(row.get("action_required", "")).strip() or detail,
                )
                if row.get("refresh_status") == "not_started":
                    row["refresh_status"] = "automatic_refresh_failed"
                    row["action_required"] = detail
                failed.append(sid)
                actions.append(sid)
                require_retained(sid, row)
                row.update(_signature_fields("refreshed", _clean_signature(config.root, sid)))
        finally:
            row["refresh_run_id"] = run_id
            row["attempted_at"] = attempted_at
            publish_report()
    return SourceRefreshSummary(
        accepted_ids=tuple(accepted), action_ids=tuple(dict.fromkeys(actions)),
        failed_ids=tuple(failed), report=publish_report(), run_id=run_id,
    )
