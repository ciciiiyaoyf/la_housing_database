"""Exercise both ACS acquisition paths with small, synthetic provider responses."""

from dataclasses import replace
from io import BytesIO
import json
import zipfile

import duckdb
import pandas as pd
import pytest
import requests

from src.cleaning.acs import (
    ACS_API_REQUEST_COLUMN_OVERRIDES, ACS_TABLE_MAP, _acs_api_variable, clean_acs_table,
)
from src.common.config import load_config
from src.common.io import sha256_file
from src.ingestion import acs_summary
from src.ingestion.download import ACS_HISTORICAL_TABLES, download_source
from src.ingestion.refresh import refresh_latest_sources, verify_refreshed_clean_outputs
from src.cleaning.runner import clean_sources
from src.system_refresh import _show_source_report


@pytest.fixture(scope="module")
def project():
    return load_config()


@pytest.fixture
def config(tmp_path, monkeypatch, project):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    source, = project.selected_sources("census_acs_5year_b19013")
    path = tmp_path / "config/la_zcta_reference.json"
    path.parent.mkdir()
    reference = json.loads((project.root / "config/la_zcta_reference.json").read_text())
    reference["zctas"] = ["01234"]
    path.write_text(json.dumps(reference))
    return replace(project, root=tmp_path, sources=(source,),
                   pipeline={**project.pipeline, "source_refresh_review_holds": {}})


DAT = (
    b"GEO_ID|B19013_M001|B19013_E001\n"
    b"0500000US06037|11|50100\n"
    b"0500000US01037|55|80000\n"
    b"860Z200US01234|-222222222|-666666666\n"
    b"860Z200US54321|20|60000\n"
)


@pytest.mark.parametrize("sid", sorted(ACS_HISTORICAL_TABLES))
def test_select_exact_cells_for_every_table(sid):
    table = sid.rsplit("_", 1)[1]
    columns = list(ACS_API_REQUEST_COLUMN_OVERRIDES.get(table) or ACS_TABLE_MAP[table])
    values = [str(i) for i in range(len(columns))]
    data = "\n".join(
        "|".join([geo, *fields]) for geo, fields in [
            ("GEO_ID", columns[::-1]), ("0500000US06037", values[::-1]),
            ("860Z200US01234", values[::-1]), ("860Z200US91234", values),
        ]
    ).encode()
    county, zcta = acs_summary.read_summary_requests(BytesIO(data), table, 2024, {"01234"})
    cells = [_acs_api_variable(column) for column in columns]
    assert county["response"] == [[*cells, "state", "county"], [*values, "06", "037"]]
    assert zcta["response"] == [[*cells, "zip code tabulation area"], [*values, "01234"]]


@pytest.mark.parametrize("data, error", [
    (b"<html>temporarily unavailable</html>", "header"),
    (DAT.replace(b"M001", b"E001"), "header"),
    (DAT.replace(b"Z200US01234", b"Z200US54321"), "missing"),
    (DAT.replace(b"0500000US06037", b"0500000US06001"), "missing"),
    (DAT + b"0500000US06037|11|50100\n", "Duplicate"),
    (DAT.replace(b"|11|50100", b"|11"), "malformed"),
    (DAT.replace(b"50100", b"corrupt"), "Unexpected"),
])
def test_bad_file_never_archived(config, monkeypatch, data, error):
    _stub_dat(monkeypatch, data)
    with pytest.raises(ValueError, match=error):
        _download(config, start="2024-01-01")
    assert not list((config.root / "data/raw").rglob("*.*"))
    assert not (config.root / "metadata/raw_file_manifest.csv").exists()


def _stub_dat(monkeypatch, data=DAT):
    calls = []

    def get(self, url, **kwargs):
        assert "www2.census.gov" in url
        assert "key" not in url and "params" not in kwargs
        calls.append(url)
        response = requests.Response()
        response.status_code = 200
        response._content = data(url) if callable(data) else data
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests.Session, "get", get)
    return calls


def _download(config, start=None):
    return download_source(
        config, config.sources[0], force=True, explicitly_selected=True,
        start_date=start, end_date="2024-12-31",
    )


def _history(config):
    """Seed accepted API years with no raw files on this machine."""
    sid = config.sources[0].source_id
    db = config.root / "database/housing.duckdb"
    db.parent.mkdir()
    record = {
        "source_id": sid, "data_vintage": "2023-12-31", "source_filename": "historical.json",
        "retrieved_at": "2024-01-01T00:00:00+00:00", "checksum_sha256": "a" * 64,
    }
    rows = []
    for year in (2021, 2022, 2023):
        rows.extend([
            {"year": year, "geography": "county", "response": [
                ["B19013_001E", "B19013_001M", "state", "county"], ["50100", "11", "06", "037"],
            ]},
            {"year": year, "geography": "zcta", "response": [
                ["B19013_001E", "B19013_001M", "zip code tabulation area"],
                ["-666666666", "-222222222", "01234"],
            ]},
        ])
    path = config.root / "fixture.json"
    path.write_text(json.dumps({"table_id": "b19013", "start_year": 2021, "end_year": 2023,
                                "requests": rows}))
    clean = clean_acs_table(path, record, sid, config.root / "geography.parquet",
                            config.root / f"data/clean/{sid}.parquet")
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE SCHEMA clean; CREATE SCHEMA analytics; CREATE SCHEMA raw")
        con.register("observations", clean)
        con.register("lineage", pd.DataFrame([record]))
        con.execute(f"CREATE TABLE clean.{sid} AS FROM observations")
        con.execute("CREATE TABLE analytics.fact_housing_observation AS FROM observations")
        con.execute("CREATE TABLE raw.file_manifest AS FROM lineage")
    return replace(config, sources=(replace(config.sources[0], selected_start_date="2021-01-01"),))


def test_keyless_full_refresh_preserves_history_and_adds_new_vintage(config, monkeypatch, capsys):
    config = _history(config)
    sid = config.sources[0].source_id
    calls = _stub_dat(monkeypatch, lambda url: DAT.replace(b"50100", b"57900") if "/2024/" in url else DAT)
    completed, issues, report = refresh_latest_sources(config, source_filter=sid, end_date="2024-12-31")
    assert not issues and len(completed) == 1
    assert calls == [acs_summary.summary_url("b19013", year) for year in (2023, 2024)]
    assert report.iloc[0].access_method == "official_census_summary_file"
    archive = config.root / completed[0]["relative_path"]
    assert sha256_file(archive) == completed[0]["checksum_sha256"]
    with zipfile.ZipFile(archive) as bundle:
        assert bundle.read("acsdt5y2023-b19013.dat") == DAT
        assert len(bundle.namelist()) == 3
    frames, events = clean_sources(config, sid, strict=True)
    verify_refreshed_clean_outputs(config, source_filter=sid)
    frame, = frames
    assert frame.attrs["acs_summary"] == {"matched": 4, "added": 4}
    assert len(frame) == 16
    assert frame.loc[frame.observation_date.dt.year < 2024, "source_filename"].eq("historical.json").all()
    latest = frame.loc[frame.observation_date.dt.year.eq(2024)]
    assert latest.source_filename.eq(archive.name).all()
    assert latest.loc[latest.geo_id.eq("ZCTA_01234"), "value"].isna().all()
    assert latest.loc[latest.variable_id.eq("acs_median_household_income"), "value"].max() == 57900
    assert events[-1]["transformation_id"] == "acs_5year_table_summary_v1"
    assert events[-1]["output_rows"] == 4
    assert _show_source_report(config.root) == 0
    assert "1 of 1 verified | 1 via Census Summary Files" in capsys.readouterr().out
    # Once accepted, replaying the same bundle must preserve all rows and
    # record verification only, even though the latest filename now matches.
    with duckdb.connect(str(config.root / "database/housing.duckdb")) as db:
        db.register("published", frame)
        db.execute(f"CREATE OR REPLACE TABLE clean.{sid} AS FROM published")
        db.execute("CREATE OR REPLACE TABLE analytics.fact_housing_observation AS FROM published")
        db.register("download", pd.DataFrame(completed))
        db.execute("INSERT INTO raw.file_manifest BY NAME SELECT source_id, data_vintage, retrieved_at, "
                   "source_filename, checksum_sha256 FROM download")
    replay, events = clean_sources(config, sid, strict=True)
    assert replay[0].attrs["acs_summary"] == {"matched": 8, "added": 0}
    assert [event["transformation_id"] for event in events] == ["acs_5year_summary_verification_v1"]


@pytest.mark.parametrize("change", ["value", "missing", "fact", "lineage", "checksum"])
def test_failed_verification_preserves_previous_clean_file(config, monkeypatch, change):
    config = _history(config)
    sid = config.sources[0].source_id
    prior = config.root / f"data/clean/{sid}.parquet"
    before = sha256_file(prior)
    data = DAT
    if change == "value":
        data = DAT.replace(b"50100", b"50101")
    if change == "missing":
        data = DAT.replace(b"-666666666", b"0")
    if change in {"fact", "lineage"}:
        with duckdb.connect(str(config.root / "database/housing.duckdb")) as db:
            if change == "fact":
                db.execute("UPDATE analytics.fact_housing_observation SET value=33")
            else:
                db.execute("DELETE FROM raw.file_manifest")
    _stub_dat(monkeypatch, data)
    _download(config)
    if change == "checksum":
        path = config.root / "metadata/raw_file_manifest.csv"
        manifest = pd.read_csv(path, dtype=str)
        manifest["checksum_sha256"] = "0" * 64
        manifest.to_csv(path, index=False)
    with pytest.raises(ValueError, match="differs from accepted|fact rows differ|provenance|checksum"):
        clean_sources(config, sid, strict=True)
    assert sha256_file(prior) == before


def test_no_accepted_history_cannot_silently_drop_old_years(config):
    with pytest.raises(ValueError, match="initial historical API build"):
        _download(config)


def test_public_file_discovery_when_group_metadata_unavailable(config, monkeypatch):
    def unavailable(*args):
        raise RuntimeError("missing group metadata")

    monkeypatch.setattr("src.ingestion.download._probe_latest_acs_5year_vintage", unavailable)

    def head(url, **kwargs):
        response = requests.Response()
        response.status_code = 200 if "/2024/" in url else 404
        return response

    monkeypatch.setattr(requests, "head", head)
    calls = _stub_dat(monkeypatch)
    record = download_source(
        config, config.sources[0], force=True, explicitly_selected=True,
        start_date="2024-01-01", end_date=None,
    )
    assert record["request_end_year_resolution"] == "official_census_summary_file"
    assert record["request_end_year"] == "2024"
    assert calls == [acs_summary.summary_url("b19013", 2024)]


def test_api_schema_failure_is_not_hidden_by_fallback(config, monkeypatch):
    monkeypatch.setenv("CENSUS_API_KEY", "test-key")

    def get(self, url, **kwargs):
        assert url.startswith("https://api.census.gov/")
        response = requests.Response()
        response.status_code = 200
        response.url = url
        response._content = b'[["NAME"], ["Los Angeles County"]]'
        return response

    monkeypatch.setattr(requests.Session, "get", get)
    with pytest.raises(RuntimeError, match="missing columns"):
        _download(config, start="2024-01-01")
    assert not (config.root / "metadata/raw_file_manifest.csv").exists()


@pytest.mark.parametrize("status", [200, 400, 403])
def test_rejected_key_falls_back_without_leaking_credentials(config, monkeypatch, status, caplog):
    secret = "private-test-credential"
    monkeypatch.setenv("CENSUS_API_KEY", secret)
    calls = _stub_dat(monkeypatch)
    summary_get = requests.Session.get

    def get(self, url, **kwargs):
        if url.startswith("https://api.census.gov/"):
            assert kwargs["params"]["key"] == secret
            response = requests.Response()
            response.status_code = status
            response.url = f"{url}?key={secret}"
            response._content = f"Invalid key: {secret}".encode()
            return response
        return summary_get(self, url, **kwargs)

    monkeypatch.setattr(requests.Session, "get", get)
    record = _download(config, start="2024-01-01")
    assert len(calls) == 1 and record["retrieval_method"] == acs_summary.METHOD
    assert secret not in str(record) + caplog.text
    with zipfile.ZipFile(config.root / record["relative_path"]) as bundle:
        assert secret.encode() not in bundle.read("manifest.json")
