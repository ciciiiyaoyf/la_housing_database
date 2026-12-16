"""Verify standalone NMDB receipt, retention and coverage without HTTP calls."""
from datetime import date
import hashlib
from io import BytesIO
import json
from zipfile import ZipFile

import pandas as pd
import pytest
import requests

from src.housing_finance_monthly import nmdb


def _page(end="2013Q3", release="12/30/2013"):
    return (
        '<table><tr><td>Quarterly \u200bData (2013 Q1 - ' + end.replace("Q", "&nbsp;Q") + ')</td></tr>'
        '<tr><td>National</td><td>10/01/2013</td></tr>'
        f'<tr><td>States</td><td><a href="{nmdb.URL}">[CSV]</a></td><td>{release}</td></tr></table>'
    ).encode()


def _csv(quarters=(1, 2, 3)):
    return (
        "GEOID,FREQUENCY,GEOLEVEL,MARKET,SERIESID,YEAR,MONTH,SUPPRESSED,VALUE1,VALUE2\n"
        + "".join(f"CA,Quarterly,State,All Mortgages,TOT_UPB,2013,{3*q},0,{100+q},{100+q}\n"
                  for q in quarters)
        + "OR,Quarterly,State,All Mortgages,TOT_UPB,2013,3,0,89,89\n"
    ).encode()


def _zip(content=None):
    payload = BytesIO()
    with ZipFile(payload, "w") as archive:
        archive.writestr(nmdb.FILENAME.replace(".zip", ".csv"), content or _csv())
    return payload.getvalue()


def _legacy(root):
    path = root / "data/raw/version_a" / nmdb.SOURCE / "manual.csv"
    path.parent.mkdir(parents=True)
    path.write_bytes(_csv((1, 2)))
    manifest = root / "metadata/version_a_raw_file_manifest.csv"
    manifest.parent.mkdir()
    pd.DataFrame([{
        "source_id": nmdb.SOURCE, "source_filename": path.name, "relative_path": path.relative_to(root).as_posix(),
        "retrieved_at": "2013-10-01T00:00:00Z", "release_date": "2013-09-30", "data_vintage": "2013",
        "checksum_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }]).to_csv(manifest, index=False)
    return {file: file.read_bytes() for file in (path, manifest)}


@pytest.fixture
def responses(monkeypatch):
    data = {nmdb.PAGE: _page(), nmdb.URL: _zip()}
    monkeypatch.setattr(nmdb, "_fetch", data.__getitem__)
    return data


def test_first_download_validates_release_and_reuses_immutable_archive(tmp_path, responses):
    assert nmdb.refresh_nmdb(tmp_path) is None
    frame, record = nmdb.load_nmdb(tmp_path)
    assert frame.nmdb_ca_all_mortgages_upb.tolist() == [101, 102, 103]
    assert frame.release_date.eq("2013-12-30").all()
    assert frame.source_vintage.eq("2013Q3").all()
    assert frame.checksum_sha256.eq(hashlib.sha256(responses[nmdb.URL]).hexdigest()).all()
    assert frame.retrieved_at.eq(record["retrieved_at"]).all()
    assert frame.source_filename.eq(nmdb.FILENAME).all()
    archive = tmp_path / record["relative_path"]
    assert archive.read_bytes() == responses[nmdb.URL]
    assert json.loads((archive.parent / "receipt.json").read_text()) == record
    assert nmdb.refresh_nmdb(tmp_path) is None
    assert nmdb.load_nmdb(tmp_path)[1] == record
    assert not (tmp_path / "data/raw/version_a").exists()
    assert not (tmp_path / "metadata").exists()


def test_new_release_keeps_all_vintages_and_rejects_regression(tmp_path, responses):
    old = _legacy(tmp_path)
    assert nmdb.refresh_nmdb(tmp_path) is None
    first = nmdb.load_nmdb(tmp_path)[1]
    responses[nmdb.PAGE] = _page("2013Q4", "03/31/2014")
    responses[nmdb.URL] = _zip(_csv((1, 2, 3, 4)))
    assert nmdb.refresh_nmdb(tmp_path) is None
    assert nmdb.load_nmdb(tmp_path)[0].month.max().date() == date(2013, 12, 31)
    responses[nmdb.PAGE] = _page()
    assert "older release" in nmdb.refresh_nmdb(tmp_path)
    responses[nmdb.PAGE] = _page("2013Q3", "04/01/2014")
    assert "older release" in nmdb.refresh_nmdb(tmp_path)
    assert (tmp_path / first["relative_path"]).exists()
    assert len(list((tmp_path / nmdb.ARCHIVE).glob("*/receipt.json"))) == 2
    assert {file: file.read_bytes() for file in old} == old


@pytest.mark.parametrize("bad", [
    b"unavailable", _zip(_csv((1, 3))), _zip(_csv((1, 2))), _zip(_csv((1, 2, 2))),
    _zip(_csv().replace(b"CA,", b"OR,")),
    _zip(_csv().replace(b"SUPPRESSED", b"UNKNOWN")),
    _zip(_csv().replace(b",0,103,103", b",1,103,103")),
    _zip(_csv().replace(b",103,103", b",0,0")),
    _zip(_csv().replace(b",103,103", b",102,103")),
])
def test_invalid_archive_never_published(tmp_path, responses, bad):
    responses[nmdb.URL] = bad
    with pytest.raises(FileNotFoundError, match="NMDB update failed"):
        nmdb.refresh_nmdb(tmp_path)
    assert not list((tmp_path / nmdb.ARCHIVE).rglob("*"))
    old = _legacy(tmp_path)
    assert "Using verified 2013-09-30 release" in nmdb.refresh_nmdb(tmp_path)
    assert {file: file.read_bytes() for file in old} == old


def test_offline_and_checksum_failure(tmp_path, responses, monkeypatch):
    assert nmdb.refresh_nmdb(tmp_path) is None
    _, record = nmdb.load_nmdb(tmp_path)

    def offline(url):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(nmdb, "_fetch", offline)
    assert "offline" in nmdb.refresh_nmdb(tmp_path)
    assert nmdb.load_nmdb(tmp_path)[1] == record
    (tmp_path / record["relative_path"]).write_bytes(b"corrupt test input")
    with pytest.raises(FileNotFoundError, match="checksum mismatch"):
        nmdb.refresh_nmdb(tmp_path)


def test_corrupt_receipt_cannot_relabel_release(tmp_path, responses):
    assert nmdb.refresh_nmdb(tmp_path) is None
    _, record = nmdb.load_nmdb(tmp_path)
    receipt = (tmp_path / record["relative_path"]).parent / "receipt.json"
    receipt.write_text(json.dumps({**record, "release_date": "2014-09-30"}))
    with pytest.raises(FileNotFoundError, match="Invalid NMDB receipt"):
        nmdb.load_nmdb(tmp_path)
