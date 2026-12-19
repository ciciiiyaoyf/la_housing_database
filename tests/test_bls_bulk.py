"""Exercise both configured bulk downloads, archive replay and refresh reporting."""

from dataclasses import replace
from hashlib import sha256
import json
from zipfile import ZipFile

import pandas as pd
import pytest
import requests

from src.cleaning.bls import clean_bls
from src.cleaning.macro_labor import clean_macro_labor
from src.cleaning.runner import _macro_transformation_details
from src.common.config import load_config
from src.geography.comparable_counties import PRIMARY_LAUS_SERIES_IDS
from src.ingestion.bls_bulk import CES, FILES, LAUS, METHOD, read_series
from src.ingestion.download import download_source
from src.system_refresh import _show_source_report


@pytest.fixture(scope="module")
def config():
    config = load_config()
    assert {s.source_id for s in config.selected_sources("bls_labor")} == {CES, LAUS}
    return config


HEADER = b"series_id    \tyear\tperiod\t     value\tfootnote_codes\r\n"


def _row(sid, year, period, value="12.0", flags=""):
    return f"{sid:<30}\t{year}\t{period}\t{value:>12}\t{flags}\r\n".encode()


def _files(source):
    names = FILES[source.source_id]
    files = {name: bytearray(HEADER) for name in names}
    for sid in source.series_ids:
        if source.source_id == LAUS:
            files[names[0]].extend(
                _row(sid, 1990, "M01") + _row(sid, 1990, "M02", "-", "X")
                + _row(sid, 1990, "M03", "13.0", "P") + _row(sid, 1990, "M13")
            )
        else:
            start = 2007 if sid.endswith("0500000003") else 1990
            for year in range(start, 2008):
                part = 0 if year <= 1995 else 1 if year <= 2004 else 2
                for month in range(1, 13):
                    files[names[part]].extend(_row(sid, year, f"M{month:02}", str(year + month)))
        files[names[0]].extend(_row("UNRELATED", 1990, "M01"))
    return {k: bytes(v) for k, v in files.items()}


def _install(monkeypatch, files):
    calls = []

    def get(url, **kwargs):
        assert url.startswith("https://download.bls.gov/pub/time.series/")
        name = url.rsplit("/", 1)[-1]
        calls.append(name)
        response = requests.Response()
        response.status_code = 200
        response._content = files[name]
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(requests.Session, "post", lambda *a, **k: pytest.fail("Unexpected API call"))
    return calls


def _download(config, source, **kwargs):
    return download_source(config, source, force=False, explicitly_selected=True,
                           start_date=kwargs.get("start_date"), end_date=kwargs.get("end_date"))


@pytest.mark.parametrize("sid", [LAUS, CES])
def test_both_keyless_archives_clean_and_preserve_metadata(config, tmp_path, monkeypatch, sid):
    config = replace(config, root=tmp_path)
    source, = config.selected_sources(sid)
    files = _files(source)
    calls = _install(monkeypatch, files)
    record = _download(config, source)
    assert calls == list(files)
    assert record["retrieval_method"] == METHOD
    archive = tmp_path / record["relative_path"]
    assert sha256(archive.read_bytes()).hexdigest() == record["checksum_sha256"]
    with ZipFile(archive) as bundle:
        manifest = json.loads(bundle.read("manifest.json"))
        for name, body in files.items():
            assert bundle.read(name) == body
            assert manifest["files"][name]["sha256"] == sha256(body).hexdigest()
    cleaner = clean_bls if sid == LAUS else clean_macro_labor
    frame = cleaner(archive, record, tmp_path / "output.parquet")
    assert frame.source_filename.eq(archive.name).all()
    assert frame.checksum_sha256.eq(record["checksum_sha256"]).all()
    assert not frame.is_imputed.any() and not frame.is_interpolated.any()
    assert not frame.duplicated(["geo_id", "variable_id", "observation_date"]).any()
    if sid == LAUS:
        assert len(frame) == 32 * 3
        assert frame.county_fips.nunique() == 8
        assert frame.county_fips.str.startswith("06").all()
        assert frame.value.isna().sum() == frame.quality_flag.eq("X").sum() == 32
        assert frame.quality_flag.eq("P").sum() == 32
        assert frame.transformation_id.str.contains("bulk").all()
        assert record["response_observation_count"] == "64"
        log = _macro_transformation_details(LAUS, frame, config.variables, record)
        assert log["code_module"] == "src.cleaning.bls"
        assert log["source_filename"] == archive.name
        assert "Exclude M13" in log["description"]
    else:
        assert len(frame) == 2 * (10 * 18 * 12 + 2 * 12)
        assert set(frame.geo_id) == {"STATE_06", "METRODIV_31084"}
        assert frame.loc[frame.variable_id.str.contains("hourly"), "observation_date"].min().year == 2007
        growth = frame[frame.variable_id.str.endswith("_yoy_pct")]
        for year in (1996, 2005):
            values = growth.loc[growth.observation_date.eq(f"{year}-01-31"), "value"]
            assert len(values) == 10
            assert values.iloc[0] == pytest.approx(100 / year)
    assert _download(config, source)["checksum_sha256"] == record["checksum_sha256"]
    assert calls == list(files)


def test_bulk_cache_respects_year_bounds_and_keeps_previous_vintage(config, tmp_path, monkeypatch):
    config = replace(config, root=tmp_path)
    source, = config.selected_sources(CES)
    calls = _install(monkeypatch, _files(source))
    full = _download(config, source)
    partial = _download(config, source, start_date="2007-01-01", end_date="2007-12-31")
    assert calls == list(FILES[CES]) * 2
    assert full["checksum_sha256"] != partial["checksum_sha256"]
    assert partial["response_observation_count"] == str(12 * 12)
    assert partial["response_latest_observation"] == "2007-12-31"
    assert sha256((tmp_path / full["relative_path"]).read_bytes()).hexdigest() == full["checksum_sha256"]


def test_laus_keeps_preliminary_la_month_before_peers(config, tmp_path, monkeypatch):
    source, = config.selected_sources(LAUS)
    files = _files(source)
    name, = files
    files[name] += b"".join(_row(s, 1990, "M04", "14", "P") for s in PRIMARY_LAUS_SERIES_IDS)
    _install(monkeypatch, files)
    record = _download(replace(config, root=tmp_path), source)
    assert record["response_latest_observation"] == "1990-04-30"
    frame = clean_bls(tmp_path / record["relative_path"], record, tmp_path / "out.parquet")
    assert len(frame) == 32 * 3 + 4
    assert frame.value.isna().sum() == 32  # Only the provider's explicit missing cells.
    latest = frame.loc[frame.observation_date.eq("1990-04-30")]
    assert latest.county_fips.eq("06037").all()
    assert latest.quality_flag.eq("P").all()
    assert latest.variable_id.nunique() == 4


@pytest.mark.parametrize("fault", [
    "partial_la", "partial_peers", "wrong_county", "two_months", "missing_middle",
    "missing_la_value", "final_la_value", "unmarked_peer",
])
def test_laus_rejects_other_incomplete_release_patterns(config, tmp_path, monkeypatch, fault):
    source, = config.selected_sources(LAUS)
    files = _files(source)
    name, = files
    la = PRIMARY_LAUS_SERIES_IDS
    peers = [s for s in source.series_ids if s not in la]
    extra = b"".join(_row(s, 1990, "M04", "14", "P") for s in la)
    if fault == "partial_la":
        extra = extra.replace(_row(la[0], 1990, "M04", "14", "P"), b"")
    elif fault == "partial_peers":
        extra += _row(peers[0], 1990, "M04", "14", "P")
    elif fault == "wrong_county":
        extra = b"".join(_row(s, 1990, "M04", "14", "P") for s in peers[:4])
    elif fault == "two_months":
        extra += b"".join(_row(s, 1990, "M05", "15", "P") for s in la)
    elif fault == "missing_middle":
        files[name] = files[name].replace(_row(peers[0], 1990, "M02", "-", "X"), b"")
    elif fault == "missing_la_value":
        extra = extra.replace(_row(la[0], 1990, "M04", "14", "P"), _row(la[0], 1990, "M04", "-", "P"))
    elif fault == "final_la_value":
        extra = extra.replace(_row(la[0], 1990, "M04", "14", "P"), _row(la[0], 1990, "M04", "14"))
    elif fault == "unmarked_peer":
        files[name] = files[name].replace(_row(peers[0], 1990, "M03", "13.0", "P"),
                                          _row(peers[0], 1990, "M03", "13.0"))
    files[name] += extra
    _install(monkeypatch, files)
    with pytest.raises(ValueError, match="Incomplete BLS monthly coverage"):
        _download(replace(config, root=tmp_path), source)
    assert not (tmp_path / "metadata/raw_file_manifest.csv").exists()


@pytest.mark.parametrize("fault", ["header", "duplicate", "missing_month", "invalid_number",
                                  "missing_series", "invalid_period", "short_series"])
def test_bad_bulk_never_archived(config, tmp_path, monkeypatch, fault):
    source, = config.selected_sources(LAUS)
    files = _files(source)
    name, = files
    sid = source.series_ids[0]
    changes = {
        "header": (HEADER, b"<html>unavailable</html>"),
        "duplicate": (HEADER, HEADER + _row(sid, 1990, "M01")),
        "missing_month": (_row(sid, 1990, "M02", "-", "X"), b""),
        "invalid_number": (b"12.0", b"NaN"),
        "missing_series": (sid.encode(), b"OTHER"),
        "invalid_period": (b"M01", b"M00"),
        "short_series": (_row(sid, 1990, "M03", "13.0", "P"), b""),
    }
    files[name] = files[name].replace(*changes[fault])
    _install(monkeypatch, files)
    with pytest.raises(ValueError):
        _download(replace(config, root=tmp_path), source)
    assert not (tmp_path / "metadata/raw_file_manifest.csv").exists()
    assert not list((tmp_path / "data/raw/bls").iterdir())


def test_member_integrity_is_checked_on_replay(config, tmp_path, monkeypatch):
    source, = config.selected_sources(LAUS)
    files = _files(source)
    _install(monkeypatch, files)
    record = _download(replace(config, root=tmp_path), source)
    altered = tmp_path / "altered.zip"
    with ZipFile(tmp_path / record["relative_path"]) as original, ZipFile(altered, "x") as copy:
        copy.writestr("manifest.json", original.read("manifest.json"))
        for name, body in files.items():
            copy.writestr(name, body.replace(b"12.0", b"19.5"))
    with pytest.raises(ValueError, match="checksum mismatch"):
        read_series(altered, LAUS, source.series_ids)


def test_report_does_not_count_retained_bls_as_verified(tmp_path, capsys):
    (tmp_path / "metadata").mkdir()
    pd.DataFrame([
        dict(source_id=LAUS, access_method=METHOD, clean_refresh_status="verified_no_endpoint_regression"),
        dict(source_id=CES, access_method=METHOD, clean_refresh_status="failed_retained_previous",
             detail="Incomplete CES history", refresh_status="automatic_refresh_failed"),
    ]).to_csv(tmp_path / "metadata/source_refresh_status.csv", index=False)
    assert _show_source_report(tmp_path) == 0
    out = capsys.readouterr().out
    assert "1 of 2 verified | 1 via BLS bulk files" in out
    assert CES in out and "Incomplete CES history" in out
