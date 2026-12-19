"""Refresh independent sources while retaining accepted products on source failure.

This controller accepts source-clean outputs, not a published database. Its caller
must rebuild and validate the combined products before publishing them. Raw files,
download manifests and acquisition evidence are never rolled back.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import os
from pathlib import Path
from uuid import uuid4

import duckdb
import pandas as pd
import pyarrow.parquet as pq

from src.cleaning import clean_sources
from src.cleaning.zillow_history import zillow_history_policy
from src.common.config import ProjectConfig
from src.common.source_checkpoint import SourceCheckpoint, SourceCheckpointError, assert_no_pending_source_checkpoints
from src.common.transformation_log import current_run_id, transformation_paths
from src.ingestion.download import ACS_HISTORICAL_TABLES, LOCAL_FILE_SOURCE_IDS
from src.validation.local_editions import GROUP, REASONS, use_local, verify_local_edition
from src.validation.retained_sources import LOCAL_STATUS, UNSELECTED_STATUS, _signature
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
    retained_county_months: tuple[str, ...] = ()
    local_ids: tuple[str, ...] = ()


class AcceptedSourceUnavailable(RuntimeError):
    """A failed or skipped source has no readable accepted product to retain."""


def _generated_paths(root: Path, source_id: str) -> list[Path]:
    if source_id == "_analytical_parquets":
        # Keep the geography inputs, dictionaries and Zillow deliveries aligned
        # with the general Parquets. Finance partitions have their own checkpoint.
        from src.database.build import PARQUET_TABLES, OPTIONAL_PARQUET_TABLES
        from src.common.finance_checkpoint import SHARED_METADATA
        return [
            *(root / "data/final" / name for name in (PARQUET_TABLES | OPTIONAL_PARQUET_TABLES).values()),
            root / "data/clean/geography.parquet",
            root / "data/clean/geography_crosswalk.parquet",
            *(root / "metadata" / name for name in (*SHARED_METADATA, "nine_constructions_dictionary.csv")),
            *(root / "output/exports" / name for name in (
                "variable_dictionary.csv", "la_nine_constructions.csv", "la_nine_constructions.variables.csv",
                "la_county_monthly_panel.csv", "la_zip_monthly_panel.csv", "la_county_annual_controls.csv",
                "la_comparable_county_monthly_analytics.csv", "la_homebuying_cost_scenarios.csv",
                "la_zip_market_regime_quarterly.csv", "la_zip_market_regime_summary_quarterly.csv",
                "la_zip_market_regime_transitions_quarterly.csv",
            )),
        ]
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
        # Acquisition replaces the active inventory before the cleaner starts.
        # Dated evidence, original PDFs and raw manifests are never rolled back.
        paths = [
            root / "data/interim/hsh_quarterly_reports",
            root / "output/qa/hsh_quarterly_reports/inventory.json",
            root / "output/qa/hsh_quarterly_reports/inventory.csv",
        ]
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
        paths.append(root / "output/coverage" / f"{source_id}_latest_verified_history.json")
    paths.extend([
        transformation_paths(root)["current"],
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
    current_audit = transformation_paths(root)["current"].resolve()
    if current_audit.is_relative_to((root / "output/refresh").resolve()):
        files.append(current_audit)
    if resolved == path.absolute() and path in _generated_paths(root, "_analytical_parquets"):
        return resolved
    if resolved not in {p.resolve() for p in files} and not any(
        resolved.is_relative_to(p.resolve()) for p in directories
    ):
        raise SourceCheckpointError(f"Refusing to restore a non-generated path: {path}")
    return resolved


class _Checkpoint(SourceCheckpoint):
    def __init__(self, root: Path, source_id: str, run_id: str | None = None):
        paths = [_safe_generated_path(root, path) for path in _generated_paths(root, source_id)]
        super().__init__(root, source_id, paths,
                         run_id=run_id or current_run_id(root) or "source_prepare_" + uuid4().hex)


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
        if source_id.startswith("zillow_") and zillow_history_policy(config, source_id) == "latest_verified_history":
            # The candidate facts would be built from this same Parquet. Check
            # against the original database before carrying the file forward.
            database = config.root / config.pipeline["database_path"]
            with duckdb.connect(str(database), read_only=True) as con:
                accepted = _signature(con, "analytics.fact_housing_observation WHERE source_id=?", [source_id])
                retained = _signature(con, "read_parquet(?)", [str(_clean_path(config.root, source_id))])
            if retained != accepted:
                raise ValueError("Retained Zillow Parquet differs from accepted DuckDB observations")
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

    Finish independent attempts even if a required fallback is unavailable.
    In that case block publication after the loop. Checkpoint failures and
    interruptions stop immediately, since further writes would be unsafe.
    """
    database = config.root / config.pipeline.get("database_path", "database/housing.duckdb")
    assert_no_pending_source_checkpoints(config.root, database)
    selected = config.selected_sources(source_filter)
    review_holds = _provider_review_holds(config)
    holds = review_holds.copy()
    # A direct HUD request still requires the authenticated freshness check.
    if source_filter is None and not os.getenv("HUDUSER_API_TOKEN", "").strip():
        holds.setdefault("hud_usps_ncwm_quarterly",
                         "No token configured to check a newer HUD-USPS release.")
    if "source_history_update_policies" in config.pipeline:
        # Validate the whole method mapping before classifying provider errors.
        zillow_history_policy(config, "zillow_county_zhvi")
    if local_file and (source_filter not in LOCAL_FILE_SOURCE_IDS or len(selected) != 1):
        raise ValueError("--local-file requires one explicitly selected supported manual-import source")
    attempted_at = datetime.now(timezone.utc).isoformat()
    run_id = current_run_id(config.root) or (
        "refresh_independent_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    )
    latest = _latest_records(config.root)
    if source_filter == GROUP and (start_date or end_date):
        raise ValueError("Local editions have fixed date ranges.")
    local = {s.source_id for s in selected if use_local(config, s.source_id, source_filter)}
    unselected = set()
    if source_filter is not None:
        # A filtered rebuild needs its own evidence for unselected editions
        # whose provider files are absent. Never re-use another run's report.
        ids = {s.source_id for s in selected}
        eligible_acs = ACS_HISTORICAL_TABLES.intersection(config.pipeline.get("retained_observation_sources", ()))
        for other in config.selected_sources():
            sid = other.source_id
            if sid in ids or sid in latest:
                continue
            if use_local(config, sid, GROUP):
                local.add(sid)
            elif sid in eligible_acs:
                # A Mac without API archives may run --source local_editions
                # before its first ACS Summary File refresh. Keep the original
                # ACS observations subject to the same candidate QA as usual.
                unselected.add(sid)
            else:
                continue
            selected += (other,)
    verified_local = []
    rows = {
        source.source_id: _initial_row(config, source, run_id, attempted_at, latest.get(source.source_id))
        for source in selected
    }
    accepted: list[str] = []
    actions: list[str] = []
    failed: list[str] = []
    unavailable: list[str] = []
    retained_county_months = ()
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
            reason = row["action_required"]
            row.update(
                is_blocking=True, clean_refresh_status="accepted_data_unavailable",
                clean_refresh_detail=str(exc),
                action_required=f"{reason} {exc}",
                detail=f"{reason} No readable accepted source product is available; publication must stop.",
            )
            unavailable.append(source_id)
            return
        row.update(_signature_fields("refreshed", _clean_signature(config.root, source_id)))

    publish_report()
    for source in selected:
        sid = source.source_id
        row = rows[sid]
        try:
            if sid in unselected:
                row.update(refresh_status=UNSELECTED_STATUS, clean_refresh_status=UNSELECTED_STATUS,
                           is_blocking=False, action_required="", detail="Outside this refresh selection.")
                require_retained(sid, row)
                continue
            if sid in local and sid not in review_holds:
                try:
                    if row["latest_raw_path"] and not row["archive_verified"]:
                        raise ValueError("Recorded local archive is missing or its checksum changed.")
                    missing = not _clean_path(config.root, sid).exists()
                    verify_local_edition(config, source, restore_missing=True)
                    signature = _clean_signature(config.root, sid)
                    if missing:
                        # The verified table in the accepted database supplies
                        # the prior coverage when the generated copy was absent.
                        row.update(_signature_fields("prior", signature))
                        row["clean_refresh_detail"] = "Restored missing clean Parquet from accepted DuckDB."
                    row.update(
                        refresh_status=LOCAL_STATUS, clean_refresh_status=LOCAL_STATUS,
                        is_blocking=False, action_required="",
                        detail=REASONS[sid] + " Local edition verified. No provider update checked.",
                        **_signature_fields("refreshed", signature),
                    )
                    verified_local.append(sid)
                except Exception as exc:
                    reason = f"Local verification failed for {sid}: {exc}"
                    row.update(refresh_status="local_verification_failed", is_blocking=True,
                               clean_refresh_status="accepted_data_unavailable",
                               detail=reason, action_required=reason, clean_refresh_detail=reason)
                    unavailable.append(sid)
                continue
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
                continue
            phase = "acquisition"
            try:
                with ExitStack() as checkpoints:
                    if sid == "hsh_county_quarterly_reports":
                        checkpoints.enter_context(_Checkpoint(config.root, sid, run_id=run_id))
                    request = config
                    if sid == "census_bps_county" and source_filter is None and not start_date and not end_date:
                        request = replace(config, pipeline={**config.pipeline, "_allow_county_month_retention": True})
                    acquisition = refresh_latest_sources(
                        request, source_filter=sid, start_date=start_date,
                        end_date=end_date, local_file=local_file,
                    )
                    row.update(_source_report(config, sid, row))
                    phase = "cleaning"
                    if sid != "hsh_county_quarterly_reports":
                        checkpoints.enter_context(_Checkpoint(config.root, sid, run_id=run_id))
                    options = {}
                    if row.get("refresh_status") == "partial_archive_pending_verification":
                        completed, = acquisition[0]
                        options["bps_history"] = completed
                    clean_sources(config, source_filter=sid, strict=True, **options)
                    phase = "clean verification"
                    verify_refreshed_clean_outputs(config, source_filter=sid, **options)
                    row.update(_source_report(config, sid, row))
                accepted.append(sid)
                if row.get("clean_refresh_status") == "partial_update_retained_history":
                    retained_county_months = tuple(options["bps_history"]["retained_periods"])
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
                reason = f"{phase} failed: {type(exc).__name__}: {exc}"
                if phase == "acquisition" and row.get("refresh_status") != "not_started":
                    reason = str(row.get("action_required", "")).strip() or reason
                elif phase == "clean verification" and row.get("clean_refresh_detail"):
                    reason = str(row["clean_refresh_detail"])
                row.update(
                    is_blocking=True, clean_refresh_status="failed_retained_previous",
                    clean_refresh_detail=reason, action_required=reason,
                )
                if row.get("refresh_status") == "not_started":
                    row["refresh_status"] = "automatic_refresh_failed"
                failed.append(sid)
                actions.append(sid)
                require_retained(sid, row)
        finally:
            row["dataset_name"] = source.dataset_name
            row["provider"] = source.provider
            row["refresh_run_id"] = run_id
            row["attempted_at"] = attempted_at
            publish_report()
    report = publish_report()
    # Preserve the full attempt before the next filtered refresh replaces the
    # latest report. This includes the reason for each unsuccessful source.
    run_dir = config.root / "output/refresh" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    report.to_csv(run_dir / "source_refresh_status.csv", index=False)
    if unavailable:
        raise AcceptedSourceUnavailable(
            f"Finished all {len(selected)} source checks. {len(accepted)} sources verified. "
            "Database publication blocked by missing or unreadable accepted inputs for "
            + ", ".join(unavailable)
            + f". Restore/provision those inputs before publication. See {report_path}."
        )
    return SourceRefreshSummary(
        accepted_ids=tuple(accepted), action_ids=tuple(dict.fromkeys(actions)),
        failed_ids=tuple(failed), report=report, run_id=run_id,
        retained_county_months=retained_county_months,
        local_ids=tuple(verified_local),
    )
