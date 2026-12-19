"""The IRS refresh checks historical pairs before admitting any new files."""

from pathlib import Path

import pandas as pd
import pytest
from requests import Response

from src.common.config import ProjectConfig, SourceConfig
from src.common.io import sha256_file
from src.ingestion import irs_migration as irs


HEADER = b"y2_statefips,y2_countyfips,y1_statefips,y1_countyfips,n1,n2,agi\n"
INFLOW = HEADER + b"06,037,96,000,100,200,300\n"
OUTFLOW = HEADER + b"96,000,06,037,90,180,190\n"


@pytest.fixture
def archive(tmp_path, monkeypatch):
    source = SourceConfig(
        source_id="irs_soi_county_migration", provider="IRS", dataset_name="SOI",
        source_page_url=irs.MIGRATION_PAGE, download_url=irs.MIGRATION_PAGE,
        native_frequency="annual", geography_levels=("county",), file_format="csv",
        selected_start_date="2022-01-01", selected_end_date="2023-12-31",
    )
    config = ProjectConfig(
        root=tmp_path, sources=(source,), pipeline={}, verified_at="test",
        variables=(), geographies=(), crosswalk_version="test",
    )
    calls = []
    files = {
        f"county{direction}{token}.csv": (200, data)
        for token in ("2122", "2223")
        for direction, data in (("inflow", INFLOW), ("outflow", OUTFLOW))
    }

    def get(url, **kwargs):
        name = Path(url).name
        calls.append(name)
        response = Response()
        response.status_code, response._content = files[name]
        return response

    monkeypatch.setattr(irs.requests, "get", get)
    monkeypatch.setattr(irs, "_published_targets", lambda start, end: irs._period_targets(
        start, end or source.selected_end_date
    ))

    def run(refresh=True):
        calls.clear()
        return irs.download_irs_soi_county_migration(
            config, source, force=False, start_date=None, end_date=None, refresh_latest=refresh,
        )

    run()
    return run, files, calls, tmp_path / "metadata/raw_file_manifest.csv"


def test_irs_refresh_rechecks_older_corrections_and_unchanged_companions(archive, tmp_path):
    run, files, calls, manifest = archive
    old = pd.read_csv(manifest)
    revised = INFLOW.replace(b"100,200", b"101,202")
    files["countyinflow2122.csv"] = (200, revised)
    result = run()
    assert result["archive_files"] == result["new_files"] == 4
    assert sorted(calls) == sorted(files)
    all_files = pd.read_csv(manifest)
    assert len(all_files) == all_files.relative_path.nunique() == 8
    assert all_files.groupby("irs_batch_id").size().tolist() == [4, 4]
    assert all(sha256_file(tmp_path / row.relative_path) == row.checksum_sha256
               for row in all_files.itertuples())
    assert (tmp_path / old.relative_path.iloc[0]).read_bytes() == INFLOW
    latest = all_files.tail(4).set_index("original_filename")
    assert (tmp_path / latest.loc["countyinflow2122.csv", "relative_path"]).read_bytes() == revised


@pytest.mark.parametrize(("status", "body", "expected"), [
    (404, b"", "not_published"),
    (206, INFLOW, "failed"),
    (200, OUTFLOW, "failed"),
    (200, INFLOW.replace(b"100,", b"bad,"), "failed"),
    (200, b"<html>no data</html>", "rejected_response"),
])
def test_irs_historical_failure_leaves_prior_complete_manifest(archive, tmp_path, status, body, expected):
    run, files, _, manifest = archive
    saved = manifest.read_bytes()
    files["countyinflow2122.csv"] = status, body
    with pytest.raises(RuntimeError, match="archive is incomplete"):
        run()
    assert manifest.read_bytes() == saved
    report = pd.read_csv(tmp_path / "output/coverage/irs_soi_migration_download.csv")
    assert report.download_status.tolist() == [expected, "downloaded", "downloaded", "downloaded"]
    assert all(sha256_file(tmp_path / row.relative_path) == row.checksum_sha256
               for row in pd.read_csv(manifest).itertuples())


def test_irs_download_reuses_only_matching_pairs(archive):
    run, _, calls, manifest = archive
    assert run(refresh=False)["new_files"] == 0
    assert calls == []
    mismatched = pd.read_csv(manifest)
    mismatched.loc[0, "irs_batch_id"] = "other_batch"
    mismatched.to_csv(manifest, index=False)
    assert run(refresh=False)["new_files"] == 2
    assert calls == ["countyinflow2122.csv", "countyoutflow2122.csv"]
    assert pd.read_csv(manifest).tail(2).irs_batch_id.nunique() == 1


def test_irs_default_refresh_rejects_regressing_index(archive, monkeypatch):
    run, _, calls, manifest = archive
    saved = manifest.read_bytes()
    monkeypatch.setattr(irs, "_published_targets", lambda start, end: irs._period_targets(
        start, "2022-12-31"
    ))
    with pytest.raises(RuntimeError, match="regressed"):
        run()
    assert calls == []
    assert manifest.read_bytes() == saved
