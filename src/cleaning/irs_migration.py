"""IRS SOI county migration cleaners."""

from __future__ import annotations

from math import isfinite
from pathlib import Path

import pandas as pd

from src.cleaning.common import finalize, metadata_fields

LA_COUNTY_FIPS = ("06", "037")
SOURCE_ID = "irs_soi_county_migration"
FILE_FIELDS = (
    "source_id", "source_vintage", "retrieved_at", "source_filename",
    "checksum_sha256", "provider_last_updated",
)
TOTAL_MIGRATION_COUNTERPART = ("96", "000")
IRS_ENHANCED_MATCHING_BREAK_PERIOD = "2022-2023"
IRS_ENHANCED_MATCHING_BREAK_FLAG = (
    "provider_methodology_break_2022_2023_enhanced_matching_new_series"
)

VARIABLES = {
    "in_returns": ("irs_soi_in_migration_returns", "tax_returns"),
    "out_returns": ("irs_soi_out_migration_returns", "tax_returns"),
    "net_returns": ("irs_soi_net_migration_returns", "tax_returns"),
    "in_exemptions": ("irs_soi_in_migration_exemptions", "exemptions"),
    "out_exemptions": ("irs_soi_out_migration_exemptions", "exemptions"),
    "net_exemptions": ("irs_soi_net_migration_exemptions", "exemptions"),
    "in_agi": ("irs_soi_in_migration_agi", "thousands_of_current_dollars"),
    "out_agi": ("irs_soi_out_migration_agi", "thousands_of_current_dollars"),
    "net_agi": ("irs_soi_net_migration_agi", "thousands_of_current_dollars"),
}


def _zfill3(series: pd.Series) -> pd.Series:
    return series.astype(str).str.strip().str.replace(r"\.0$", "", regex=True).str.zfill(3)


def _zfill2(series: pd.Series) -> pd.Series:
    return series.astype(str).str.strip().str.replace(r"\.0$", "", regex=True).str.zfill(2)


def _quality_flag(period: str) -> str:
    flags = [f"filing_year_pair_{period}"]
    if period == IRS_ENHANCED_MATCHING_BREAK_PERIOD:
        flags.append(IRS_ENHANCED_MATCHING_BREAK_FLAG)
    return ";".join(flags)


def _net_flag(period: str, inflow: dict, outflow: dict) -> str:
    return (
        f"{_quality_flag(period)};net_inflow_file={inflow['source_filename']}"
        f";net_outflow_file={outflow['source_filename']}"
    )


def _later_input(inflow: dict, outflow: dict) -> dict:
    """Use the last input's real identity for the single-file manifest join."""
    return max(
        (inflow, outflow),
        key=lambda item: pd.to_datetime(item["retrieved_at"], utc=True, errors="raise"),
    )


def _standardize_columns(frame: pd.DataFrame) -> pd.DataFrame:
    normalized = {
        column: column.strip().lower().replace("\ufeff", "")
        for column in frame.columns
    }
    frame = frame.rename(columns=normalized).copy()
    rename_map = {
        "state_code_dest": "dest_statefips",
        "county_code_dest": "dest_countyfips",
        "state_code_origin": "origin_statefips",
        "county_code_origin": "origin_countyfips",
        "return_num": "n1",
        "exmpt_num": "n2",
        "aggr_agi": "agi",
        "y2_statefips": "dest_statefips",
        "y2_countyfips": "dest_countyfips",
        "y1_statefips": "origin_statefips",
        "y1_countyfips": "origin_countyfips",
    }
    return frame.rename(columns={key: value for key, value in rename_map.items() if key in frame})


def _extract_total_row(path: Path, record: dict[str, str]) -> dict[str, object]:
    direction = record.get("migration_direction")
    if direction not in {"inflow", "outflow"}:
        raise ValueError(f"IRS migration raw record missing direction: {path.name}")
    # Current official CSVs use UTF-8 with a BOM; older vintages can contain
    # Latin-1 county names. Decode without altering the immutable archive.
    try:
        source = pd.read_csv(path, dtype=str, encoding="utf-8-sig")
    except UnicodeDecodeError:
        source = pd.read_csv(path, dtype=str, encoding="latin1")
    source = _standardize_columns(source)
    required = {
        "dest_statefips",
        "dest_countyfips",
        "origin_statefips",
        "origin_countyfips",
        "n1",
        "n2",
        "agi",
    }
    missing = required - set(source.columns)
    if missing:
        raise ValueError(f"IRS migration schema change in {path.name}: {sorted(missing)}")
    source["dest_statefips"] = _zfill2(source["dest_statefips"])
    source["origin_statefips"] = _zfill2(source["origin_statefips"])
    source["dest_countyfips"] = _zfill3(source["dest_countyfips"])
    source["origin_countyfips"] = _zfill3(source["origin_countyfips"])
    if direction == "inflow":
        mask = (
            source["dest_statefips"].eq(LA_COUNTY_FIPS[0])
            & source["dest_countyfips"].eq(LA_COUNTY_FIPS[1])
            & source["origin_statefips"].eq(TOTAL_MIGRATION_COUNTERPART[0])
            & source["origin_countyfips"].eq(TOTAL_MIGRATION_COUNTERPART[1])
        )
    else:
        mask = (
            source["origin_statefips"].eq(LA_COUNTY_FIPS[0])
            & source["origin_countyfips"].eq(LA_COUNTY_FIPS[1])
            & source["dest_statefips"].eq(TOTAL_MIGRATION_COUNTERPART[0])
            & source["dest_countyfips"].eq(TOTAL_MIGRATION_COUNTERPART[1])
        )
    match = source.loc[mask].copy()
    if len(match) != 1:
        raise ValueError(
            f"Expected one LA County total {direction} row in {path.name}; found {len(match)}"
        )
    row = match.iloc[0]
    period = str(record["archive_period"])
    end_year = int(period.split("-")[1])
    if period != f"{end_year - 1}-{end_year}":
        raise ValueError(f"Invalid IRS filing-year pair {period}")
    totals = {
        "returns": pd.to_numeric(row["n1"], errors="coerce"),
        "exemptions": pd.to_numeric(row["n2"], errors="coerce"),
        "agi": pd.to_numeric(row["agi"], errors="coerce"),
    }
    if not all(isfinite(value) for value in totals.values()):
        raise ValueError(f"Missing or nonnumeric IRS LA County {direction} total in {path.name}")
    return {
        "archive_period": period,
        "year": end_year,
        "direction": direction,
        **totals,
        "record": record,
    }


def clean_irs_soi_county_migration(
    archive_files: list[tuple[Path, dict[str, str]]],
    source_id: str,
    output_path: Path,
    coverage_path: Path,
) -> pd.DataFrame:
    rows = [_extract_total_row(path, record) for path, record in archive_files]
    source = pd.DataFrame(rows)
    if source.empty:
        raise ValueError(f"No IRS SOI migration archives available for {source_id}")
    if source.duplicated(["archive_period", "direction"]).any():
        raise ValueError("Ambiguous IRS archives for the same filing-year pair and direction")
    coverage_path.parent.mkdir(parents=True, exist_ok=True)
    wide = source.pivot(
        index=["archive_period", "year"],
        columns="direction",
        values=["returns", "exemptions", "agi"],
    )
    wide.columns = [f"{direction}_{measure}" for measure, direction in wide.columns]
    wide = wide.reset_index()
    required = {
        "inflow_returns",
        "outflow_returns",
        "inflow_exemptions",
        "outflow_exemptions",
        "inflow_agi",
        "outflow_agi",
    }
    missing_periods = []
    for _, row in wide.iterrows():
        missing = [column for column in required if pd.isna(row.get(column))]
        if missing:
            missing_periods.append(
                {
                    "archive_period": row["archive_period"],
                    "missing_columns": "|".join(missing),
                }
            )
    if missing_periods:
        pd.DataFrame(missing_periods).to_csv(coverage_path, index=False)
        raise ValueError(
            "IRS SOI migration cleaner requires both inflow and outflow files "
            f"for every period; missing periods written to {coverage_path}"
        )
    wide["net_returns"] = wide["inflow_returns"] - wide["outflow_returns"]
    wide["net_exemptions"] = wide["inflow_exemptions"] - wide["outflow_exemptions"]
    wide["net_agi"] = wide["inflow_agi"] - wide["outflow_agi"]
    wide[
        [
            "archive_period",
            "year",
            "inflow_returns",
            "outflow_returns",
            "net_returns",
            "inflow_exemptions",
            "outflow_exemptions",
            "net_exemptions",
            "inflow_agi",
            "outflow_agi",
            "net_agi",
        ]
    ].to_csv(coverage_path, index=False)
    by_period = {
        (record["archive_period"], record["migration_direction"]): record
        for _, record in archive_files
    }
    long_rows: list[dict[str, object]] = []
    for _, row in wide.iterrows():
        year = int(row["year"])
        period = str(row["archive_period"])
        inflow = by_period[period, "inflow"]
        outflow = by_period[period, "outflow"]
        if inflow.get("irs_batch_id") != outflow.get("irs_batch_id"):
            raise ValueError(f"IRS migration directions from different batches for {period}")
        metadata = {
            "in": metadata_fields(inflow),
            "out": metadata_fields(outflow),
            "net": metadata_fields(_later_input(inflow, outflow)),
        }
        observation_date = pd.Timestamp(year=year, month=12, day=31)
        period_start = pd.Timestamp(year=year - 1, month=1, day=1)
        base = {
            "observation_date": observation_date,
            "source_observation_date": observation_date,
            "period_start": period_start,
            "period_end": observation_date,
            "geo_id": "COUNTY_06037",
            "state_fips": "06",
            "county_fips": "06037",
            "provider": "Internal Revenue Service",
            "native_frequency": "annual",
            "final_frequency": "annual",
            "transformation_id": "irs_soi_county_migration_net_v2",
            "is_imputed": False,
            "is_interpolated": False,
            "is_seasonally_adjusted": False,
        }
        values = {
            "in_returns": row["inflow_returns"],
            "out_returns": row["outflow_returns"],
            "net_returns": row["net_returns"],
            "in_exemptions": row["inflow_exemptions"],
            "out_exemptions": row["outflow_exemptions"],
            "net_exemptions": row["net_exemptions"],
            "in_agi": row["inflow_agi"],
            "out_agi": row["outflow_agi"],
            "net_agi": row["net_agi"],
        }
        for key, value in values.items():
            variable_id, unit = VARIABLES[key]
            role = key.split("_", 1)[0]
            long_rows.append(
                {
                    **base,
                    **metadata[role],
                    "quality_flag": (
                        _net_flag(period, inflow, outflow) if role == "net" else _quality_flag(period)
                    ),
                    "variable_id": variable_id,
                    "value": value,
                    "reported_value": value,
                    "unit": unit,
                }
            )
    return finalize(pd.DataFrame(long_rows), output_path)


def irs_migration_lineage(fact: pd.DataFrame) -> pd.DataFrame:
    """Materialize the two signed file inputs to each IRS net observation."""
    fields = [
        "geo_id", "observation_date", "variable_id", "archive_period", "migration_direction",
        "input_variable_id", "input_value", "coefficient", *FILE_FIELDS,
    ]
    rows = []
    irs = fact.loc[fact["source_id"].eq(SOURCE_ID)]
    expected = {variable for variable, _ in VARIABLES.values()}
    for (geo, date), group in irs.groupby(["geo_id", "observation_date"], dropna=False):
        period = f"{date.year - 1}-{date.year}"
        if len(group) != len(expected) or set(group["variable_id"]) != expected:
            raise ValueError(f"IRS migration requires all nine unique variables for {geo}, {period}")
        values = group.set_index("variable_id").to_dict("index")
        for measure in ("returns", "exemptions", "agi"):
            net_id = VARIABLES[f"net_{measure}"][0]
            net = values[net_id]
            inflow = values[VARIABLES[f"in_{measure}"][0]]
            outflow = values[VARIABLES[f"out_{measure}"][0]]
            if (
                inflow["source_filename"] == outflow["source_filename"]
                or net["quality_flag"] != _net_flag(period, inflow, outflow)
                or net["value"] != inflow["value"] - outflow["value"]
            ):
                raise ValueError(f"Invalid IRS migration inputs for {net_id}, {period}")
            anchor = _later_input(inflow, outflow)
            for field in FILE_FIELDS:
                if pd.isna(net[field]) and pd.isna(anchor[field]):
                    continue
                if str(net[field]) != str(anchor[field]):
                    raise ValueError(f"Invalid IRS net {field} for {net_id}, {period}")
            for role, direction, coefficient, source in (
                ("in", "inflow", 1, inflow), ("out", "outflow", -1, outflow),
            ):
                rows.append({
                    "geo_id": geo, "observation_date": date, "variable_id": net_id,
                    "archive_period": period, "migration_direction": direction,
                    "input_variable_id": VARIABLES[f"{role}_{measure}"][0],
                    "input_value": source["value"], "coefficient": coefficient,
                    **{field: source[field] for field in FILE_FIELDS},
                })
    return pd.DataFrame(rows, columns=fields).astype({
        "provider_last_updated": "string", "input_value": "float64", "coefficient": "int8",
    })
