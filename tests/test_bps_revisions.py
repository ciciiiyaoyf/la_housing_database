"""Exercise the real period selection and archival path with local responses."""

from dataclasses import replace
from datetime import datetime, timezone
import hashlib
from types import SimpleNamespace

import pandas as pd
import pytest
import requests

from src.common.config import load_config
from src.common.io import source_archive_paths
from src.ingestion import bps_archive
from src.ingestion.bps_revisions import checked_this_quarter


def _payload(token: str, county: bool, units: int = 1) -> bytes:
    area = ["06", "037", "4", "9", "Los Angeles"] if county else ["06", "4", "9", "California"]
    row = [token, *area, *([str(units)] * 24)]
    return ("Survey,FIPS\nDate,State\n" + ",".join(row) + "\n").encode()


@pytest.mark.parametrize("county", [True, False])
def test_monthly_revisions_retry_only_unverified_history_and_last_24(tmp_path, county, monkeypatch):
    default = load_config()
    source_id = "census_bps_county" if county else "census_bps_state"
    source, = default.selected_sources(source_id)
    config = replace(default, root=tmp_path, pipeline={
        "download_chunk_bytes": 512,
        "census_bps": {
            "archive_start_date": "2015-01-01",
            "retained_county_months": {"2015-04": {
                "checksum_sha256": hashlib.sha256(_payload("201504", True)).hexdigest(),
            }},
            "download_workers": 1,
        },
    })
    calls = []
    reject = set()

    def get(url, **kwargs):
        token = "20" + url[-9:-5]
        calls.append(token)
        response = requests.Response()
        response.status_code = 200
        response._content_consumed = True
        response._content = (b"<title>Request Rejected</title>" if token in reject
                             else _payload(token, county))
        return response

    monkeypatch.setattr(bps_archive, "_session", lambda: SimpleNamespace(get=get))
    monkeypatch.setattr(bps_archive, "_latest_published_period", lambda _: pd.Period("2017-07"))

    def run(**kwargs):
        calls.clear()
        return bps_archive.download_bps_archive(
            config, source, force=False, start_date=None, refresh_latest=True, **kwargs
        )

    # An explicit bounded selection can establish evidence only for the actual
    # periods retrieved. A cumulative coverage report is never a completion flag.
    assert run(end_date="2015-05-31")["archive_files"] == 5
    reject.add("201506")
    today = datetime.now(timezone.utc).date().isoformat()
    with pytest.raises(RuntimeError, match="2015-06"):
        run(end_date=today)
    assert len(calls) == 26
    reject.clear()
    result = run(end_date=today)
    assert result["new_files"] == 25
    assert calls[0] == "201506"
    assert calls[1:] == list(pd.period_range("2015-08", "2017-07", freq="M").strftime("%Y%m"))
    assert run(end_date=None)["new_files"] == 24
    assert calls[0] == "201508"
    assert calls[-1] == "201707"
    checks = pd.read_csv(tmp_path / "output/coverage/bps_revision_checks.csv", dtype=str)
    assert len(checks) == 31
    assert checks.download_status.value_counts().to_dict() == {"downloaded": 24, "reused": 7}
    protected = checks.loc[checks.revision_check.eq("protected"), "archive_period"]
    assert protected.tolist() == (["2015-04"] if county else [])
    assert len(source_archive_paths(tmp_path, source_id)) == 31
    assert len(list((tmp_path / "data/raw/census_bps").glob("*.txt"))) == 5 + 26 + 25 + 24


def test_receipt_requires_current_utc_quarter_exact_url_and_accepted_download():
    now = datetime(2026, 7, 1, 1, tzinfo=timezone.utc)
    url = "https://www2.census.gov/econ/bps/State/st2001c.txt"
    record = dict(ingestion_status="downloaded", retrieved_at="2026-07-01T00:00Z", download_url=url)
    assert checked_this_quarter(record, url, now)
    for changes in [
        dict(ingestion_status="rejected_response"),
        dict(ingestion_status="recovered_after_interrupted_batch"),
        dict(download_url=url.replace("2001", "2002")),
        dict(retrieved_at="2026-07-01T00:45:00+01:00"),
        dict(retrieved_at="2026-07-01T01:00:01Z"),
        dict(retrieved_at="invalid"),
    ]:
        assert not checked_this_quarter({**record, **changes}, url, now)


def test_conflicting_protected_bytes_are_rejected_and_excluded_on_recovery(tmp_path, monkeypatch):
    defaults = load_config()
    source, = defaults.selected_sources("census_bps_county")
    config = replace(defaults, root=tmp_path)
    target, = bps_archive._targets(source, "2015-04-01", "2015-04-30")
    response = requests.Response()
    response.status_code = 200
    response._content_consumed = True
    response._content = _payload("201504", True, units=2)
    monkeypatch.setattr(bps_archive._session(), "get", lambda *args, **kwargs: response)
    record, result = bps_archive._download_one(config, source, target, tmp_path)
    assert result["download_status"] == record["ingestion_status"] == "rejected_response"
    assert "Manual review" in result["detail"]
    assert bps_archive._recover_unmanifested_files(config, source, tmp_path) == 1
    assert not source_archive_paths(tmp_path, source.source_id)
