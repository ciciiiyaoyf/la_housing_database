"""Nine explicitly authorized macro imputations, separate from observed facts.

Only October 2025 county unemployment and LA metro CPI may be estimated. The
original canonical values remain NULL. Every forecast overlay is derived from
the persisted DuckDB layer and checked against its observed anchor values.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

import duckdb
import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / "config/forecasting_interpolation.json"
METHOD = "october_2025_macro_linear_v1"
TABLE = "analytics.forecast_input_imputations"
COUNTIES = ("06001", "06037", "06059", "06065", "06067", "06071", "06073", "06085")
PAIRS = [("COUNTY_" + county, "unemployment_rate") for county in COUNTIES] + [
    ("METRO_31080", "cpi_u_all_items_la_nsa")]
PROVENANCE = ("source_id", "source_vintage", "retrieved_at", "source_filename", "checksum_sha256", "archive_path")
BOOKKEEPING = {"prepared_at_utc", "layer_fingerprint", "fact_count_before", "fact_hash_before", "fact_count_after", "fact_hash_after"}
AUDIT_COLUMNS = ["model_geo_id", "alias", "source_geo_id", "month", "original_value", "used_value",
                 "scenario", "method", "left_month", "right_month", "left_value", "right_value", "layer_fingerprint"]


def read_config(config=None):
    if config is None:
        config = DEFAULT_CONFIG
    cfg = dict(config) if isinstance(config, dict) else json.loads(Path(config).read_text(encoding="utf-8"))
    fixed = {"method_id": METHOD, "missing_month": "2025-10", "left_month": "2025-09", "right_month": "2025-11",
             "left_weight": .5, "right_weight": .5, "table": TABLE, "cpi_geography": "METRO_31080",
             "as_of": "2026-12-10", "lag": 3, "prior_lambda": .2, "common_holdback": 6,
             "training_floor": "2015-01", "horizons": [3, 6, 12], "example_target": "2027-03"}
    if any(cfg.get(key) != value for key, value in fixed.items()) or sorted(cfg.get("unemployment_counties", [])) != list(COUNTIES):
        raise ValueError("Interpolation configuration changes the authorized dated model or nine-cell scope")
    return cfg


def _scalar(value):
    if pd.isna(value):
        return None
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _fingerprint(frame):
    rows = []
    for row in frame.sort_values(["geo_id", "variable_id"]).to_dict("records"):
        rows.append({key: _scalar(value) for key, value in row.items() if key not in BOOKKEEPING})
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _fact_identity(connection):
    count, digest = connection.execute("SELECT count(*), bit_xor(hash(f)) FROM analytics.fact_housing_observation f").fetchone()
    return int(count), str(digest)


def _source_rows(connection):
    geographies = [pair[0] for pair in PAIRS]
    result = connection.execute("""
        SELECT f.*, fm.relative_path AS archive_path
        FROM analytics.fact_housing_observation f LEFT JOIN raw.file_manifest fm
          ON (f.source_id,f.source_vintage,f.retrieved_at,f.source_filename,f.checksum_sha256)
           = (fm.source_id,fm.data_vintage,fm.retrieved_at,fm.source_filename,fm.checksum_sha256)
        WHERE f.geo_id IN (SELECT unnest(?))
          AND f.variable_id IN ('unemployment_rate','cpi_u_all_items_la_nsa')
          AND f.observation_date IN (DATE '2025-09-30', DATE '2025-10-31', DATE '2025-11-30')
    """, [geographies]).df()
    result = result[[tuple(pair) in PAIRS for pair in result[["geo_id", "variable_id"]].to_numpy()]].copy()
    if result.duplicated(["geo_id", "variable_id", "observation_date"]).any():
        raise ValueError("Duplicate source cell or ambiguous source-manifest join")
    if len(result) != 27:
        raise ValueError("Expected exactly 27 canonical target/anchor rows for the nine imputations")
    for field in PROVENANCE:
        if result[field].isna().any() or result[field].astype(str).str.strip().eq("").any():
            raise ValueError("Missing source provenance: " + field)
    if not result.checksum_sha256.str.fullmatch(r"[a-fA-F0-9]{64}", na=False).all():
        raise ValueError("Invalid source checksum")
    if result.is_imputed.fillna(True).any() or result.is_interpolated.fillna(True).any():
        raise ValueError("Original inputs must be classified as observed, never prefilled")
    return result


def _build_expected(connection, cfg):
    facts = _source_rows(connection)
    rows = []
    for geography, variable in PAIRS:
        source = facts[(facts.geo_id == geography) & (facts.variable_id == variable)].set_index("observation_date")
        left, original, right = (source.loc[pd.Timestamp(date)] for date in ("2025-09-30", "2025-10-31", "2025-11-30"))
        if pd.notna(original.value):
            raise ValueError(f"Official target now nonmissing for {geography}/{variable}; retire the interpolation layer")
        if not np.isfinite([left.value, right.value]).all():
            raise ValueError(f"Missing/nonfinite observed interpolation anchor for {geography}/{variable}")
        if variable == "unemployment_rate" and not all(0 <= float(value) <= 100 for value in [left.value, right.value]):
            raise ValueError("Unemployment anchor outside 0-100 percent")
        if variable == "cpi_u_all_items_la_nsa" and min(left.value, right.value) <= 0:
            raise ValueError("Nonpositive CPI anchor")
        row = dict(geo_id=geography, variable_id=variable, observation_date=pd.Timestamp("2025-10-31"),
                   month="2025-10", original_value=np.nan, imputed_value=(float(left.value) + float(right.value))/2,
                   left_month="2025-09", right_month="2025-11", left_value=float(left.value), right_value=float(right.value),
                   left_weight=.5, right_weight=.5, method=METHOD, is_imputed=True, is_interpolated=True,
                   value_status="constructed_estimate_not_provider_observation",
                   transformation_order="linear interpolation of levels before any growth/log transformation",
                   real_time_release_availability_verified=False)
        for label, fact in [("original", original), ("left", left), ("right", right)]:
            for field in PROVENANCE:
                row[f"{label}_{field}"] = str(fact[field])
        rows.append(row)
    return pd.DataFrame(rows)


def _check_layer(frame):
    if len(frame) != 9 or set(map(tuple, frame[["geo_id", "variable_id"]].to_numpy())) != set(PAIRS):
        raise ValueError("Interpolation layer is not the authorized nine-cell set")
    if frame.duplicated(["geo_id", "variable_id", "month"]).any():
        raise ValueError("Duplicate interpolation cell")
    if not (frame.month.eq("2025-10") & frame.left_month.eq("2025-09") & frame.right_month.eq("2025-11") & frame.method.eq(METHOD)).all():
        raise ValueError("Unexpected interpolation period or method")
    if not frame.original_value.isna().all() or not frame.is_imputed.eq(True).all() or not frame.is_interpolated.eq(True).all():
        raise ValueError("Interpolation flags or original missingness changed")
    if not frame.left_weight.eq(.5).all() or not frame.right_weight.eq(.5).all():
        raise ValueError("Unauthorized interpolation weights")
    if not np.isfinite(frame[["left_value", "right_value", "imputed_value"]].to_numpy(float)).all():
        raise ValueError("Nonfinite interpolation value")
    if not np.allclose(frame.imputed_value, (frame.left_value + frame.right_value)/2, rtol=1e-13, atol=1e-12):
        raise ValueError("Stored interpolation differs from the level midpoint")
    digest = _fingerprint(frame)
    if not frame.layer_fingerprint.eq(digest).all():
        raise ValueError("Interpolation layer fingerprint changed")
    return digest


def _attach_context(connection, frame):
    # Geography metadata is consulted only to authorize the existing explicit
    # LA-shared macro controls; it never supplies or fills target observations.
    zips = connection.execute("SELECT DISTINCT postal_zip FROM metadata.geography WHERE county_fips='06037' AND postal_zip IS NOT NULL").fetchall()
    frame.attrs["la_zip_ids"] = {"ZIP_" + str(row[0]) for row in zips}
    frame.attrs["validated_against_live_duckdb"] = True
    return frame


def prepare_layer(database, output, config=None, project_root=None):
    """Atomically persist the isolated layer; assert canonical facts unchanged.

    This is the only write entry point. It never refreshes sources, updates
    canonical observations, or edits an archived provider file.
    """
    cfg = read_config(config)
    output = Path(output)
    if project_root is not None:
        cfg["output_directory"] = output.relative_to(project_root).as_posix()
    output.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(database)) as connection:
        connection.execute("BEGIN TRANSACTION")
        try:
            before_count, before_hash = _fact_identity(connection)
            layer = _build_expected(connection, cfg)
            layer["layer_fingerprint"] = _fingerprint(layer)
            layer["prepared_at_utc"] = datetime.now(timezone.utc).isoformat()
            layer["fact_count_before"], layer["fact_hash_before"] = before_count, before_hash
            layer["fact_count_after"], layer["fact_hash_after"] = before_count, before_hash
            _check_layer(layer)
            connection.register("authorized_interpolation_frame", layer)
            connection.execute(f"CREATE OR REPLACE TABLE {TABLE} AS SELECT * FROM authorized_interpolation_frame")
            after_count, after_hash = _fact_identity(connection)
            if (before_count, before_hash) != (after_count, after_hash):
                raise ValueError("Canonical observation facts changed during interpolation preparation")
            _attach_context(connection, layer)
            connection.execute("COMMIT")
        except Exception:
            connection.execute("ROLLBACK")
            raise
    layer.to_csv(output / "interpolated_input_values.csv", index=False)
    log = layer.copy()
    log["transformation_id"] = METHOD
    log["formula"] = "0.5 * observed September level + 0.5 * observed November level"
    log.to_csv(output / "interpolation_transformation_log.csv", index=False)
    pd.DataFrame([
        dict(field="imputed_value", definition="Constructed October 2025 level midpoint; never an official observation", unit="source variable's unit"),
        dict(field="original_value", definition="Original canonical source value, which must remain NULL", unit="source variable's unit"),
        dict(field="is_imputed/is_interpolated", definition="Both true for all nine derived cells", unit="boolean"),
        dict(field="left_*/right_*", definition="Observed September/November levels and exact source-vintage lineage", unit="mixed metadata"),
        dict(field="layer_fingerprint", definition="SHA256 of the complete deterministic layer values, flags and provenance", unit="SHA256"),
        dict(field="real_time_release_availability_verified", definition="False: anchor-month gating is not reconstruction of historical publication availability", unit="boolean"),
    ]).to_csv(output / "interpolation_variable_dictionary.csv", index=False)
    manifest = dict(method=METHOD, table=TABLE, cells=len(layer), layer_fingerprint=layer.layer_fingerprint.iloc[0],
                    canonical_fact_count_before=before_count, canonical_fact_count_after=after_count,
                    canonical_fact_hash_before=before_hash, canonical_fact_hash_after=after_hash,
                    canonical_facts_unchanged=True, original_archives_edited=False, configuration=cfg)
    (output / "interpolation_layer_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return layer


def load_layer(database, config=None):
    """Read the persisted layer and reject stale values or changed lineage."""
    cfg = read_config(config)
    with duckdb.connect(str(database), read_only=True) as connection:
        layer = connection.execute(f"SELECT * FROM {TABLE} ORDER BY geo_id,variable_id").df()
        digest = _check_layer(layer)
        expected = _build_expected(connection, cfg)
        if digest != _fingerprint(expected):
            raise ValueError("Interpolation layer is stale relative to live anchor/target values or provenance; rebuild it")
        return _attach_context(connection, layer)


def validate_existing_layer(database, config=None):
    """Optional structural QA: absence is allowed; a stale/present layer fails."""
    with duckdb.connect(str(database), read_only=True) as connection:
        present = connection.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='analytics' AND table_name='forecast_input_imputations'").fetchone()[0]
    if not present:
        return {"present": False, "status": "not_prepared", "cells": 0}
    layer = load_layer(database, config)
    return {"present": True, "status": "valid_current_derived_layer", "cells": len(layer), "layer_fingerprint": layer.layer_fingerprint.iloc[0]}


def overlay_panel(panel, geo_id, alias_map, origin, layer, *, scenario="linear"):
    """Return a copied panel and exact cell audit; never silently fill another gap.

    ``left_anchor`` and ``right_anchor`` are labeled sensitivity scenarios only.
    The DuckDB layer always stores the authorized linear midpoint. A historical
    origin before November 2025 cannot use that month's anchor.
    """
    if scenario not in {"linear", "left_anchor", "right_anchor"}:
        raise ValueError("Unknown interpolation sensitivity scenario")
    _check_layer(layer)
    if not layer.attrs.get("validated_against_live_duckdb"):
        raise ValueError("Load the interpolation layer from live DuckDB before use")
    if not isinstance(panel.index, pd.PeriodIndex) or panel.index.freqstr != "M" or panel.index.duplicated().any():
        raise ValueError("Model panel requires a unique monthly PeriodIndex")
    copied = panel.copy(deep=True)
    target, right_period = pd.Period("2025-10", "M"), pd.Period("2025-11", "M")
    if pd.Period(origin, "M") < right_period or target not in copied.index:
        return copied, pd.DataFrame(columns=AUDIT_COLUMNS)
    is_zip = bool(re.fullmatch(r"ZIP_\d{5}", str(geo_id)))
    if is_zip and geo_id not in layer.attrs.get("la_zip_ids", set()):
        raise ValueError("Unapproved ZIP geography for LA-shared macro interpolation")
    audits = []
    for alias, variable in alias_map.items():
        if alias not in copied.columns:
            continue
        if variable == "unemployment_rate" and alias in {"u", "cu"}:
            source_geo = "COUNTY_06037" if is_zip else geo_id
        elif variable == "cpi_u_all_items_la_nsa" and alias == "c" and (is_zip or geo_id == "COUNTY_06037"):
            source_geo = "METRO_31080"
        else:
            continue
        matched = layer[(layer.geo_id == source_geo) & (layer.variable_id == variable)]
        if matched.empty:
            continue
        row = matched.iloc[0]
        if pd.notna(copied.at[target, alias]):
            raise ValueError(f"Refusing to overwrite a nonmissing model input: {geo_id}/{alias}/{target}")
        for month, value in [(row.left_month, row.left_value), (row.right_month, row.right_value)]:
            period = pd.Period(month, "M")
            if period not in copied.index or not np.isclose(copied.at[period, alias], value, rtol=1e-12, atol=1e-10):
                raise ValueError(f"Model-panel anchor disagrees with validated live layer: {geo_id}/{alias}/{month}")
        value = row.imputed_value if scenario == "linear" else row.left_value if scenario == "left_anchor" else row.right_value
        copied.at[target, alias] = value
        audit = row.to_dict()
        audit.update(model_geo_id=geo_id, alias=alias, source_geo_id=source_geo, used_value=float(value), scenario=scenario,
                     sensitivity_only=scenario != "linear", origin=str(pd.Period(origin, "M")),
                     assumption="Smooth level interpolation; no seasonal/shutdown adjustment; imputation uncertainty excluded from conditional intervals")
        audits.append(audit)
    return copied, pd.DataFrame(audits) if audits else pd.DataFrame(columns=AUDIT_COLUMNS)
