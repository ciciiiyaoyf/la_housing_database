"""Preserve California HDIS records and map only existing native CoC PIT IDs."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from zipfile import ZipFile

import pandas as pd

from src.cleaning.common import finalize, metadata_fields
from src.common.io import sha256_file

SOURCE_ID = "ca_hdis_system_performance"
DATA_RESOURCE_ID = "e02178d9-1d34-4798-9979-f50af9f1742e"
DICTIONARY_RESOURCE_ID = "fd4ff7c8-a54a-4af2-9a13-03a8fdcc9b22"
ARCHIVE_FORMAT = "ca_hdis_ckan_snapshot_v1"
PERIODS = tuple(f"Jan {year} - Dec {year}" for year in range(2020, 2026))
METRICS = frozenset({"M1a", "M1b", "M2", "M3", "M4", "M5", "M6", "PIT Count"})
VARIABLES = {
    "PIT Count": "hud_pit_overall_homeless_annual",
    "M1b": "hud_pit_unsheltered_homeless_annual",
}
# IDs actually published in this resource. New geography/schema requires review.
COC_IDS = frozenset(
    f"CA-{number}" for number in (
        *range(500, 528), 529, 530, 531, 600, 601, 602, 603, 604,
        606, 607, 608, 609, 611, 612, 613, 614,
    )
)
_LOCATION = re.compile(r"^(CA-\d{3}) .+ CoC$")


def _result(payload: dict, resource_id: str) -> dict:
    if payload.get("success") is not True or not isinstance(payload.get("result"), dict):
        raise ValueError("HDIS CKAN response did not report success")
    result = payload["result"]
    records = result.get("records")
    if result.get("resource_id") != resource_id:
        raise ValueError("HDIS response resource_id does not match the published resource")
    if not isinstance(records, list) or not records:
        raise ValueError("HDIS response contains no records")
    if result.get("total_was_estimated") is not False or result.get("total") != len(records):
        raise ValueError("HDIS response is incomplete or its total is estimated")
    fields = result.get("fields", [])
    names = [field.get("id") for field in fields]
    if len(names) != len(set(names)):
        raise ValueError("HDIS response contains duplicate field names")
    if any(set(row) != set(names) for row in records):
        raise ValueError("HDIS records differ from their declared field schema")
    if len({row.get("_id") for row in records}) != len(records):
        raise ValueError("HDIS response contains duplicate record IDs")
    return result


def _geography(location: str) -> tuple[str, str]:
    if location == "California":
        return "state", "06"
    if location == "Los Angeles County":
        return "county", "06037"
    match = _LOCATION.fullmatch(location)
    if match and match[1] in COC_IDS:
        return "coc", f"COC_{match[1]}"
    raise ValueError(f"HDIS contains an unsupported geography: {location!r}")


def validate_payloads(data: dict, dictionary: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fail closed on structural drift; keep all provider values as text."""
    result = _result(data, DATA_RESOURCE_ID)
    expected = {"_id", "Location", "Metric", *PERIODS}
    if {field["id"] for field in result["fields"]} != expected:
        raise ValueError("HDIS data has missing periods or an unsupported field schema")
    if any(field.get("type") != ("int" if field["id"] == "_id" else "text")
           for field in result["fields"]):
        raise ValueError("HDIS data field types differ from the published text schema")
    frame = pd.DataFrame(result["records"])
    if frame[["Location", "Metric"]].isna().any().any():
        raise ValueError("HDIS has missing geography or metric labels")
    if frame.duplicated(["Location", "Metric"]).any():
        raise ValueError("HDIS contains duplicate location/metric rows")
    native_keys = frame["Location"].map(_geography).map(lambda item: item[1])
    if pd.DataFrame({"geography": native_keys, "metric": frame["Metric"]}).duplicated().any():
        raise ValueError("HDIS contains duplicate native geography/metric identifiers")
    for location, group in frame.groupby("Location"):
        _geography(location)
        if set(group["Metric"]) != METRICS:
            raise ValueError(f"HDIS has missing or unsupported metrics for {location!r}")
    for row in result["records"]:
        for period in PERIODS:
            value = row[period]
            if not isinstance(value, str):
                raise ValueError("HDIS reported values must retain the provider text type")
            if value == "N/A":
                continue
            try:
                numeric = float(value)
            except ValueError as exc:
                raise ValueError(f"HDIS has unsupported missing/suppression token {value!r}") from exc
            if not math.isfinite(numeric) or numeric < 0:
                raise ValueError(f"HDIS contains invalid numeric value {value!r}")
            if row["Metric"] != "M5" and not numeric.is_integer():
                raise ValueError("HDIS count/day values must be integers in the published schema")
            if row["Metric"] == "M5" and numeric > 1:
                raise ValueError("HDIS M5 fraction scale changed; preserve and review the source")
    for metric in VARIABLES:
        values_2021 = frame.loc[frame["Metric"].eq(metric), PERIODS[1]]
        if not values_2021.eq("N/A").all():
            raise ValueError("HDIS 2021 PIT exclusion changed; source methods require review")

    dictionary_result = _result(dictionary, DICTIONARY_RESOURCE_ID)
    dict_fields = {"_id", "column", "type", "label", "description"}
    if {field["id"] for field in dictionary_result["fields"]} != dict_fields:
        raise ValueError("HDIS dictionary has an unsupported schema")
    dictionary_frame = pd.DataFrame(dictionary_result["records"])
    if dictionary_frame["column"].duplicated().any():
        raise ValueError("HDIS dictionary contains duplicate column definitions")
    if set(dictionary_frame["column"]) != expected - {"_id"}:
        raise ValueError("HDIS dictionary is missing data column definitions")
    if not dictionary_frame["type"].eq("text").all():
        raise ValueError("HDIS dictionary no longer documents text fields")
    return frame, dictionary_frame


def read_snapshot(path: Path, record: dict[str, str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Verify archive and response checksums before interpreting data."""
    if sha256_file(path) != record.get("checksum_sha256"):
        raise ValueError("HDIS archive checksum does not match its manifest")
    with ZipFile(path) as archive:
        expected = {"package.json", "data.json", "dictionary.json", "provenance.json"}
        names = archive.namelist()
        if set(names) != expected or len(names) != len(expected):
            raise ValueError("HDIS archive members do not match the snapshot contract")
        provenance = json.loads(archive.read("provenance.json"))
        if (provenance.get("archive_format_version") != ARCHIVE_FORMAT
                or provenance.get("source_id") != SOURCE_ID):
            raise ValueError("HDIS archive provenance has an unsupported contract")
        entries = provenance.get("responses", [])
        if {entry.get("archive_member") for entry in entries} != expected - {"provenance.json"} or len(entries) != 3:
            raise ValueError("HDIS archive lacks per-response provenance")
        for entry in entries:
            content = archive.read(entry["archive_member"])
            if (hashlib.sha256(content).hexdigest() != entry.get("checksum_sha256")
                    or len(content) != entry.get("byte_size")):
                raise ValueError("HDIS archived response checksum or byte size mismatch")
        return validate_payloads(
            json.loads(archive.read("data.json")),
            json.loads(archive.read("dictionary.json")),
        )


def clean_hdis(path: Path, record: dict[str, str], output_path: Path) -> pd.DataFrame:
    """Map native CoC PIT counts only; preserve statewide/county and SPM rows."""
    native, dictionary = read_snapshot(path, record)
    base = metadata_fields(record)
    geo = native["Location"].map(_geography)
    native["native_geography_level"] = geo.map(lambda item: item[0])
    native["native_geo_id"] = geo.map(lambda item: item[1])
    for key, value in base.items():
        native[key] = value
        dictionary[key] = value
    native["source_resource_id"] = DATA_RESOURCE_ID
    dictionary["source_resource_id"] = DICTIONARY_RESOURCE_ID
    # Original period columns contain exact source strings, including N/A.
    interim = output_path.parent.parent / "interim"
    interim.mkdir(parents=True, exist_ok=True)
    native.to_parquet(interim / f"{SOURCE_ID}_native.parquet", index=False)
    dictionary.to_parquet(interim / f"{SOURCE_ID}_dictionary.parquet", index=False)

    rows = []
    for source_row in native.to_dict("records"):
        metric = source_row["Metric"]
        if source_row["native_geography_level"] != "coc" or metric not in VARIABLES:
            continue
        for year, period in zip(range(2020, 2026), PERIODS, strict=True):
            text = source_row[period]
            value = float("nan") if text == "N/A" else float(text)
            quality = "source_missing" if text == "N/A" else "observed"
            if metric == "M1b":
                quality += ";most_recent_coc_unsheltered_count_year_not_supplied"
            if year == 2021:
                quality += ";provider_excluded_irregular_2021_pit"
            rows.append({
                "observation_date": pd.Timestamp(year, 12, 31),
                "source_observation_date": None,
                "period_start": pd.Timestamp(year, 1, 1),
                "period_end": pd.Timestamp(year, 12, 31),
                "geo_id": source_row["native_geo_id"],
                "state_fips": "06", "county_fips": None,
                "variable_id": VARIABLES[metric], "value": value,
                "reported_value": value, "unit": "people",
                "provider": "California Interagency Council on Homelessness",
                "native_frequency": "annual_point_in_time", "final_frequency": "annual",
                **base,
                "transformation_id": "ca_hdis_pit_native_coc_v1",
                "is_imputed": False, "is_interpolated": False,
                "is_seasonally_adjusted": False,
                "quality_flag": f"native_coc;hdis_supplement;source_metric={metric};{quality}",
            })
    if not rows:
        raise ValueError("HDIS snapshot contains no native CoC PIT observations")
    return finalize(pd.DataFrame(rows), output_path)
