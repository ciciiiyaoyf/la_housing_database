"""Dispatch the latest archived raw vintage to source-specific cleaners."""

from __future__ import annotations

import json
import logging

import pandas as pd

from src.cleaning.acs import clean_acs_table
from src.cleaning.ahs_table_creator import (
    SOURCE_ID as AHS_TABLE_CREATOR_SOURCE_ID,
    clean_ahs_table_creator,
)
from src.cleaning.bea import clean_bea
from src.cleaning.bls import clean_bls
from src.cleaning.bls_flat import clean_bls_flat
from src.cleaning.ca_cpi import SOURCE_ID as CA_CPI_SOURCE_ID
from src.cleaning.ca_cpi import clean_ca_cpi
from src.cleaning.ca_doi import clean_ca_doi_homeowners
from src.cleaning.cdc_wonder import clean_cdc_wonder
from src.cleaning.census_bps import clean_bps_archive
from src.cleaning.census_pep import SOURCE_IDS as CENSUS_PEP_SOURCE_IDS
from src.cleaning.census_pep import clean_census_pep
from src.cleaning.bps_annual import clean_bps_annual_archive
from src.cleaning.eviction_lab import clean_eviction_lab_county_estimates
from src.cleaning.fhfa import clean_fhfa
from src.cleaning.freddie import clean_freddie
from src.cleaning.irs_migration import clean_irs_soi_county_migration
from src.cleaning.hud_usps import clean_hud_usps_archive
from src.cleaning.hud_pit import (
    LA_FOUR_COC_COMPOSITE_ID,
    LA_FOUR_COC_IDS,
    clean_hud_pit,
)
from src.cleaning.hdis import ROLLING_PERIOD, clean_hdis
from src.cleaning.lahsa import clean_lahsa
from src.cleaning.hsh_reports import clean_hsh_reports
from src.cleaning.hsh_selected_flows import (
    TRANSFORMATION_ID as HSH_SELECTION_TRANSFORMATION_ID,
    clean_hsh_selected_flows,
)
from src.cleaning.official import clean_hvs
from src.cleaning.redfin import clean_redfin
from src.cleaning.redfin_county import (
    clean_redfin_county_bundle, load_accepted_redfin_county_history,
)
from src.cleaning.redfin_zip import clean_redfin_zip_key_metrics
from src.cleaning.sipp import SOURCE_IDS as SIPP_SOURCE_IDS
from src.cleaning.sipp import clean_sipp_state_sensitivity
from src.cleaning.zillow import ZILLOW_SOURCE_IDS, ZillowHistoryGuards, clean_zillow
from src.cleaning.zillow_history import (
    ZILLOW_HISTORY_POLICIES, load_accepted_zillow_history, zillow_history_policy,
)
from src.cleaning.macro_rates import RATE_SERIES, clean_macro_rates
from src.cleaning.macro_labor import clean_macro_labor
from src.cleaning.macro_bea_claims import clean_macro_bea_claims
from src.common.config import ProjectConfig
from src.common.io import raw_path_for_vintage, sha256_file, source_archive_paths
from src.common.transformation_log import record_transformations
from src.ingestion.bps_annual import SOURCE_ID as BPS_ANNUAL_SOURCE_ID


HUD_USPS_SOURCE_ID = "hud_usps_ncwm_quarterly"
CA_DOI_SOURCE_ID = "ca_doi_residential_property_part_i"
REQUIRED_PAUSED_VARIABLE_SOURCE_IDS = frozenset(
    {
        CA_DOI_SOURCE_ID,
        CA_CPI_SOURCE_ID,
        "ca_hdis_system_performance",
        "lahsa_pit_coc_2026",
        *CENSUS_PEP_SOURCE_IDS,
    }
)
HUD_USPS_QUARANTINE_TRANSFORMATION_ID = (
    "hud_usps_quarantine_registration_v1"
)
MACRO_CLEANING_MODULES = {
    **{source_id: "src.cleaning.macro_rates" for source_id in RATE_SERIES},
    "bls_ces_ca_la_industry_earnings": "src.cleaning.macro_labor",
    "dol_ca_ui_claims": "src.cleaning.macro_bea_claims",
    "bea_ca_real_gdp": "src.cleaning.macro_bea_claims",
}
HOMELESSNESS_CLEANING_MODULES = {
    "ca_hdis_system_performance": "src.cleaning.hdis",
    "lahsa_pit_coc_2026": "src.cleaning.lahsa",
}


def _macro_transformation_details(
    source_id: str,
    group: pd.DataFrame,
    variables: tuple[dict, ...],
    record: dict,
) -> dict[str, str]:
    """Add exact dictionary formulas, actual module and archived-source lineage.

    Legacy source log rows are unchanged. For a registered transformation group, every
    emitted variable must have an explicit dictionary transformation; a generic
    normalization description must not conceal a growth or aggregation rule.
    Cleaned provider-last-updated metadata takes precedence over the archive
    fallback, because BEA's release date is parsed from the provider ZIP member.
    """
    module = MACRO_CLEANING_MODULES.get(source_id) or HOMELESSNESS_CLEANING_MODULES.get(source_id)
    if source_id == "bls_laus_la_county" and record.get("retrieval_method") == "official_bls_bulk":
        module = "src.cleaning.bls"
    if module is None:
        return {}
    definitions = {str(item["variable_id"]): item for item in variables}
    variable_ids = sorted(group["variable_id"].dropna().astype(str).unique())
    if not variable_ids:
        raise ValueError(f"Macro transformation group has no variable IDs: {source_id}")
    descriptions = []
    for variable_id in variable_ids:
        definition = definitions.get(variable_id)
        if definition is None:
            raise ValueError(f"Macro transformation has no dictionary entry: {variable_id}")
        formula = str(definition.get("transformation") or "").strip()
        if not formula:
            raise ValueError(f"Macro variable has no explicit transformation: {variable_id}")
        description = f"{variable_id}: {formula}"
        notes = str(definition.get("methodological_notes") or "").strip()
        if notes:
            description += f" Methodological notes: {notes}"
        descriptions.append(description)

    def lineage_value(column: str) -> str:
        values = set()
        if column in group:
            values = {
                str(value).strip() for value in group[column]
                if pd.notna(value) and str(value).strip()
            }
        if values:
            return "|".join(sorted(values))
        fallback = record.get(column)
        if column == "provider_last_updated" and (
            fallback is None or pd.isna(fallback) or not str(fallback).strip()
        ):
            fallback = record.get("source_last_updated")
        return str(fallback).strip() if pd.notna(fallback) else ""

    return {
        "description": " | ".join(descriptions),
        "code_module": module,
        **{
            column: lineage_value(column)
            for column in (
                "source_filename", "checksum_sha256", "retrieved_at",
                "provider_last_updated",
            )
        },
    }


def _hud_usps_transformation_lineage(
    archive_files: list[tuple],
) -> dict[str, str]:
    """Summarize every selected HUD-USPS artifact in one auditable log row."""

    records_by_role: dict[str, list[dict[str, str]]] = {}
    for _, record in archive_files:
        role = str(record.get("artifact_role", ""))
        records_by_role.setdefault(role, []).append(record)

    ncwm_records = sorted(
        records_by_role.get("ncwm_standardized_2020", []),
        key=lambda item: str(item.get("archive_period", "")),
    )
    crosswalk_records = records_by_role.get("tract_zip_crosswalk", [])
    county_reference_records = records_by_role.get(
        "county_fips_reference_2020", []
    )
    if not ncwm_records:
        raise ValueError("HUD-USPS lineage has no quarterly NCWM artifacts")
    if len(crosswalk_records) != 1:
        raise ValueError("HUD-USPS lineage requires exactly one crosswalk")
    if len(county_reference_records) != 1:
        raise ValueError(
            "HUD-USPS lineage requires exactly one county reference"
        )

    ordered_records = [
        *ncwm_records,
        crosswalk_records[0],
        county_reference_records[0],
    ]
    relative_paths = [
        str(record.get("relative_path") or record.get("source_filename") or "")
        for record in ordered_records
    ]
    if any(not path for path in relative_paths):
        raise ValueError("HUD-USPS lineage contains an unnamed input artifact")

    start_period = str(ncwm_records[0].get("archive_period", ""))
    end_period = str(ncwm_records[-1].get("archive_period", ""))
    crosswalk = crosswalk_records[0]
    county_reference = county_reference_records[0]
    crosswalk_vintage = str(crosswalk.get("provider_vintage", "unknown"))
    county_vintage = str(
        county_reference.get("provider_vintage", "unknown")
    )
    input_shape = (
        f"{len(ordered_records)}-file manifest: {len(ncwm_records)} NCWM "
        f"quarters {start_period}..{end_period}; 1 crosswalk "
        f"{crosswalk_vintage}; 1 county reference {county_vintage}"
    )
    description = (
        "Rebuild the HUD-USPS all-residential vacancy proxy from the complete "
        f"official archive: {len(ncwm_records)} NCWM quarters "
        f"{start_period}..{end_period}; fixed tract-to-ZIP crosswalk "
        f"{crosswalk_vintage} ({relative_paths[-2]}); county validation "
        f"reference {county_vintage} ({relative_paths[-1]}). Postal ZIP "
        "outputs remain modeled Los Angeles County portions and no-stat "
        "addresses remain a separate diagnostic."
    )
    data_vintages = sorted(
        {
            str(record["data_vintage"])
            for record in ordered_records
            if record.get("data_vintage")
        }
    )
    return {
        "input_file": "|".join(relative_paths),
        "input_rows_or_shape": input_shape,
        "description": description,
        "source_vintage": "|".join(data_vintages),
    }


def _source_archive_paths_by_period_and_direction(
    root, source_id: str, vintage: str | None = None
) -> list[tuple]:
    """Select a complete acquisition per IRS year, never one file from each batch."""
    manifest_path = root / "metadata" / "raw_file_manifest.csv"
    if not manifest_path.exists():
        return []
    frame = pd.read_csv(manifest_path, dtype=str)
    frame = frame.loc[frame["source_id"].eq(source_id)].copy()
    if frame.empty:
        return []
    frame["_retrieved"] = pd.to_datetime(
        frame["retrieved_at"], utc=True, errors="raise", format="mixed"
    )
    if frame[["archive_period", "migration_direction", "_retrieved"]].isna().any().any():
        raise ValueError("IRS migration manifest lacks an archive period, direction or timestamp")
    if vintage:
        cutoff = pd.Timestamp(vintage, tz="UTC") + pd.Timedelta(days=1)
        frame = frame.loc[frame["_retrieved"] < cutoff]
    selected = []
    for period, archives in frame.sort_values("_retrieved", kind="stable").groupby("archive_period"):
        batch = archives.iloc[-1].get("irs_batch_id")
        if pd.notna(batch):
            pair = archives.loc[archives["irs_batch_id"].eq(batch)]
        else:
            # Legacy acquisitions predate batch IDs and were recorded in pairs.
            pair = archives.tail(2)
            if pair["data_vintage"].nunique() != 1 or (
                "irs_batch_id" in pair and pair["irs_batch_id"].notna().any()
            ):
                raise ValueError(f"Mixed IRS migration vintages for {period}")
        if len(pair) != 2 or set(pair["migration_direction"]) != {"inflow", "outflow"}:
            raise ValueError(f"Incomplete or ambiguous IRS migration batch for {period}")
        for _, row in pair.sort_values("migration_direction").iterrows():
            record = row.drop(labels="_retrieved").dropna().to_dict()
            path = root / record["relative_path"]
            if path.name != record["source_filename"] or sha256_file(path) != record["checksum_sha256"]:
                raise ValueError(f"IRS migration filename or checksum mismatch for {path.name}")
            selected.append((path, record))
    return selected


def _hsh_archive_files(config: ProjectConfig, vintage: str | None = None) -> list[tuple]:
    """Select the latest PDF vintage per observed report/download link."""
    manifest = config.root / "metadata/raw_file_manifest.csv"
    if not manifest.is_file():
        return []
    rows = pd.read_csv(manifest, dtype=str).fillna("")
    if "artifact_role" not in rows:
        return []
    rows = rows.loc[
        rows["source_id"].eq("hsh_county_quarterly_reports")
        & rows["artifact_role"].eq("quarterly_report_pdf")
    ].copy()
    if rows.empty:
        return []
    rows["_retrieved"] = pd.to_datetime(rows["retrieved_at"], utc=True, errors="raise", format="mixed")
    if vintage:
        rows = rows.loc[rows["_retrieved"] < pd.Timestamp(vintage, tz="UTC") + pd.Timedelta(days=1)]
    rows = rows.sort_values("_retrieved").drop_duplicates(["report_number", "download_url"], keep="last")
    selected = []
    for record in rows.drop(columns="_retrieved").to_dict("records"):
        if not record.get("source_publication_date"):
            record["source_publication_date"] = None
        path = config.root / record["relative_path"]
        if not path.is_file():
            raise FileNotFoundError(f"Archived county report PDF is missing: {path}")
        selected.append((path, record))
    return selected


def clean_sources(
    config: ProjectConfig,
    source_filter: str | None = None,
    vintage: str | None = None,
    *,
    strict: bool = False,
    bps_history: dict | None = None,
) -> tuple[list[pd.DataFrame], list[dict]]:
    logger = logging.getLogger("la_housing.clean")
    cleaned: list[pd.DataFrame] = []
    transformations: list[dict] = []
    retained = {}
    if bps_history:
        from src.cleaning.bps_history import load_accepted_county_month
        if (source_filter != "census_bps_county" or vintage or not strict
                or bps_history["source_id"] != source_filter or not bps_history["retained_periods"]):
            raise ValueError("BPS history retention requires an explicit county refresh plan")
        retained = {p: load_accepted_county_month(config, p) for p in bps_history["retained_periods"]}
    for source in config.selected_sources(source_filter):
        if source.source_id == "hsh_county_quarterly_reports":
            archive_files = _hsh_archive_files(config, vintage)
            if not archive_files:
                raise FileNotFoundError("No archived county quarterly-report PDFs available")
            output_dir = config.root / "data/interim/hsh_quarterly_reports"
            # Broad parser outputs are an internal extraction cache, never active
            # database payloads. Reuse only the exact selected archive vintages.
            required_cache = [output_dir / f"{name}.parquet" for name in ("reports", "pages", "tables", "cells", "qr32_verified_sample")]
            cache_matches = False
            if all(path.is_file() for path in required_cache):
                cached = pd.read_parquet(output_dir / "reports.parquet")
                cached_keys = set(zip(cached["report_number"].astype(int), cached["source_url"], cached["checksum_sha256"], cached["retrieved_at"], cached["source_filename"], cached["source_vintage"]))
                requested_keys = {(int(record["report_number"]), record["download_url"], record["checksum_sha256"], record["retrieved_at"], record["source_filename"], record["data_vintage"]) for _, record in archive_files}
                cache_matches = len(cached) == len(archive_files) and cached_keys == requested_keys
            if not cache_matches:
                clean_hsh_reports(archive_files, output_dir)
            selected = clean_hsh_selected_flows(output_dir, output_dir / "selected_flows.parquet")
            for table_name, native_frame in {"raw.hsh_quarterly_flows": selected}.items():
                transformations.append({
                    "transformation_id": HSH_SELECTION_TRANSFORMATION_ID,
                    "source_id": source.source_id,
                    "input_file": "|".join(record["relative_path"] for _, record in archive_files),
                    "output_file": (output_dir / "selected_flows.parquet").relative_to(config.root).as_posix(),
                    "input_rows_or_shape": f"{len(archive_files)} immutable official report PDFs",
                    "output_rows": len(native_frame),
                    "description": (
                        "Select only newly engaged unsheltered persons, interim-housing entries/enrollment, "
                        "and permanent-housing exits/placements using explicit source metric labels. "
                        "Preserve original program, geography, units, period labels, numeric source tokens, "
                        "page/cell location and archive provenance. Exclude unrelated measures and full PDF "
                        "text/OCR payloads from active DuckDB tables; retain a minimal report provenance index. "
                        "Do not sum programs, infer quarters from report numbers, convert frequency, or create "
                        "analytical variable IDs; no canonical fact rows are produced. "
                        "See metadata.hsh_quarterly_report_dictionary and selected_flow_qa.json. Destination: " + table_name
                    ),
                    "code_module": "src.cleaning.hsh_selected_flows",
                    "source_vintage": "|".join(sorted({record["data_vintage"] for _, record in archive_files})),
                    "checksum_sha256": "|".join(record["checksum_sha256"] for _, record in archive_files),
                    "retrieved_at": "|".join(record["retrieved_at"] for _, record in archive_files),
                    "executed_at": pd.Timestamp.now(tz="UTC").isoformat(),
                })
            logger.info("Selected %s county-report flow observations", len(selected))
            continue
        if source.source_id == BPS_ANNUAL_SOURCE_ID:
            archive_files = source_archive_paths(
                config.root, source.source_id, vintage
            )
            if not archive_files:
                qualifier = f" at or before vintage {vintage}" if vintage else ""
                message = (
                    f"No raw archive for {source.source_id}{qualifier}; "
                    "skipping clean"
                )
                if strict or source_filter == BPS_ANNUAL_SOURCE_ID:
                    raise FileNotFoundError(message)
                logger.warning(message)
                continue
            output_path = (
                config.root / "data" / "clean" / f"{source.source_id}.parquet"
            )
            frame = clean_bps_annual_archive(archive_files, output_path)
            record = archive_files[-1][1]
        elif source.source_id.startswith("census_bps_"):
            archive_files = source_archive_paths(
                config.root, source.source_id, vintage
            )
            if not archive_files:
                qualifier = f" at or before vintage {vintage}" if vintage else ""
                message = (
                    f"No raw archive for {source.source_id}{qualifier}; "
                    "skipping clean"
                )
                if strict:
                    raise FileNotFoundError(message)
                logger.warning(message)
                continue
            output_path = (
                config.root / "data" / "clean" / f"{source.source_id}.parquet"
            )
            try:
                frame = clean_bps_archive(
                    archive_files,
                    source.source_id,
                    output_path,
                    config.root
                    / "output"
                    / "coverage"
                    / "bps_archive_coverage.csv",
                    retained=retained,
                    required_periods=bps_history["required_periods"] if bps_history else None,
                )
                record = archive_files[-1][1]
            except Exception as exc:
                logger.error(
                    "Cleaning failed for %s archive: %s", source.source_id, exc
                )
                if strict:
                    raise
                continue
        elif source.source_id == "irs_soi_county_migration":
            archive_files = _source_archive_paths_by_period_and_direction(
                config.root, source.source_id, vintage
            )
            if not archive_files:
                qualifier = f" at or before vintage {vintage}" if vintage else ""
                message = (
                    f"No raw archive for {source.source_id}{qualifier}; "
                    "skipping clean"
                )
                if strict:
                    raise FileNotFoundError(message)
                logger.warning(message)
                continue
            output_path = (
                config.root / "data" / "clean" / f"{source.source_id}.parquet"
            )
            try:
                frame = clean_irs_soi_county_migration(
                    archive_files,
                    source.source_id,
                    output_path,
                    config.root
                    / "output"
                    / "coverage"
                    / "irs_soi_migration_clean_coverage.csv",
                )
                record = archive_files[-1][1]
            except Exception as exc:
                logger.error(
                    "Cleaning failed for %s archive: %s", source.source_id, exc
                )
                if strict:
                    raise
                continue
        elif source.source_id == HUD_USPS_SOURCE_ID:
            archive_files = source_archive_paths(
                config.root, source.source_id, vintage
            )
            if not archive_files:
                qualifier = f" at or before vintage {vintage}" if vintage else ""
                message = (
                    f"No raw archive for {source.source_id}{qualifier}; "
                    "skipping clean"
                )
                if strict or source_filter == HUD_USPS_SOURCE_ID:
                    raise FileNotFoundError(message)
                logger.warning(message)
                continue
            output_path = (
                config.root / "data" / "clean" / f"{source.source_id}.parquet"
            )
            try:
                frame = clean_hud_usps_archive(
                    archive_files,
                    source.source_id,
                    output_path,
                    config.root / "output" / "qa" / "hud_usps_warnings.csv",
                    config.root / "data" / "restricted" / "hud_usps" / "active",
                )
                ncwm_records = [
                    record
                    for _, record in archive_files
                    if record.get("artifact_role") == "ncwm_standardized_2020"
                ]
                record = ncwm_records[-1]
            except Exception as exc:
                logger.error(
                    "Cleaning failed for %s archive: %s", source.source_id, exc
                )
                if strict or source_filter == HUD_USPS_SOURCE_ID:
                    raise
                continue
        else:
            latest = raw_path_for_vintage(config.root, source.source_id, vintage)
            if latest is None:
                qualifier = f" at vintage {vintage}" if vintage else ""
                message = (
                    f"No raw archive for {source.source_id}{qualifier}; "
                    "skipping clean"
                )
                if strict:
                    raise FileNotFoundError(message)
                logger.warning(message)
                continue
            path, record = latest
            output_path = config.root / "data" / "clean" / (
                "redfin_zip_monthly_la_county.parquet"
                if source.source_id == "redfin_zip_monthly"
                else f"{source.source_id}.parquet"
            )
            try:
                if source.source_id in RATE_SERIES:
                    frame = clean_macro_rates(path, record, source.source_id, output_path)
                elif source.source_id == "bls_ces_ca_la_industry_earnings":
                    frame = clean_macro_labor(path, record, output_path)
                elif source.source_id in {"dol_ca_ui_claims", "bea_ca_real_gdp"}:
                    frame = clean_macro_bea_claims(path, record, source.source_id, output_path)
                elif source.source_id.startswith("zillow_"):
                    history_policy = zillow_history_policy(config, source.source_id)
                    accepted_history = None
                    approved_geo_ids = None
                    if history_policy in ZILLOW_HISTORY_POLICIES:
                        if vintage is not None:
                            raise ValueError("A historical-vintage clean cannot replace active Zillow history")
                        accepted_history, approved_geo_ids = load_accepted_zillow_history(config, source.source_id)
                    frame = clean_zillow(
                        path, record, source.source_id, output_path,
                        accepted_history=accepted_history,
                        update_strategy=history_policy,
                        approved_geo_ids=approved_geo_ids,
                        history_guards=ZillowHistoryGuards(**config.pipeline.get("zillow_history_guards", {})),
                    )
                elif source.source_id == "redfin_zip_monthly":
                    frame = clean_redfin_zip_key_metrics(
                        path,
                        record,
                        config.root
                        / "data"
                        / "clean"
                        / "geography.parquet",
                        output_path,
                        config.root
                        / "data"
                        / "interim"
                        / "redfin_zip_monthly_observations.parquet",
                        config.root / "output" / "coverage",
                    )
                elif source.source_id == "redfin_county_monthly" and (
                    record.get("source_schema_version") == "redfin_county_public_monthly_v2"
                ):
                    frame = clean_redfin_county_bundle(
                        path, record, output_path,
                        accepted_history=load_accepted_redfin_county_history(config),
                    )
                elif source.source_id.startswith("redfin_"):
                    frame = clean_redfin(
                        path, record, source.source_id, output_path
                    )
                elif source.source_id == "bls_laus_la_county":
                    frame = clean_bls(path, record, output_path)
                elif source.source_id in {
                    "bls_ces_la_metro",
                    "bls_cpi_la_metro",
                }:
                    frame = clean_bls_flat(
                        path, record, source.source_id, output_path
                    )
                elif source.source_id == "freddie_mac_pmms":
                    frame = clean_freddie(path, record, output_path)
                elif source.source_id.startswith("fhfa_hpi_"):
                    frame = clean_fhfa(
                        path, record, source.source_id, output_path
                    )
                elif source.source_id == CA_DOI_SOURCE_ID:
                    frame = clean_ca_doi_homeowners(
                        path, record, output_path
                    )
                elif source.source_id == CA_CPI_SOURCE_ID:
                    frame = clean_ca_cpi(path, record, output_path)
                elif source.source_id in CENSUS_PEP_SOURCE_IDS:
                    frame = clean_census_pep(path, record, output_path)
                elif source.source_id.startswith("bea_"):
                    frame = clean_bea(
                        path, record, source.source_id, output_path
                    )
                elif source.source_id.startswith("census_acs_"):
                    request_end_year = str(record.get("request_end_year", "")).strip()
                    expected_end_date = (
                        f"{request_end_year}-12-31"
                        if request_end_year.isdigit()
                        else source.selected_end_date or None
                    )
                    frame = clean_acs_table(
                        path,
                        record,
                        source.source_id,
                        config.root / "data" / "clean" / "geography.parquet",
                        output_path,
                        expected_start_date=source.selected_start_date or None,
                        expected_end_date=expected_end_date,
                        database_path=(
                            config.root / config.pipeline["database_path"]
                            if path.suffix.lower() == ".zip" else None
                        ),
                    )
                elif source.source_id.startswith("census_hvs_"):
                    frame = clean_hvs(
                        path,
                        record,
                        source.source_id,
                        output_path,
                    )
                elif source.source_id == "hud_pit_coc_2007_2025":
                    frame = clean_hud_pit(
                        path,
                        record,
                        output_path,
                        composite_mapping={
                            LA_FOUR_COC_COMPOSITE_ID: LA_FOUR_COC_IDS
                        },
                    )
                elif source.source_id == "ca_hdis_system_performance":
                    frame = clean_hdis(path, record, output_path)
                elif source.source_id == "lahsa_pit_coc_2026":
                    frame = clean_lahsa(path, record, output_path)
                elif source.source_id.startswith("cdc_wonder_"):
                    frame = clean_cdc_wonder(
                        path, record, source.source_id, output_path
                    )
                elif source.source_id == "eviction_lab_county_estimates":
                    frame = clean_eviction_lab_county_estimates(
                        path, record, output_path
                    )
                elif source.source_id in SIPP_SOURCE_IDS:
                    frame = clean_sipp_state_sensitivity(
                        path, record, output_path
                    )
                elif source.source_id == AHS_TABLE_CREATOR_SOURCE_ID:
                    expected_period = int(source.selected_end_date[:4])
                    frame = clean_ahs_table_creator(
                        path,
                        record,
                        output_path,
                        expected_source_period=expected_period,
                        expected_geography="California",
                    )
                else:
                    message = f"No cleaner registered for {source.source_id}"
                    if strict:
                        raise NotImplementedError(message)
                    logger.warning(message)
                    continue
            except Exception as exc:
                logger.error("Cleaning failed for %s: %s", source.source_id, exc)
                if strict or (
                    (source.source_id in ZILLOW_SOURCE_IDS
                     and zillow_history_policy(config, source.source_id) in ZILLOW_HISTORY_POLICIES)
                    or
                    source.source_id.startswith("census_acs_")
                    or source.source_id in REQUIRED_PAUSED_VARIABLE_SOURCE_IDS
                    or source_filter in {
                        "hud_pit_coc_2007_2025",
                        AHS_TABLE_CREATOR_SOURCE_ID,
                        *SIPP_SOURCE_IDS,
                    }
                ):
                    raise
                continue
        try:
            cleaned.append(frame)
            hud_lineage = (
                _hud_usps_transformation_lineage(archive_files)
                if source.source_id == HUD_USPS_SOURCE_ID
                else None
            )
            bps_annual_lineage = (
                {
                    "input_file": "|".join(
                        record["source_filename"] for _, record in archive_files
                    ),
                    "input_rows_or_shape": (
                        f"{len(archive_files)} final-annual county files"
                    ),
                    "description": (
                        "Parse each official final-annual Census county file, "
                        "retain Los Angeles County one-unit total and reported "
                        "units, preserve imputation and pre/post-2022 universe "
                        "flags, and keep the series annual without mixing it "
                        "with monthly current/YTD observations."
                    ),
                    "source_vintage": max(
                        str(record["data_vintage"])
                        for _, record in archive_files
                    ),
                }
                if source.source_id == BPS_ANNUAL_SOURCE_ID
                else None
            )
            lineage = hud_lineage or bps_annual_lineage
            append_diagnostics = frame.attrs.get("append_diagnostics")
            history_diagnostics = frame.attrs.get("history_diagnostics")
            log_frame = frame
            acs_summary = frame.attrs.get("acs_summary")
            if acs_summary is not None:
                # Record a successful verification even when there is no newer
                # release. Never attribute earlier rows to this new download.
                matched, added = acs_summary["matched"], acs_summary["added"]
                # Replaying a previously accepted archive can match the current
                # filename even though none of its observations are new.
                log_frame = (
                    frame.loc[frame.source_filename.eq(record["source_filename"])]
                    if added else frame.iloc[:0]
                )
                if len(log_frame) != added:
                    raise ValueError("ACS Summary File lineage differs from appended observations")
                logger.info("%s Summary File verified %d matching cells and added %d",
                            source.source_id, matched, added)
                transformations.append({
                    "transformation_id": "acs_5year_summary_verification_v1",
                    "source_id": source.source_id,
                    "input_file": record["source_filename"],
                    "output_file": output_path.relative_to(config.root).as_posix(),
                    "input_rows_or_shape": matched + added, "output_rows": len(frame),
                    "description": (
                        f"Verified {matched} overlapping ACS cells including missing values. "
                        f"Kept {len(frame) - added} accepted observations with original "
                        f"provenance and added {added} cells from Census Summary Files."
                    ),
                    "code_module": "src.cleaning.acs",
                    "source_vintage": record["data_vintage"], "source_filename": record["source_filename"],
                    "checksum_sha256": record["checksum_sha256"], "retrieved_at": record["retrieved_at"],
                    "executed_at": pd.Timestamp.now(tz="UTC").isoformat(),
                })
            if retained:
                for period, original in retained.items():
                    origin = original.iloc[0]
                    transformations.append({
                        "transformation_id": "bps_county_retain_verified_history_v1",
                        "source_id": source.source_id,
                        "input_file": "clean.census_bps_county",
                        "output_file": output_path.relative_to(config.root).as_posix(),
                        "input_rows_or_shape": len(original), "output_rows": len(original),
                        "description": f"Preserve verified {period} LA County permit rows with original lineage after Census rejection.",
                        "code_module": "src.cleaning.bps_history",
                        "source_vintage": origin.source_vintage, "source_filename": origin.source_filename,
                        "checksum_sha256": origin.checksum_sha256, "retrieved_at": origin.retrieved_at,
                        "executed_at": pd.Timestamp.now(tz="UTC").isoformat(),
                    })
                log_frame = frame.loc[~frame.observation_date.dt.strftime("%Y-%m").isin(retained)]
            if history_diagnostics is not None or append_diagnostics is not None:
                strategy = "latest_verified_history" if history_diagnostics is not None else "append_only"
                coverage_path = config.root / "output" / "coverage" / f"{source.source_id}_{strategy}.json"
                coverage_path.parent.mkdir(parents=True, exist_ok=True)
                pending = coverage_path.with_suffix(".json.tmp")
                pending.write_text(
                    json.dumps(history_diagnostics or append_diagnostics, indent=2, default=str), encoding="utf-8"
                )
                pending.replace(coverage_path)
            if append_diagnostics is not None:
                # The merge contract retains accepted rows first, then additions.
                # Never attribute retained observations to today's downloaded file.
                log_frame = frame.iloc[append_diagnostics["accepted_rows_preserved"]:]
            for transformation_id, group in log_frame.groupby("transformation_id"):
                macro_details = _macro_transformation_details(
                    source.source_id, group, config.variables, record
                )
                if acs_summary is not None:
                    macro_details = {
                        "description": (
                            "Map official ACS Summary File estimates and margins of error to "
                            "their five-year vintage, LA County and configured Census ZCTAs. "
                            "Preserve source nulls and use validated vintage-specific B25127 cells."
                        ),
                        "code_module": "src.cleaning.acs",
                        "source_filename": record["source_filename"],
                        "checksum_sha256": record["checksum_sha256"],
                        "retrieved_at": record["retrieved_at"],
                    }
                elif history_diagnostics is not None:
                    macro_details = {
                        "description": (
                            "Reshape every in-scope geography and month of one verified Zillow release. "
                            "Replace the full active series, including revised values, backfills and "
                            "published nulls. Audit dates and geography coverage against the prior "
                            "DuckDB facts. Never carry forward omitted observations or splice releases."
                        ),
                        "code_module": "src.cleaning.zillow",
                        "source_filename": record["source_filename"],
                        "checksum_sha256": record["checksum_sha256"],
                        "retrieved_at": record["retrieved_at"],
                    }
                elif append_diagnostics is not None:
                    macro_details = {
                        "description": (
                            "Preserve all accepted DuckDB Zillow observations, nulls and provenance unchanged; "
                            "append dates later than each existing series' accepted calendar endpoint. "
                            "New approved geographies append only after the source-wide endpoint. "
                            "Ignore historical revisions and backfills, retain absent geographies, "
                            "and never interpolate or fill missing housing values."
                        ),
                        "code_module": "src.cleaning.zillow",
                        "source_filename": record["source_filename"],
                        "checksum_sha256": record["checksum_sha256"],
                        "retrieved_at": record["retrieved_at"],
                    }
                elif source.source_id == "redfin_county_monthly" and (
                    record.get("source_schema_version") == "redfin_county_public_monthly_v2"
                ):
                    macro_details = {
                        "description": (
                            "Verify immutable bundle member checksums; select eight California "
                            "counties, explicit NSA flags and exact calendar months from the "
                            "official housing-market and price-drop CSVs. Use INVENTORY for "
                            "month-end inventory. Divide PERCENT ACTIVE WITH PRICE DROPS (%) "
                            "and AVERAGE SALE TO LIST RATIO (%) by 100. Replace the full active "
                            "county history from this release without splicing legacy levels; "
                            "reject loss of previously nonmissing live DuckDB county/variable/month "
                            "keys, preserve nulls and per-member provenance in the raw bundle."
                        ),
                        "code_module": "src.cleaning.redfin_county",
                    }
                elif source.source_id == "fhfa_hpi_state_purchase_only":
                    macro_details = {
                        "description": (
                            "Normalize exact index_nsa/index_sa or indx_nsa/indx_sa "
                            "provider header spellings; reject ambiguous or missing "
                            "required columns. Select California purchase-only HPI, "
                            "preserve published values, quarterly dates and separate "
                            "SA/NSA variables without interpolation."
                        ),
                        "code_module": "src.cleaning.fhfa",
                    }
                elif source.source_id == "irs_soi_county_migration":
                    inputs = [item for _, item in archive_files]
                    filenames = "|".join(item["source_filename"] for item in inputs)
                    macro_details = {
                        "input_file": filenames,
                        "input_rows_or_shape": f"{len(inputs)} county migration files",
                        "source_filename": filenames,
                        "checksum_sha256": "|".join(item["checksum_sha256"] for item in inputs),
                        "retrieved_at": "|".join(item["retrieved_at"] for item in inputs),
                        "source_vintage": "|".join(item["data_vintage"] for item in inputs),
                        "description": (
                            "Decode immutable official CSV bytes using UTF-8-sig "
                            "with Latin-1 fallback for legacy files. Preserve leading-zero "
                            "FIPS identifiers and select the Los Angeles County total "
                            "migration inflow/outflow rows for each complete filing-year "
                            "pair. Net returns, exemptions and AGI equal inflow minus "
                            "outflow. Attach each directional input's own file identity. "
                            "Net rows name both files and use the later retrieval for "
                            "the single-file manifest join. Preserve the methodology flag."
                        ),
                        "code_module": "src.cleaning.irs_migration",
                    }
                transformations.append(
                    {
                        "transformation_id": transformation_id,
                        "source_id": source.source_id,
                        "input_file": (
                            lineage["input_file"]
                            if lineage
                            else record["source_filename"]
                        ),
                        "output_file": (
                            "data/clean/ca_hdis_system_performance.parquet"
                            "|data/interim/ca_hdis_system_performance_native.parquet"
                            "|data/interim/ca_hdis_system_performance_dictionary.parquet"
                            if source.source_id == "ca_hdis_system_performance"
                            else
                            "data/clean/redfin_zip_monthly_la_county.parquet"
                            "|data/interim/redfin_zip_monthly_observations.parquet"
                            if source.source_id == "redfin_zip_monthly"
                            else output_path.relative_to(
                                config.root
                            ).as_posix()
                        ),
                        "input_rows_or_shape": (
                            lineage["input_rows_or_shape"]
                            if lineage
                            else "provider-specific"
                        ),
                        "output_rows": len(group),
                        "description": (
                            lineage["description"]
                            if lineage
                            else (
                                "Validate the Key Metrics schema, filter the national "
                                "CSV through the versioned LA County ZIP reference, "
                                "apply any manifest-selected period bounds, preserve "
                                "rolling-three-month windows, and retain provider YoY "
                                "percent and days changes as distinct variables. Fields "
                                "absent from a source contract stay null; additional "
                                "reviewed all-metrics fields remain raw-only. Accept the "
                                "87-column official_all_metrics_nsa_v4 contract only "
                                "when every source row explicitly declares seasonal "
                                "adjustment false; added metrics and renamed months-of-supply "
                                "change fields remain raw-only. Emit the "
                                "LA clean table plus long observations with schema-version lineage."
                                if source.source_id == "redfin_zip_monthly"
                                else (
                                    "Read the official California DOI XLSX "
                                    "OOXML pivot cache; filter POLICY_TYPE "
                                    "exactly to Homeowners Multi-Peril; sum "
                                    "WP and WE across all coverage ranges by "
                                    "EXP_YEAR; calculate sum(WP) / sum(WE); "
                                    "and emit nominal California annual "
                                    "controls without frequency expansion."
                                    if source.source_id == CA_DOI_SOURCE_ID
                                    else (
                                        "Validate the official 2025 SIPP California published "
                                        "state-table cells and embedded 2026-07-15 release note; "
                                        "multiply rounded households, holding share, and "
                                        "conditional mean into one 2024 statewide sensitivity; "
                                        "flag the broader universe, 99th-percentile truncation, "
                                        "rounding, and absence of a covariance-based standard "
                                        "error; never populate calibrated FHFA/NMDB county IDs."
                                        if source.source_id in SIPP_SOURCE_IDS
                                        else (
                                            "Validate the official 2023 California AHS Table 14A "
                                            "export and its published margins of error; normalize "
                                            "displayed household counts from thousands; reconcile "
                                            "fourteen reported outstanding-principal bins; and "
                                            "construct the reported-case proxy as their household "
                                            "sum times the published conditional mean. Exclude "
                                            "unreported balances, do not extrapolate to all "
                                            "mortgage households, and do not invent an aggregate "
                                            "standard error or confidence interval."
                                            if source.source_id
                                            == AHS_TABLE_CREATOR_SOURCE_ID
                                            else
                                            "Source-specific normalization to the shared observation "
                                            "contract; identifiers retained as strings and missing "
                                            "values not interpolated."
                                        )
                                    )
                                )
                            )
                        ),
                        "code_module": transformation_id.rsplit("_v", 1)[0],
                        "source_vintage": (
                            lineage["source_vintage"]
                            if lineage
                            else record["data_vintage"]
                        ),
                        "executed_at": pd.Timestamp.now(tz="UTC").isoformat(),
                        **macro_details,
                    }
                )
            logger.info("Cleaned %s: %s observations", source.source_id, len(frame))
            if source.source_id == "ca_hdis_system_performance":
                native_path = config.root / "data/interim/ca_hdis_system_performance_native.parquet"
                native = pd.read_parquet(native_path)
                has_rolling = ROLLING_PERIOD in native
                transformations.append(
                    {
                        "transformation_id": "ca_hdis_provider_native_v2" if has_rolling else "ca_hdis_provider_native_v1",
                        "source_id": source.source_id,
                        "input_file": record["source_filename"],
                        "output_file": (
                            "data/interim/ca_hdis_system_performance_native.parquet|"
                            "data/interim/ca_hdis_system_performance_dictionary.parquet"
                        ),
                        "input_rows_or_shape": (
                            "provider data and dictionary CSVs matched to CKAN DataStore IDs"
                            if has_rolling else "complete DataStore records and provider dictionary"
                        ),
                        "output_rows": len(native),
                        "description": (
                            f"Preserve CSV text including blanks and N/A. Keep {ROLLING_PERIOD} "
                            "in the native table and dictionary only. Restrict PIT reconciliation "
                            "to 2020-2025 calendar years, retaining missing values as nulls."
                            if has_rolling else
                            "Preserve all provider location/metric/period fields and N/A text, "
                            "including statewide and explicitly published county rows, with "
                            "source provenance. Retain the provider dictionary verbatim, including "
                            "its 2025 label inconsistency. No rescaling, geography allocation, "
                            "frequency conversion, or new analytical variable IDs."
                        ),
                        "code_module": "src.cleaning.hdis",
                        "source_vintage": record["data_vintage"],
                        "source_filename": record["source_filename"],
                        "checksum_sha256": record["checksum_sha256"],
                        "retrieved_at": record["retrieved_at"],
                        "executed_at": pd.Timestamp.now(tz="UTC").isoformat(),
                    }
                )
        except Exception as exc:
            logger.error(
                "Transformation logging failed for %s: %s",
                source.source_id,
                exc,
            )
            if (
                source_filter == HUD_USPS_SOURCE_ID
                or source.source_id in REQUIRED_PAUSED_VARIABLE_SOURCE_IDS
                or (source.source_id in ZILLOW_SOURCE_IDS
                    and zillow_history_policy(config, source.source_id) in ZILLOW_HISTORY_POLICIES)
            ):
                raise
            if strict:
                raise
    if transformations:
        record_transformations(
            config.root, transformations, "cleaning",
            active_source_ids={source.source_id for source in config.sources} | {"multiple"},
            replaced_source_ids={sid for sid, policy in config.pipeline.get("source_history_update_policies", {}).items()
                                 if policy == "latest_verified_history" and sid in ZILLOW_SOURCE_IDS},
        )
    return cleaned, transformations
