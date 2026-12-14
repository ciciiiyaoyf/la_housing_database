"""Build a bounded static browsing trial from explicitly approved analytical tables.

This is a presentation export, not a database distribution or data refresh. All
values, nulls, source labels, and identifier strings retain their source meaning.
"""

from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timezone
from decimal import Decimal
from collections.abc import Iterable
import gzip
import hashlib
import json
import math
from pathlib import Path
import shutil
from typing import Any
from uuid import uuid4

import duckdb
import pandas as pd
import yaml

from src.cleaning.hdis import ROLLING_PERIOD
from src.common.config import ROOT, load_config
from src.reporting.browser_categories import variable_category
from src.reporting.data_browser import DATASET_LABELS
from src.reporting.query import (
    DATASETS, TABLE_DATASETS, _geography_scope, _observation_query, _table_query,
    _table_frequency, export_catalog, list_datasets, query_catalog,
)


RECORD_DATASETS = {
    "hdis-native": {"table": "raw.ca_hdis_system_performance", "dictionary": "metadata.ca_hdis_system_performance_dictionary", "label": "HDIS — Provider-native system performance"},
    "hdis-pit-reconciliation": {"table": "clean.ca_hdis_system_performance", "dictionary": "metadata.ca_hdis_system_performance_dictionary", "label": "HDIS — PIT reconciliation (noncanonical)"},
    "hsh-selected-flows": {"table": "raw.hsh_quarterly_flows", "dictionary": "metadata.hsh_quarterly_report_dictionary", "label": "HSH — Selected program flows"},
    "hsh-report-index": {"table": "raw.hsh_quarterly_reports", "dictionary": "metadata.hsh_quarterly_report_dictionary", "label": "HSH — Quarterly report index"},
}
APPROVED_DATASETS = frozenset({*DATASETS, *TABLE_DATASETS, *RECORD_DATASETS})
BLOCKED_SOURCES = frozenset({"hud_usps_ncwm_quarterly", "fred_baa10y"})
MAX_PART_BYTES = 8 * 1024 * 1024
TRANSFORMATION_ID = "static_browser_presentation_export_v2"
CHART_SERIES_DICTIONARY_PATH = "metadata/static_browser_chart_dictionary.csv"
CHART_SERIES_SELECTORS = {
    "county_monthly": (),
    "zip_monthly": (),
    "zip_regime_quarterly": (),
    "zip_regime_summary_quarterly": ("regime_id",),
    "zip_regime_transition_quarterly": ("from_regime_id", "to_regime_id"),
}
SELECTOR_COLUMNS = (
    "source_id", "source_vintage", "native_frequency", "final_frequency", "source_frequency", "frequency",
    "information_cutoff_date", "as_of_date", "vintage_id", "estimate_variant", "scenario_name",
    "regime_id", "from_regime_id", "to_regime_id", "row_type", "fhfa_geography_id", "hvs_geography_id",
    "Location", "Metric", "selection_category", "program_label", "period_label", "report_id",
    "extraction_status", "source_metric_label", "quality_flag",
)


def _blocked(value: str) -> bool:
    lowered = value.lower()
    return ("zori" in lowered and "nsa" in lowered) or any(
        token in lowered for token in ("usps_", "baa10y", "baa_10y", "deprecated_zori")
    )


def _json_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat() if value.tzinfo is None and value.time().isoformat() == "00:00:00" else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Non-finite numeric value cannot be represented faithfully in JSON.")
        return value
    if isinstance(value, Decimal):
        # Strings preserve decimal precision; the viewer can display/export them.
        return str(value)
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > 2**53 - 1:
        return str(value)
    if isinstance(value, (str, int, bool)):
        return value
    raise TypeError(f"Unsupported static-export value type: {type(value).__name__}")


def _encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _load_export_config(path: Path) -> dict[str, Any]:
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or config.get("schema_version") not in (1, 2):
        raise ValueError("Static browser configuration must have schema_version: 1 or 2.")
    entries = config.get("datasets")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Static browser configuration requires a dataset allowlist.")
    seen: set[str] = set()
    for entry in entries:
        dataset = entry.get("id")
        if dataset not in APPROVED_DATASETS or dataset in seen:
            raise ValueError(f"Unapproved or repeated static-browser dataset: {dataset!r}.")
        seen.add(dataset)
        expected_kind = "observations" if dataset in DATASETS else "records" if dataset in RECORD_DATASETS else "table"
        if entry.get("kind", expected_kind) != expected_kind:
            raise ValueError(f"Dataset {dataset} has an invalid kind.")
        entry["kind"] = expected_kind
        include_chart_series = entry.get("include_chart_series", False)
        if not isinstance(include_chart_series, bool) or (include_chart_series and dataset != "nine-constructions"):
            raise ValueError("Chart availability is approved only for nine-constructions.")
        if include_chart_series and entry.get("chart_series_dictionary_path") != CHART_SERIES_DICTIONARY_PATH:
            raise ValueError("Chart availability requires its approved field dictionary.")
        ids = entry.get("variable_ids", [])
        sources = entry.get("provenance_source_ids", [])
        if (not ids and expected_kind != "records") or len(ids) != len(set(ids)) or any(_blocked(item) for item in ids):
            raise ValueError(f"Dataset {dataset} has an invalid or restricted variable allowlist.")
        if expected_kind == "records" and (ids or not entry.get("columns") or any(_blocked(name) for name in entry["columns"])):
            raise ValueError(f"Record dataset {dataset} requires a public field allowlist and no invented variable IDs.")
        if not sources or any(source in BLOCKED_SOURCES or _blocked(source) for source in sources):
            raise ValueError(f"Dataset {dataset} has an invalid or restricted source allowlist.")
        if any(not _blocked(item) for item in entry.get("excluded_variable_ids", [])):
            raise ValueError("Only explicitly restricted variables may be excluded from the catalog.")
    return config


def build_chart_series(dataset_manifest: dict[str, Any], batches: Iterable[Iterable[list[Any]]]) -> list[dict[str, Any]]:
    """Index actual nine-constructions series without changing observations.

    Batches contain rows already serialized for the public JSON payloads. This
    lets an interface-only release reuse the same data files. Applicable null
    rows remain in row_count; finite JSON numbers (including zero, excluding
    bools and precision-preserved text) determine numeric_count and date bounds.
    Regime summaries and transitions retain their distinct series keys.
    """
    if dataset_manifest.get("id") != "nine-constructions":
        raise ValueError("Chart availability is approved only for nine-constructions.")
    columns = dataset_manifest["columns"]
    indexes = {name: index for index, name in enumerate(columns)}
    required = {"row_type", "applicable_variable_ids", dataset_manifest["geo_id_column"], dataset_manifest["date_column"]}
    if missing := required - indexes.keys():
        raise ValueError(f"Chart availability is missing required columns: {sorted(missing)}.")
    variable_indexes = {item["variable_id"]: indexes[item["table_column"]] for item in dataset_manifest["variables"]}
    place_index = indexes[dataset_manifest["geo_id_column"]]
    date_index = indexes[dataset_manifest["date_column"]]
    geography_index = indexes.get(dataset_manifest.get("geography_column", ""))
    groups: dict[tuple, dict[str, Any]] = {}
    for batch in batches:
        for row in batch:
            if len(row) != len(columns):
                raise ValueError("Chart availability row does not match the published columns.")
            row_type = str(row[indexes["row_type"]] or "")
            if row_type not in CHART_SERIES_SELECTORS:
                raise ValueError(f"Chart availability has an unapproved row type: {row_type!r}.")
            selector_columns = CHART_SERIES_SELECTORS[row_type]
            if missing := set(selector_columns) - indexes.keys():
                raise ValueError(f"Chart availability is missing series keys: {sorted(missing)}.")
            selectors = tuple((name, "" if row[indexes[name]] is None else str(row[indexes[name]])) for name in selector_columns)
            place = "" if row[place_index] is None else str(row[place_index])
            geography = (str(row[geography_index] or "") if geography_index is not None
                         else _geography_label(place, dataset_manifest.get("geography_type", "unknown")))
            observation_date = str(row[date_index])[:10] if row[date_index] is not None else None
            applicable = set(str(row[indexes["applicable_variable_ids"]] or "").split("|"))
            for variable_id in applicable & variable_indexes.keys():
                key = (variable_id, place, geography, row_type, selectors)
                if key not in groups:
                    groups[key] = {"variable_id": variable_id, "place": place, "geography": geography,
                                   "row_type": row_type, "selectors": dict(selectors), "row_count": 0,
                                   "numeric_count": 0, "min_date": None, "max_date": None}
                group = groups[key]
                group["row_count"] += 1
                value = row[variable_indexes[variable_id]]
                if type(value) not in (int, float) or not math.isfinite(value):
                    continue
                group["numeric_count"] += 1
                if observation_date:
                    group["min_date"] = min(group["min_date"], observation_date) if group["min_date"] else observation_date
                    group["max_date"] = max(group["max_date"], observation_date) if group["max_date"] else observation_date
    return [groups[key] for key in sorted(groups)]


def _published_row_batches(site: Path, dataset_manifest: dict[str, Any]) -> Iterable[list[list[Any]]]:
    for part in dataset_manifest["parts"]:
        payload = json.loads(gzip.decompress((site / part["path"]).read_bytes()))
        if payload["columns"] != dataset_manifest["columns"] or len(payload["rows"]) != part["row_count"]:
            raise ValueError("Chart availability input does not match the published catalog.")
        yield payload["rows"]


def _quote(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _serializable_query(connection, sql: str, parameters: list) -> str:
    """Expose timezone instants as full-precision UTC text without optional pytz."""
    schema = connection.execute(f"DESCRIBE ({sql})", parameters).fetchall()
    columns = [f"CAST({_quote(name)} AS VARCHAR) AS {_quote(name)}" if "TIME ZONE" in dtype else _quote(name)
               for name, dtype, *_ in schema]
    return f"SELECT {', '.join(columns)} FROM ({sql}) static_source"


def _selected_query(connection, entry: dict) -> tuple[str, list, Any]:
    """Return the exact public projection; future scope drift is a hard failure."""
    dataset = entry["id"]
    allowed = set(entry["variable_ids"])
    excluded = set(entry.get("excluded_variable_ids", []))
    if dataset in RECORD_DATASETS:
        definition = RECORD_DATASETS[dataset]
        table = definition["table"]
        actual = [row[0] for row in connection.execute(f"DESCRIBE {table}").fetchall()]
        expected = entry["columns"]
        if dataset == "hdis-native" and ROLLING_PERIOD not in actual:
            # Earlier HDIS releases contain only the six calendar years.
            expected = [name for name in expected if name != ROLLING_PERIOD]
        omitted = entry.get("excluded_columns", [])
        if set(actual) != set(expected) | set(omitted):
            raise ValueError(f"Record dataset {dataset} field allowlist changed; review before publishing.")
        if any(name not in {"relative_path", "stored_path", "local_path", "absolute_path"} for name in omitted):
            raise ValueError("Record exclusions may remove only technical local path fields.")
        columns = [name for name in actual if name in expected]
        sql = f"SELECT {', '.join(_quote(name) for name in columns)} FROM {table}"
        parameters = []
        dictionary = definition["dictionary"]
        metadata = connection.execute(f"SELECT * FROM {dictionary}").fetchdf()
        if "table_name" in metadata:
            metadata = metadata.loc[metadata["table_name"].isin([table, table.split(".")[-1]])].copy()
        if metadata.empty:
            raise ValueError(f"Record dataset {dataset} has no field dictionary.")
        if dataset == "hdis-native" and (ROLLING_PERIOD in actual) != metadata["column"].eq(ROLLING_PERIOD).any():
            raise ValueError("HDIS reporting periods disagree with the provider dictionary.")
        if dataset == "hdis-pit-reconciliation":
            descriptions = {
                "observation_date": "December 31 of the provider reporting-column year; not a verified PIT count date.",
                "source_observation_date": "Unavailable original PIT count date; retained as null.",
                "period_start": "January 1 of the provider reporting-column year; not the start of a measured homeless flow.",
                "period_end": "December 31 of the provider reporting-column year; not a verified PIT count date.",
                "geo_id": "Existing native CoC identifier; no county substitution.",
                "variable_id": "Existing HUD PIT identifier used only for source reconciliation; these HDIS rows are not canonical HUD facts.",
                "value": "Numeric provider PIT Count or M1b value, with source N/A retained as null. M1b may refer to an earlier count year.",
                "reported_value": "Numeric provider value retained by the existing cleaner; exact provider text remains in HDIS native records.",
                "quality_flag": "Existing source metric, missingness, noncanonical supplement, and unspecified count-year flags; preserve before interpretation.",
                "transformation_id": "Existing ca_hdis_pit_native_coc_v1 cleaning transformation; publication does not recalculate it.",
            }
            metadata = pd.DataFrame([{"field_name": name, "data_type": dtype,
                "description": descriptions.get(name, f"Existing standardized {name} field retained from clean.ca_hdis_system_performance."),
                "metadata_source": "src.cleaning.hdis.clean_hdis|src.cleaning.common.finalize"}
                for name, dtype, *_ in connection.execute(f"DESCRIBE {table}").fetchall()])
    elif dataset in DATASETS:
        table = DATASETS[dataset].table
        actual = {row[0] for row in connection.execute(f"SELECT DISTINCT variable_id FROM {table}").fetchall()}
        if actual != allowed | excluded:
            raise ValueError(f"Dataset {dataset} variable allowlist changed; review before publishing. "
                             f"Unapproved={sorted(actual - allowed - excluded)}; absent={sorted(allowed - actual)}")
        sql, parameters = _observation_query(connection, dataset=dataset, variable_ids=sorted(allowed))
        metadata = query_catalog(connection, variable_ids=sorted(allowed)).copy()
        metadata.insert(0, "table_column", "value")
        metadata.insert(0, "table_name", table)
        metadata["row_identifier_column"] = "variable_id"
        metadata["row_identifier_value"] = metadata["variable_id"]
    else:
        _, _, full_metadata = _table_query(connection, dataset=dataset)
        actual = set(full_metadata["variable_id"])
        if actual != allowed | excluded:
            raise ValueError(f"Dataset {dataset} variable allowlist changed; review before publishing. "
                             f"Unapproved={sorted(actual - allowed - excluded)}; absent={sorted(allowed - actual)}")
        sql, parameters, metadata = _table_query(connection, dataset=dataset, variable_ids=sorted(allowed))
    columns = [row[0] for row in connection.execute(f"DESCRIBE ({sql})", parameters).fetchall()]
    if any(_blocked(column) for column in columns):
        raise ValueError(f"Dataset {dataset} public projection still contains a restricted column.")
    if "source_id" in columns:
        source_values = [row[0] for row in connection.execute(f"SELECT DISTINCT source_id FROM ({sql}) q", parameters).fetchall()]
        observed_sources = {part for value in source_values if value for part in str(value).split("|")}
        if observed_sources - set(entry["provenance_source_ids"]):
            raise ValueError(f"Dataset {dataset} exposes unapproved source IDs: {sorted(observed_sources - set(entry['provenance_source_ids']))}")
    return _serializable_query(connection, sql, parameters), parameters, metadata


def _geography_label(value: object, fallback: str) -> str:
    text = str(value or "")
    if text == "US":
        return "national"
    for prefix, label in (("COUNTY_", "county"), ("STATE_", "state"), ("ZIP_", "postal_zip"),
                          ("ZCTA_", "zcta"), ("METRODIV_", "metro_division"), ("METRO_", "metro"),
                          ("COC_COMPOSITE_", "explicit_coc_composite"), ("COC_", "continuum_of_care"),
                          ("TRACT_", "tract_2020"), ("ZIPCOUNTYPART_", "postal_zip_county_part")):
        if text.startswith(prefix):
            return label
    return fallback


def _write_parts(cursor: duckdb.DuckDBPyConnection, site: Path, dataset: str,
                 columns: list[str], max_part_bytes: int, *, date_column: str = "date",
                 geo_id_column: str = "", geography_column: str = "", geography_type: str = "unknown",
                 variable_id_column: str = "", option_state: dict | None = None) -> tuple[list[dict], int, str | None, str | None]:
    if not 1024 <= max_part_bytes <= MAX_PART_BYTES:
        raise ValueError("Part limit must be between 1 KiB and 8 MiB.")
    prefix = b'{"columns":' + _encode(columns) + b',"rows":['
    suffix = b"]}"
    buffers: list[bytes] = []
    size = len(prefix) + len(suffix)
    parts: list[dict] = []
    count = 0
    min_date = max_date = None
    date_index = columns.index(date_column) if date_column in columns else None
    geo_index = columns.index(geo_id_column) if geo_id_column else None
    geography_index = columns.index(geography_column) if geography_column else None
    variable_index = columns.index(variable_id_column) if variable_id_column else None
    selector_indexes = {name: columns.index(name) for name in SELECTOR_COLUMNS if name in columns}
    state = option_state if option_state is not None else {}
    state.update({"places": set(), "geographies": set(), "selectors": {name: set() for name in selector_indexes}})
    part_values = {name: set() for name in selector_indexes}
    part_geos: set[str] = set()
    part_dates: list[str] = []
    current_variable: str | None = None

    def flush() -> None:
        nonlocal size
        if not buffers:
            return
        payload = prefix + b",".join(buffers) + suffix
        compressed = gzip.compress(payload, compresslevel=6, mtime=0)
        if len(compressed) > MAX_PART_BYTES:
            raise ValueError("Compressed static part exceeds the 8 MiB safety limit.")
        relative = f"data/{dataset}-{len(parts) + 1:04d}.json.gz"
        target = site / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(compressed)
        part = {"path": relative, "sha256": _sha256(target),
                      "payload_sha256": hashlib.sha256(payload).hexdigest(), "row_count": len(buffers),
                      "compressed_bytes": len(compressed), "uncompressed_bytes": len(payload),
                      "geo_ids": sorted(part_geos), "min_date": min(part_dates) if part_dates else None,
                      "max_date": max(part_dates) if part_dates else None,
                      "selector_values": {name: sorted(values) for name, values in part_values.items()}}
        if variable_index is not None:
            part["variable_ids"] = [current_variable]
        parts.append(part)
        buffers.clear()
        part_geos.clear()
        part_dates.clear()
        for values in part_values.values():
            values.clear()
        size = len(prefix) + len(suffix)

    while batch := cursor.fetchmany(1000):
        for row in batch:
            values = [_json_value(value) for value in row]
            if variable_index is not None:
                variable = str(values[variable_index])
                if current_variable is not None and variable != current_variable:
                    flush()
                current_variable = variable
            encoded = _encode(values)
            if len(prefix) + len(encoded) + len(suffix) > max_part_bytes:
                raise ValueError("One row exceeds the configured static part size.")
            if buffers and size + len(encoded) + 1 > max_part_bytes:
                flush()
            buffers.append(encoded)
            size += len(encoded) + (1 if len(buffers) > 1 else 0)
            count += 1
            geo_value = str(values[geo_index]) if geo_index is not None and values[geo_index] is not None else ""
            geography = str(values[geography_index]) if geography_index is not None and values[geography_index] is not None else _geography_label(geo_value, geography_type)
            if geography:
                state["geographies"].add(geography)
            if geo_value:
                state["places"].add((geo_value, geography))
                part_geos.add(geo_value)
            for name, index in selector_indexes.items():
                if values[index] is not None:
                    text = str(values[index])
                    state["selectors"][name].add(text)
                    part_values[name].add(text)
            if date_index is not None and values[date_index] is not None:
                current = str(values[date_index])[:10]
                min_date = current if min_date is None else min(min_date, current)
                max_date = current if max_date is None else max(max_date, current)
                part_dates.append(current)
    flush()
    return parts, count, min_date, max_date


def _write_provenance(connection: duckdb.DuckDBPyConnection, site: Path,
                      dataset: str, source_ids: list[str], project_config,
                      *, observation_query: tuple[str, list] | None = None) -> tuple[str, list[dict]]:
    """Record input-vintage inventory, including comparison/national inputs.

    Wide analytical panels do not carry one-to-one input-row lineage. This
    inventory therefore retains *all actual fact geographies* for each explicit
    dependency, rather than pretending a join reconstructs row-level lineage.
    """
    table = "analytics.fact_housing_observation"
    parameters: list = []
    if observation_query is not None:
        sql, parameters = observation_query
        table = f"({sql})"
    available = {row[0] for row in connection.execute(f"DESCRIBE SELECT * FROM {table}", parameters).fetchall()}
    required = {"source_id", "source_vintage", "retrieved_at", "source_filename", "checksum_sha256"}
    if not required <= available:
        raise ValueError(f"Fact provenance is incomplete: missing {sorted(required - available)}.")
    names = ["source_id", "source_vintage", "retrieved_at", "source_filename", "checksum_sha256"]
    names += [name for name in ("geo_id", "native_geo_id", "native_geography_level", "geography_label", "Location") if name in available]
    names += [name for name in ("provider", "provider_last_updated", "native_frequency", "final_frequency", "source_frequency", "source_geography", "parameter_geography", "transformation_id") if name in available]
    quoted = ", ".join('"' + name + '"' for name in names)
    placeholders = ",".join("?" for _ in source_ids)
    where = "" if observation_query is not None else f" WHERE source_id IN ({placeholders})"
    rows = connection.execute(
        f"SELECT DISTINCT {quoted} FROM {table}{where} ORDER BY {quoted}",
        parameters if observation_query is not None else source_ids,
    ).fetchall()
    present = {part for row in rows if row[0] for part in str(row[0]).split("|")}
    if missing := set(source_ids) - present:
        raise ValueError(f"Configured source dependencies have no fact provenance: {sorted(missing)}.")
    relative = f"metadata/{dataset}.provenance.csv"
    with (site / relative).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(names)
        writer.writerows(rows)
    sources = {source.source_id: {"source_id": source.source_id, "provider": source.provider,
               "dataset_name": source.dataset_name, "source_page_url": source.source_page_url,
               "license_or_use_notes": source.license_or_use_notes, "methodology_notes": source.methodology_notes}
               for source in project_config.sources}
    # Finance inputs are registered separately from the general fact sources.
    # Fill from actual archive metadata rather than guessing provider URLs.
    for registry in ("raw.version_a_file_manifest", "metadata.source_registry"):
        try:
            fields = {row[0] for row in connection.execute(f"DESCRIBE {registry}").fetchall()}
        except duckdb.CatalogException:
            continue
        wanted = [name for name in ("source_id", "provider", "dataset_name", "source_page_url", "license_or_use_notes") if name in fields]
        if "source_id" not in wanted:
            continue
        for row in connection.execute(f"SELECT DISTINCT {', '.join(_quote(name) for name in wanted)} FROM {registry}").fetchall():
            record = dict(zip(wanted, row))
            source_id = record["source_id"]
            if source_id not in source_ids:
                continue
            existing = sources.setdefault(source_id, {"source_id": source_id})
            for key, value in record.items():
                if value and not existing.get(key):
                    existing[key] = value
    if unknown := set(source_ids) - set(sources):
        raise ValueError(f"Missing source metadata for {sorted(unknown)}.")
    attribution = [sources[source_id] for source_id in source_ids]
    return relative, attribution


def build_static_browser(*, database: Path | None = None, output: Path | None = None,
                         config_path: Path | None = None, root: Path = ROOT,
                         max_part_bytes: int = MAX_PART_BYTES) -> Path:
    """Write a fresh standalone site below output/public_browser; never overwrite."""
    root = root.resolve()
    config_path = config_path or root / "config/static_browser.yaml"
    settings = _load_export_config(config_path)
    project_config = load_config(root)
    database = (database or root / project_config.pipeline["database_path"]).resolve()
    if not database.is_file():
        raise FileNotFoundError(f"Working database is not provisioned: {database}")
    built_at = datetime.now(timezone.utc)
    build_name = built_at.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    build = (output or root / "output/public_browser" / build_name).resolve()
    allowed = (root / "output/public_browser").resolve()
    if not build.is_relative_to(allowed) or build == allowed:
        raise ValueError(f"Build destination must be a new child of {allowed}.")
    build.mkdir(parents=True, exist_ok=False)
    site = build / "site"
    (site / "metadata").mkdir(parents=True)
    for filename in ("index.html", "app.js", "style.css"):
        source = root / "scripts/static_browser" / filename
        if not source.is_file():
            raise FileNotFoundError(f"Static browser asset is missing: {source}")
        shutil.copyfile(source, site / filename)
    manifest: dict[str, Any] = {
        "schema_version": 2, "built_at": built_at.isoformat(),
        "title": settings.get("title", "LA Housing Data Browser — public trial"),
        "description": settings.get("description", "Selected housing datasets, with existing values and source definitions."),
        "transformation_id": TRANSFORMATION_ID,
        "datasets": [], "exclusions": settings.get("exclusions", []),
    }
    all_sources: dict[str, dict] = {}
    logs = []
    with duckdb.connect(str(database), read_only=True) as connection:
        connection.execute("SET threads=1")
        connection.execute("SET TimeZone='UTC'")
        input_checksum = _sha256(database)
        catalog = {row["dataset"]: row for row in list_datasets().to_dict("records")}
        for entry in settings["datasets"]:
            dataset = entry["id"]
            kind = entry["kind"]
            sql, parameters, metadata = _selected_query(connection, entry)
            cursor = connection.execute(sql, parameters)
            columns = [item[0] for item in cursor.description]
            date_column = "" if kind == "records" else catalog[dataset]["date_column"]
            geo_column = next((name for name in ("geo_id", "native_geo_id", "postal_zip", "county_fips", "zcta", "state_fips", "geography_label") if name in columns), "")
            geography_column = next((name for name in ("geography_type", "geography_level", "native_geography_level") if name in columns), "")
            if date_column and date_column not in columns:
                raise ValueError(f"Dataset {dataset} lacks its registered date column {date_column}.")
            options: dict[str, Any] = {}
            parts, count, min_date, max_date = _write_parts(
                cursor, site, dataset, columns, max_part_bytes, date_column=date_column,
                geo_id_column=geo_column, geography_column=geography_column,
                geography_type=entry["geography_type"],
                variable_id_column="variable_id" if kind == "observations" else "", option_state=options,
            )
            if not count:
                raise ValueError(f"Dataset {dataset} has no observations to publish.")
            definitions_path = f"metadata/{dataset}.variables.csv"
            metadata = metadata.copy()
            metadata["delivery_transformation_id"] = TRANSFORMATION_ID
            metadata["delivery_note"] = "Public variable/source allowlist projection; long observations partitioned by variable ID; timezone instants serialized as full-precision UTC text. No aggregation, interpolation, frequency conversion, or numerical conversion. Original methods remain authoritative."
            export_catalog(metadata, site / definitions_path)
            provenance_path, sources = _write_provenance(
                connection, site, dataset, entry["provenance_source_ids"], project_config,
                observation_query=(sql, parameters) if kind in {"observations", "records"} else None,
            )
            all_sources.update({source["source_id"]: source for source in sources})
            # DuckDB dictionaries can contain nullable integer metadata (for example
            # an HDIS reporting year). Convert to object before representing absent
            # presentation metadata as an empty string; numeric columns stay numeric.
            metadata_records = metadata.astype(object).where(metadata.notna(), "").to_dict("records")
            variables = []
            for row in metadata_records if kind != "records" else []:
                variables.append({"variable_id": row["variable_id"], "table_column": row["table_column"],
                                  "label": row.get("display_name") or row["variable_id"],
                                  "unit": row.get("unit_simplified") or row.get("unit", ""),
                                  "category": variable_category(dataset, row).category_label,
                                  "definition": row.get("definition", ""), "geography": row.get("geography", ""),
                                  "geographies": sorted(_geography_scope(row.get("geography", ""))),
                                  "row_identifier_column": row.get("row_identifier_column", ""),
                                  "row_identifier_value": row.get("row_identifier_value", "")})
            measure_columns = {row["table_column"] for row in variables}
            fields = []
            metadata_paths = []
            if kind == "records":
                dictionary_key = "field_name" if "field_name" in metadata else "column"
                definitions = {str(row[dictionary_key]): row for row in metadata_records}
                types = dict((row[0], row[1]) for row in connection.execute(f"DESCRIBE {RECORD_DATASETS[dataset]['table']}").fetchall())
                fields = [{"name": name, "label": definitions.get(name, {}).get("label") or name,
                           "description": definitions.get(name, {}).get("description", ""), "data_type": types[name]} for name in columns]
                if dataset.startswith("hdis-"):
                    mapping_path = f"metadata/{dataset}.metric_mapping.csv"
                    mapping = connection.execute("SELECT * FROM metadata.homelessness_source_metric_mapping WHERE source_id = 'ca_hdis_system_performance'").fetchdf()
                    export_catalog(mapping, site / mapping_path)
                    metadata_paths.append({"path": mapping_path, "label": "HDIS metric mapping and reconciliation limits"})
                    if dataset == "hdis-pit-reconciliation":
                        native_path = f"metadata/{dataset}.native_dictionary.csv"
                        export_catalog(connection.execute("SELECT * FROM metadata.ca_hdis_system_performance_dictionary").fetchdf(), site / native_path)
                        metadata_paths.append({"path": native_path, "label": "HDIS provider-native dictionary"})
                        ids = [row[0] for row in connection.execute("SELECT DISTINCT variable_id FROM clean.ca_hdis_system_performance").fetchall()]
                        analytical_path = f"metadata/{dataset}.existing_variable_definitions.csv"
                        export_catalog(query_catalog(connection, variable_ids=ids), site / analytical_path)
                        metadata_paths.append({"path": analytical_path, "label": "Existing PIT variable definitions (HDIS reconciliation only)"})
            if entry.get("include_chart_series"):
                shutil.copyfile(root / CHART_SERIES_DICTIONARY_PATH, site / CHART_SERIES_DICTIONARY_PATH)
                metadata_paths.append({"path": CHART_SERIES_DICTIONARY_PATH, "label": "Chart availability definitions"})
            notes = ["Published catalog: approved analytical datasets; values are not live provider data.",
                     "Input provenance is a source-vintage inventory, including comparison counties and national inputs; it is not one-to-one row lineage.",
                     "Blank cells preserve missing or inapplicable values. Postal ZIP codes and Census ZCTAs remain distinct."]
            notes.extend(entry.get("notes", []))
            manifest["datasets"].append({
                "id": dataset, "kind": kind, "label": RECORD_DATASETS[dataset]["label"] if kind == "records" else DATASET_LABELS[dataset], "row_count": count,
                "columns": columns, "context_columns": [name for name in columns if name not in measure_columns] if kind != "records" else [name for name in columns if name in {"source_id", "source_vintage", "retrieved_at", "source_filename", "checksum_sha256", "source_url", "source_report_page_url", "source_publication_date", "data_vintage_basis", "geo_id", "native_geo_id", "geography_label", "geography_basis", "period_label", "period_basis", "quality_flag", "verification_note", "report_id", "extraction_status"}],
                "date_column": date_column, "geo_id_column": geo_column,
                "geography_column": geography_column, "geography_type": entry["geography_type"],
                "variable_id_column": "variable_id" if kind == "observations" else "",
                "value_column": "value" if kind == "observations" else "",
                "frequency_column": "final_frequency" if dataset == "main" else "source_frequency" if dataset == "version-a" else "frequency" if "frequency" in columns else "",
                "default_frequency": "" if dataset in {"main", "version-a"} or kind == "records" else _table_frequency(dataset),
                "geography_options": sorted(options["geographies"]) if geo_column or geography_column else [],
                "place_options": [{"value": value, "label": value, "geography": geography} for value, geography in sorted(options["places"])],
                "selectors": [{"column": name, "label": name.replace("_", " ").capitalize(), "values": sorted(values)}
                              for name, values in options["selectors"].items() if values],
                "min_date": min_date, "max_date": max_date, "variables": variables,
                "fields": fields, "metadata_paths": metadata_paths,
                "parts": parts, "definitions_path": definitions_path, "provenance_path": provenance_path,
                "source_ids": entry["provenance_source_ids"], "notes": notes,
                "excluded_variable_ids": entry.get("excluded_variable_ids", []),
            })
            if entry.get("include_chart_series"):
                published_dataset = manifest["datasets"][-1]
                published_dataset["chart_series"] = build_chart_series(
                    published_dataset, _published_row_batches(site, published_dataset),
                )
            logs.append({"transformation_id": TRANSFORMATION_ID, "dataset": dataset,
                         "input_table": RECORD_DATASETS[dataset]["table"] if kind == "records" else str(metadata.iloc[0]["table_name"]), "output_rows": count,
                         "input_database_checksum_sha256": input_checksum,
                         "definitions_checksum_sha256": _sha256(site / definitions_path),
                         "provenance_checksum_sha256": _sha256(site / provenance_path),
                         "executed_at": built_at.isoformat(),
                         "description": "Allowlisted public projection; long observations partitioned by variable ID; timezone instants retained as full-precision UTC text; gzip JSON and CSV definitions; no aggregation, interpolation, geography substitution, or numerical conversion." + (" Chart availability groups applicable unchanged rows by measure, place, geography, row type and regime keys; counts finite JSON numbers and their observed date bounds, retaining all-null groups." if entry.get("include_chart_series") else ""),
                         "code_module": "src.reporting.static_browser"})
    (site / "sources.json").write_bytes(_encode({"sources": list(all_sources.values())}))
    manifest["sources_path"] = "sources.json"
    with (site / "transformation_log.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(logs[0]))
        writer.writeheader()
        writer.writerows(logs)
    inventory = [{"path": str(path.relative_to(site)).replace("\\", "/"),
                  "sha256": _sha256(path), "bytes": path.stat().st_size}
                 for path in sorted(site.rglob("*")) if path.is_file()]
    manifest["files"] = inventory
    (site / "manifest.json").write_bytes(_encode(manifest))
    all_files = [path for path in site.rglob("*") if path.is_file()]
    if len(all_files) > 1000:
        raise ValueError("Static package exceeds the 1,000-file dashboard upload budget.")
    if oversized := [path.name for path in all_files if path.stat().st_size > 25 * 1024 * 1024]:
        raise ValueError(f"Static package exceeds the 25 MiB asset budget: {oversized}")
    (build / "build_report.json").write_bytes(_encode({
        "built_at": built_at.isoformat(), "site": str(site),
        "manifest_sha256": _sha256(site / "manifest.json"),
        "configuration_sha256": _sha256(config_path),
        "database_sha256": input_checksum,
        "total_bytes": sum(path.stat().st_size for path in site.rglob("*") if path.is_file()),
        "datasets": [{"id": entry["id"], "row_count": entry["row_count"]} for entry in manifest["datasets"]],
    }))
    return site


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--output", type=Path, help="New build directory below output/public_browser; contains site/.")
    parser.add_argument("--config", type=Path, default=ROOT / "config/static_browser.yaml")
    args = parser.parse_args(argv)
    site = build_static_browser(database=args.database, output=args.output, config_path=args.config)
    report = json.loads((site.parent / "build_report.json").read_text(encoding="utf-8"))
    print(json.dumps(report, indent=2))
    print(f"Static browser ready: {site}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
