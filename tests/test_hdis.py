"""Synthetic fixtures exercise HDIS structure, provenance and native geography."""

import copy
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import pandas as pd
import pytest

from src.cleaning.common import OBSERVATION_COLUMNS
from src.cleaning.hdis import (
    ARCHIVE_FORMAT, DATA_RESOURCE_ID, DICTIONARY_RESOURCE_ID, METRICS, PERIODS,
    COC_IDS, CSV_ARCHIVE_FORMAT, ROLLING_PERIOD, SOURCE_ID, VARIABLES, clean_hdis,
    read_snapshot, validate_payloads,
)
from src.common.config import SourceConfig
from src.common.io import sha256_file
from src.ingestion.hdis import DATA_URL, DICTIONARY_URL, PACKAGE_ID, PACKAGE_URL, download_hdis
from src.ingestion import hdis as hdis_ingestion


def _payloads():
    fields = [{"id": "_id", "type": "int"}] + [
        {"id": field, "type": "text"} for field in ("Location", "Metric", *PERIODS)
    ]
    records = []
    for location in ("California", "Los Angeles County", "CA-600 Los Angeles City & County CoC", "CA-606 Long Beach CoC"):
        for metric in sorted(METRICS):
            records.append({
                "_id": len(records) + 1, "Location": location, "Metric": metric,
                **{period: ("N/A" if year == 2021 and metric in VARIABLES else "0.075" if metric == "M5" else "100")
                   for year, period in zip(range(2020, 2026), PERIODS)},
            })
    data = {"success": True, "result": {
        "resource_id": DATA_RESOURCE_ID, "total": len(records),
        "total_was_estimated": False, "fields": fields, "records": records,
    }}
    dictionary_records = [{"_id": i, "column": name, "type": "text", "label": name, "description": f"Test fixture {name}"}
                          for i, name in enumerate(("Location", "Metric", *PERIODS), 1)]
    dictionary = {"success": True, "result": {
        "resource_id": DICTIONARY_RESOURCE_ID, "total": len(dictionary_records),
        "total_was_estimated": False, "records": dictionary_records,
        "fields": [{"id": name, "type": "int" if name == "_id" else "text"}
                   for name in ("_id", "column", "type", "label", "description")],
    }}
    return data, dictionary


def _package():
    return {"success": True, "result": {"id": PACKAGE_ID, "private": False,
        "metadata_modified": "2026-08-05T00:00:00", "resources": [
            {"id": resource_id, "datastore_active": True,
             "datastore_contains_all_records_of_source_file": True,
             "url": f"https://data.ca.gov/dataset/test/resource/{resource_id}/download/{name}.csv",
             "last_modified": "2026-08-04T20:58:58.102481"}
            for resource_id, name in ((DATA_RESOURCE_ID, "data"), (DICTIONARY_RESOURCE_ID, "dictionary"))
        ]}}


def _snapshot(tmp_path, data=None, dictionary=None):
    defaults = _payloads()
    data = defaults[0] if data is None else data
    dictionary = defaults[1] if dictionary is None else dictionary
    bodies = {"package.json": json.dumps(_package()).encode(),
              "data.json": json.dumps(data).encode(), "dictionary.json": json.dumps(dictionary).encode()}
    provenance = {"source_id": SOURCE_ID, "archive_format_version": ARCHIVE_FORMAT,
                  "responses": [{"archive_member": name, "checksum_sha256": hashlib.sha256(body).hexdigest(),
                                 "byte_size": len(body)} for name, body in bodies.items()]}
    path = tmp_path / "fixture.zip"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for name, body in bodies.items():
            archive.writestr(name, body)
        archive.writestr("provenance.json", json.dumps(provenance))
    record = {"source_id": SOURCE_ID, "data_vintage": "2026-08-04",
              "retrieved_at": "2026-09-30T00:00:00+00:00", "source_filename": path.name,
              "checksum_sha256": sha256_file(path), "provider_last_updated": "2026-08-04T20:58:58.102481"}
    return path, record


def test_clean_hdis_preserves_native_values_and_only_maps_existing_coc_pit(tmp_path):
    path, record = _snapshot(tmp_path)
    output = tmp_path / "data" / "clean" / "hdis.parquet"
    result = clean_hdis(path, record, output)
    assert list(result.columns) == OBSERVATION_COLUMNS
    assert len(result) == 2 * 2 * 6
    assert set(result["variable_id"]) == set(VARIABLES.values())
    assert set(result["geo_id"]) == {"COC_CA-600", "COC_CA-606"}
    assert result["county_fips"].isna().all()
    assert set(result["native_frequency"]) == {"annual_point_in_time"}
    assert set(result["final_frequency"]) == {"annual"}
    assert result["source_observation_date"].isna().all()
    excluded = result.loc[result["observation_date"].dt.year.eq(2021)]
    assert excluded["value"].isna().all() and excluded["reported_value"].isna().all()
    assert excluded["quality_flag"].str.contains("provider_excluded_irregular_2021_pit").all()
    assert result.loc[result["variable_id"].eq(VARIABLES["M1b"]), "quality_flag"].str.contains("count_year_not_supplied").all()
    assert result["is_imputed"].eq(False).all() and result["is_interpolated"].eq(False).all()
    native = pd.read_parquet(tmp_path / "data" / "interim" / f"{SOURCE_ID}_native.parquet")
    dictionary = pd.read_parquet(tmp_path / "data" / "interim" / f"{SOURCE_ID}_dictionary.parquet")
    assert len(native) == 32 and len(dictionary) == 8
    assert set(native["native_geography_level"]) == {"coc", "state", "county"}
    assert set(native.loc[native["Metric"].eq("M5"), PERIODS[0]]) == {"0.075"}
    assert set(native.loc[native["Metric"].isin(VARIABLES), PERIODS[1]]) == {"N/A"}
    assert set(native["checksum_sha256"]) == {record["checksum_sha256"]}


@pytest.mark.parametrize("mutation, match", [
    ("duplicate", "duplicate"), ("missing_period", "missing periods"),
    ("bad_geography", "geography"), ("missing_metric", "missing or unsupported metrics"),
    ("truncated", "incomplete"), ("estimated", "estimated"),
    ("schema", "schema"), ("token", "suppression token"),
    ("empty", "suppression token"), ("null", "provider text type"),
    ("negative", "invalid numeric"), ("infinity", "invalid numeric"),
    ("wrong_2021", "2021 PIT exclusion"),
    ("duplicate_coc_id", "duplicate native geography"),
])
def test_hdis_rejects_structural_drift(tmp_path, mutation, match):
    data, dictionary = _payloads()
    result = data["result"]
    if mutation == "duplicate":
        row = copy.deepcopy(result["records"][0]); row["_id"] = 1000
        result["records"].append(row); result["total"] += 1
    elif mutation == "missing_period":
        result["fields"] = [x for x in result["fields"] if x["id"] != PERIODS[-1]]
        for row in result["records"]: row.pop(PERIODS[-1])
    elif mutation == "bad_geography":
        for row in result["records"]:
            if row["Location"] == "Los Angeles County": row["Location"] = "CA-999 Invented CoC"
    elif mutation == "duplicate_coc_id":
        for row in result["records"]:
            if row["Location"].startswith("CA-606 "): row["Location"] = "CA-600 Different Label CoC"
    elif mutation == "missing_metric":
        result["records"].pop(); result["total"] -= 1
    elif mutation == "truncated": result["total"] += 1
    elif mutation == "estimated": result["total_was_estimated"] = True
    elif mutation == "schema": result["records"][0]["extra"] = "unexpected"
    elif mutation == "wrong_2021":
        next(x for x in result["records"] if x["Metric"] == "M1b")[PERIODS[1]] = "0"
    else:
        result["records"][0][PERIODS[0]] = {
            "token": "suppressed", "empty": "", "null": None, "negative": "-1", "infinity": "inf",
        }[mutation]
    path, record = _snapshot(tmp_path, data, dictionary)
    output = tmp_path / "data" / "clean" / "hdis.parquet"
    with pytest.raises(ValueError, match=match): clean_hdis(path, record, output)
    assert not output.exists()
    assert not (tmp_path / "data" / "interim").exists()


def test_hdis_rejects_missing_dictionary_column():
    data, dictionary = _payloads()
    dictionary["result"]["records"].pop()
    dictionary["result"]["total"] -= 1
    with pytest.raises(ValueError, match="missing data column"):
        validate_payloads(data, dictionary)


def test_hdis_refuses_changed_archive_checksum(tmp_path):
    path, record = _snapshot(tmp_path)
    record["checksum_sha256"] = "bad"
    with pytest.raises(ValueError, match="archive checksum"):
        clean_hdis(path, record, tmp_path / "data" / "clean" / "hdis.parquet")


def test_hdis_acquisition_archives_exact_responses_and_reuses_verified_archive(tmp_path, monkeypatch):
    data, dictionary = _payloads()
    bodies = {PACKAGE_URL: json.dumps(_package(), indent=1).encode(),
              DATA_URL: json.dumps(data, indent=1).encode(), DICTIONARY_URL: json.dumps(dictionary, indent=1).encode()}
    calls = []
    def fake_get(url, timeout):
        calls.append(url)
        assert timeout == (8, 20)
        return SimpleNamespace(content=bodies[url], url=url, status_code=200,
                               headers={"Content-Type": "application/json"}, raise_for_status=lambda: None)
    monkeypatch.setattr("src.ingestion.hdis.requests.get", fake_get)
    source = SourceConfig(source_id=SOURCE_ID, provider="California Interagency Council on Homelessness",
                          dataset_name="CA SPMs", source_page_url="https://data.ca.gov/dataset/ca-system-performance-measures-statewide-and-by-coc",
                          download_url=DATA_URL, native_frequency="annual", geography_levels=("coc", "state", "county"), file_format="zip")
    config = SimpleNamespace(root=tmp_path)
    record = download_hdis(config, source)
    path = tmp_path / record["relative_path"]
    with ZipFile(path) as archive:
        for name, url in (("package.json", PACKAGE_URL), ("data.json", DATA_URL), ("dictionary.json", DICTIONARY_URL)):
            assert archive.read(name) == bodies[url]
        provenance = json.loads(archive.read("provenance.json"))
        assert provenance["period_labels"] == list(PERIODS)
        assert len(provenance["responses"]) == 3
    assert record["data_vintage"] == "2026-08-04"
    assert record["response_latest_observation"] == "2025-12-31"
    assert record["original_filename"] == "data.csv"
    first_checksum = sha256_file(path)
    second = download_hdis(config, source)
    assert second["checksum_sha256"] == record["checksum_sha256"]
    assert second["download_status"] == "reused_today"
    assert len(calls) == 3
    third = download_hdis(config, source, force=True)
    assert third["relative_path"] != record["relative_path"]
    assert sha256_file(path) == first_checksum
    manifest = pd.read_csv(tmp_path / "metadata" / "raw_file_manifest.csv")
    assert len(manifest) == 2


def test_hdis_normal_download_refreshes_on_next_utc_day_without_replacing_archive(tmp_path, monkeypatch):
    data, dictionary = _payloads()
    bodies = {PACKAGE_URL: json.dumps(_package()).encode(),
              DATA_URL: json.dumps(data).encode(), DICTIONARY_URL: json.dumps(dictionary).encode()}
    calls = []

    def fake_get(url, timeout):
        calls.append(url)
        return SimpleNamespace(content=bodies[url], url=url, status_code=200,
                               headers={"Content-Type": "application/json"}, raise_for_status=lambda: None)

    monkeypatch.setattr(hdis_ingestion.requests, "get", fake_get)
    source = SourceConfig(
        source_id=SOURCE_ID, provider="California Interagency Council on Homelessness",
        dataset_name="Synthetic CA SPMs", source_page_url="https://data.ca.gov/dataset/test",
        download_url=DATA_URL, native_frequency="annual", geography_levels=("coc",), file_format="zip",
    )
    config = SimpleNamespace(root=tmp_path)
    first = download_hdis(config, source)
    original = tmp_path / first["relative_path"]
    original_bytes = original.read_bytes()

    class NextDay(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=1)

    monkeypatch.setattr(hdis_ingestion, "datetime", NextDay)
    second = download_hdis(config, source)
    assert len(calls) == 6
    assert second["relative_path"] != first["relative_path"]
    assert original.read_bytes() == original_bytes
    assert sha256_file(original) == first["checksum_sha256"]
    assert len(pd.read_csv(tmp_path / "metadata/raw_file_manifest.csv")) == 2
    third = download_hdis(config, source)
    assert third["download_status"] == "reused_today"
    assert third["relative_path"] == second["relative_path"]
    assert len(calls) == 6


def test_hdis_data_error_cannot_create_successful_manifest(tmp_path, monkeypatch):
    def fake_get(url, timeout):
        return SimpleNamespace(content=b'{"success": false}', url=url, status_code=200,
                               headers={}, raise_for_status=lambda: None)
    monkeypatch.setattr("src.ingestion.hdis.requests.get", fake_get)
    with pytest.raises(ValueError, match="action failed"):
        download_hdis(SimpleNamespace(root=tmp_path), SimpleNamespace(source_id=SOURCE_ID))
    assert not (tmp_path / "metadata" / "raw_file_manifest.csv").exists()


def _current_release(monkeypatch, mutation=None):
    package = _package()
    data, dictionary = _payloads()
    result = data["result"]
    templates = result["records"][:len(METRICS)]
    locations = ["California", "Los Angeles County", *(f"{code} Test CoC" for code in sorted(COC_IDS))]
    if mutation == "missing_location":
        locations.pop()
    rows = [{**row, "Location": label, ROLLING_PERIOD: "" if row["Metric"] == "M6" else "N/A"}
            for label in locations for row in templates]
    for i, row in enumerate(rows, 1):
        row["_id"] = i
    result.update(records=rows, total=len(rows))
    result["fields"].append({"id": ROLLING_PERIOD, "type": "text"})
    definitions = dictionary["result"]
    definitions["records"].append({"_id": 9, "column": ROLLING_PERIOD, "type": "text",
                                   "label": ROLLING_PERIOD, "description": "Trailing period"})
    definitions["total"] = 9
    bodies = {}
    for resource, payload in zip(package["result"]["resources"], (result, definitions), strict=True):
        resource.pop("datastore_contains_all_records_of_source_file")
        payload.pop("total_was_estimated")
        content = pd.DataFrame(payload["records"]).drop(columns="_id").to_csv(index=False).encode("utf-8-sig")
        resource.update(format="CSV", size=len(content), hash=hashlib.md5(content, usedforsecurity=False).hexdigest())
        bodies[resource["url"]] = content
    result["fields"][3]["type"] = "numeric"
    for row in rows:
        row[PERIODS[0]] = float(row[PERIODS[0]])
        if row[ROLLING_PERIOD] == "":
            row[ROLLING_PERIOD] = None
    rows.reverse()  # reconciliation must use native keys
    resource = package["result"]["resources"][0]
    if mutation == "checksum":
        resource["hash"] = "0" * 32
    elif mutation == "mismatch":
        rows[0][PERIODS[0]] = 45
    elif mutation == "incomplete":
        resource["datastore_contains_all_records_of_source_file"] = False
    elif mutation == "estimated":
        result["total_was_estimated"] = True
    elif mutation == "period":
        result["fields"].append({"id": "Unknown period", "type": "text"})
        for row in rows:
            row["Unknown period"] = "1"
    bodies.update({PACKAGE_URL: json.dumps(package).encode(), DATA_URL: json.dumps(data).encode(),
                   DICTIONARY_URL: json.dumps(dictionary).encode()})

    def fake_get(url, timeout):
        final_url = url + "?signature=test" if url.endswith(".csv") else url
        return SimpleNamespace(content=bodies[url], url=final_url, status_code=200,
                               headers={}, raise_for_status=lambda: None)

    monkeypatch.setattr(hdis_ingestion.requests, "get", fake_get)
    return SourceConfig(source_id=SOURCE_ID, provider="Test", dataset_name="SPMs",
                        source_page_url="https://data.ca.gov/dataset/test", download_url=DATA_URL,
                        native_frequency="annual", geography_levels=("coc",), file_format="zip")


def test_hdis_current_release_checks_both_files_and_keeps_rolling_period_separate(tmp_path, monkeypatch):
    source = _current_release(monkeypatch)
    record = download_hdis(SimpleNamespace(root=tmp_path), source)
    path = tmp_path / record["relative_path"]
    assert record["archive_format_version"] == CSV_ARCHIVE_FORMAT
    assert record["response_latest_observation"] == "2026-03-31"
    with ZipFile(path) as archive:
        assert len(archive.namelist()) == 6
        assert b"signature=test" not in archive.read("provenance.json")
    native, definitions = read_snapshot(path, record)
    assert (len(native), len(definitions)) == (368, 9)
    assert native["_id"].tolist() == list(range(1, 369))
    assert native.iloc[0][PERIODS[0]] == "100"
    assert native.loc[native.Metric.eq("M6"), ROLLING_PERIOD].eq("").all()
    clean = clean_hdis(path, record, tmp_path / "data/clean/hdis.parquet")
    assert len(clean) == 528
    assert clean["observation_date"].max() == pd.Timestamp("2025-12-31")


@pytest.mark.parametrize("mutation,match", [
    ("checksum", "provider checksum"), ("mismatch", "disagree"), ("incomplete", "complete source"),
    ("estimated", "estimated"), ("missing_location", "location coverage"), ("period", "schema"),
])
def test_hdis_current_release_rejects_inconsistent_inputs(tmp_path, monkeypatch, mutation, match):
    source = _current_release(monkeypatch, mutation)
    with pytest.raises(ValueError, match=match):
        download_hdis(SimpleNamespace(root=tmp_path), source)
    assert not (tmp_path / "metadata/raw_file_manifest.csv").exists()
