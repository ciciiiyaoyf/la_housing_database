"""Independent source refresh must never publish failed cleaner products."""
from __future__ import annotations

from pathlib import Path
import json
import subprocess
import sys
from dataclasses import replace

import duckdb
import pandas as pd
import pytest

from src.common.config import ProjectConfig, SourceConfig
from src.common.transformation_log import record_transformations, transformation_run, transformation_paths
from src.common.source_checkpoint import assert_no_pending_source_checkpoints, recover_source_run
from src.ingestion.refresh import REFRESH_STATUS_COLUMNS, SourceRefreshBlocked, _clean_path
from src.refresh_sources import (
    AcceptedSourceUnavailable, SourceCheckpointError, _Checkpoint,
    _require_retained_source, _safe_generated_path, refresh_sources_independently,
)


def _source(source_id, *, automatic=True):
    return SourceConfig(
        source_id=source_id, provider="Official provider", dataset_name=source_id,
        source_page_url="https://example.gov/source", download_url="https://example.gov/file.csv",
        native_frequency="monthly", geography_levels=("county",), file_format="csv",
        auto_download=automatic, manual_reason="Official provider export required." if not automatic else "",
    )


def _config(root, *sources, holds=None):
    (root / "metadata").mkdir(exist_ok=True)
    return ProjectConfig(
        root=root, verified_at="2026-12-09", sources=tuple(sources),
        pipeline={
            "source_refresh_review_holds": holds or {},
            "source_history_update_policies": {"zillow_county_zhvi": "append_only"},
        }, variables=(), geographies=(), crosswalk_version="test",
    )


def _write_product(path, value=10.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"observation_date": [pd.Timestamp("2026-08-31")], "value": [value]}).to_parquet(path, index=False)


def _report(config, sid, status="new_archive_acquired", blocking=False, action=""):
    row = {
        "source_id": sid, "refresh_status": status, "is_blocking": blocking,
        "action_required": action, "clean_refresh_status": "pending_strict_clean",
        "latest_raw_path": f"data/raw/{sid}/new.csv", "latest_checksum_sha256": "a" * 64,
    }
    pd.DataFrame([row]).reindex(columns=REFRESH_STATUS_COLUMNS).to_csv(
        config.root / "metadata/source_refresh_status.csv", index=False,
    )


def _successful_apis(monkeypatch, calls):
    def acquire(config, *, source_filter, **kwargs):
        calls.append(("acquire", source_filter, kwargs))
        _report(config, source_filter)

    def clean(config, *, source_filter, strict):
        calls.append(("clean", source_filter, strict, config.pipeline["source_history_update_policies"]))
        _write_product(_clean_path(config.root, source_filter), 20.0)

    def verify(config, *, source_filter):
        calls.append(("verify", source_filter))
        path = config.root / "metadata/source_refresh_status.csv"
        report = pd.read_csv(path, dtype=str).fillna("")
        report["clean_refresh_status"] = "verified_no_endpoint_regression"
        report.to_csv(path, index=False)

    monkeypatch.setattr("src.refresh_sources.refresh_latest_sources", acquire)
    monkeypatch.setattr("src.refresh_sources.clean_sources", clean)
    monkeypatch.setattr("src.refresh_sources.verify_refreshed_clean_outputs", verify)


def test_no_hud_token_retains_baseline_without_attempting_download(tmp_path, monkeypatch):
    sid = "hud_usps_ncwm_quarterly"
    config = _config(tmp_path, _source(sid), _source("normal_source"))
    monkeypatch.delenv("HUDUSER_API_TOKEN", raising=False)
    _write_product(_clean_path(tmp_path, sid))
    calls = []
    _successful_apis(monkeypatch, calls)
    result = refresh_sources_independently(config)
    assert result.accepted_ids == ("normal_source",)
    assert result.action_ids == (sid,) and result.failed_ids == ()
    assert all(call[1] == "normal_source" for call in calls)
    assert "No token" in result.report.loc[result.report.source_id == sid, "action_required"].item()
    empty = tmp_path / "no_baseline"
    empty.mkdir()
    with pytest.raises(AcceptedSourceUnavailable):
        refresh_sources_independently(_config(empty, _source(sid)))


def test_all_sources_use_existing_strict_cleaner_and_preserve_each_report(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("normal_source"), _source("zillow_county_zhvi"))
    calls = []
    _successful_apis(monkeypatch, calls)
    result = refresh_sources_independently(config)
    assert result.accepted_ids == ("normal_source", "zillow_county_zhvi")
    assert result.action_ids == result.failed_ids == ()
    assert [(x[0], x[1]) for x in calls] == [
        (stage, sid) for sid in result.accepted_ids for stage in ("acquire", "clean", "verify")
    ]
    for entry in [x for x in calls if x[0] == "clean"]:
        assert entry[2] is True
        assert entry[3]["zillow_county_zhvi"] == "append_only"
    report = pd.read_csv(tmp_path / "metadata/source_refresh_status.csv")
    assert report.source_id.tolist() == list(result.accepted_ids)
    assert report.refresh_run_id.nunique() == 1
    assert report.refresh_run_id.iloc[0] == result.run_id
    assert report.clean_refresh_status.eq("verified_no_endpoint_regression").all()


def test_failed_source_restores_staged_current_but_keeps_attempt_event_history(tmp_path):
    config = _config(tmp_path, _source("permits"))
    event = dict(transformation_id="clean_permits", source_id="permits",
                 output_file="data/clean/permits.parquet", executed_at="2026-12-09T12:00:00Z")
    record_transformations(tmp_path, [event], "cleaning")
    accepted = (tmp_path / "metadata/transformation_log.csv").read_bytes()
    with transformation_run(tmp_path, "attempt_fixture", tmp_path / "output/refresh/fixture/audit"):
        paths = transformation_paths(tmp_path)
        before = paths["current"].read_bytes()
        with pytest.raises(ValueError, match="verification failed"):
            with _Checkpoint(tmp_path, "permits"):
                record_transformations(tmp_path, [event | {"executed_at": "2026-12-10T12:00:00Z"}], "cleaning")
                raise ValueError("verification failed")
        assert paths["current"].read_bytes() == before
        history = pd.read_csv(paths["history"], dtype=str)
        assert len(history) == 2
        assert "attempt_fixture" in set(history.run_id)
        assert set(history.event_status) == {"recorded"}
    assert (tmp_path / "metadata/transformation_log.csv").read_bytes() == accepted


def test_failed_clean_restores_source_artifacts_logs_and_baseline_but_keeps_raw(tmp_path, monkeypatch):
    sid = "redfin_zip_monthly"
    config = _config(tmp_path, _source(sid))
    clean = _clean_path(tmp_path, sid)
    interim = tmp_path / "data/interim/redfin_zip_monthly_observations.parquet"
    _write_product(clean)
    _write_product(interim)
    sidecar = clean.with_suffix(".metadata.json")
    sidecar.write_text('{"version":"accepted"}')
    log = tmp_path / "metadata/transformation_log.csv"
    baseline = tmp_path / "metadata/source_clean_coverage_baseline.csv"
    log.write_bytes(b"accepted transform log\n")
    baseline.write_bytes(b"accepted baseline\n")
    old = {p: p.read_bytes() for p in (clean, interim, sidecar, log, baseline)}
    raw = tmp_path / "data/raw/redfin/new.csv"
    calls = []

    def acquire(config, *, source_filter, **kwargs):
        raw.parent.mkdir(parents=True)
        raw.write_text("new immutable official data")
        _report(config, source_filter)

    def fail_clean(config, **kwargs):
        for path in old:
            path.write_bytes(b"failed new output")
        raise ValueError("structural source error")

    monkeypatch.setattr("src.refresh_sources.refresh_latest_sources", acquire)
    monkeypatch.setattr("src.refresh_sources.clean_sources", fail_clean)
    monkeypatch.setattr("src.refresh_sources.verify_refreshed_clean_outputs", lambda *a, **k: calls.append("verify"))
    result = refresh_sources_independently(config)
    assert result.accepted_ids == ()
    assert result.failed_ids == result.action_ids == (sid,)
    assert calls == []
    for path, original in old.items():
        assert path.read_bytes() == original
    assert raw.read_text() == "new immutable official data"
    row = result.report.iloc[0]
    assert row.refresh_status == "new_archive_acquired"
    assert row.clean_refresh_status == "failed_retained_previous"
    assert "structural source error" in row.clean_refresh_detail
    assert bool(row.is_blocking)


def test_verify_failure_rolls_back_only_current_attempt_after_another_source_succeeds(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("first"), _source("second"))
    for sid in ("first", "second"):
        _write_product(_clean_path(tmp_path, sid))
    log = tmp_path / "metadata/transformation_log.csv"
    log.write_text("accepted\n")
    calls = []
    _successful_apis(monkeypatch, calls)

    def clean(config, *, source_filter, strict):
        _write_product(_clean_path(tmp_path, source_filter), 20.0)
        log.write_text(log.read_text() + source_filter + "\n")

    def verify(config, *, source_filter):
        if source_filter == "second":
            raise SourceRefreshBlocked("endpoint regressed")

    monkeypatch.setattr("src.refresh_sources.clean_sources", clean)
    monkeypatch.setattr("src.refresh_sources.verify_refreshed_clean_outputs", verify)
    result = refresh_sources_independently(config)
    assert result.accepted_ids == ("first",)
    assert result.failed_ids == ("second",)
    assert log.read_text() == "accepted\nfirst\n"
    assert pd.read_parquet(_clean_path(tmp_path, "first")).value.iloc[0] == 20.0
    assert pd.read_parquet(_clean_path(tmp_path, "second")).value.iloc[0] == 10.0


def test_acquisition_failure_does_not_clean_or_erase_failure_evidence(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("automatic"))
    _write_product(_clean_path(tmp_path, "automatic"))
    calls = []

    def fail(config, *, source_filter, **kwargs):
        _report(config, source_filter, "automatic_refresh_failed", True, "Provider unavailable")
        raise SourceRefreshBlocked("Provider unavailable")

    monkeypatch.setattr("src.refresh_sources.refresh_latest_sources", fail)
    monkeypatch.setattr("src.refresh_sources.clean_sources", lambda *a, **k: calls.append("clean"))
    result = refresh_sources_independently(config)
    assert calls == []
    assert result.failed_ids == ("automatic",)
    assert result.report.iloc[0].refresh_status == "automatic_refresh_failed"
    assert result.report.iloc[0].action_required == "Provider unavailable"
    assert pd.read_parquet(_clean_path(tmp_path, "automatic")).value.iloc[0] == 10.0


def test_provider_hold_and_manual_source_are_retained_without_acquisition(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("held"), _source("manual", automatic=False), holds={"held": "Method review required"})
    for sid in ("held", "manual"):
        _write_product(_clean_path(tmp_path, sid))
    monkeypatch.setattr("src.refresh_sources.refresh_latest_sources", lambda *a, **k: pytest.fail("must not download"))
    result = refresh_sources_independently(config)
    assert result.accepted_ids == result.failed_ids == ()
    assert result.action_ids == ("held", "manual")
    assert result.report.clean_refresh_status.eq("retained_previous_not_refreshed").all()
    assert result.report.iloc[0].action_required == "Method review required"


def test_manual_local_file_uses_ordinary_ingestion_path(tmp_path, monkeypatch):
    sid = "census_ahs_2023_ca_table14a"
    config = _config(tmp_path, _source(sid, automatic=False))
    calls = []
    _successful_apis(monkeypatch, calls)
    result = refresh_sources_independently(config, source_filter=sid, local_file="official.csv")
    assert result.accepted_ids == (sid,)
    assert calls[0][2]["local_file"] == "official.csv"


@pytest.mark.parametrize("corrupt", [False, True])
def test_missing_or_unreadable_retained_source_is_fatal_and_report_is_truthful(tmp_path, monkeypatch, corrupt):
    config = _config(tmp_path, _source("manual", automatic=False))
    if corrupt:
        path = _clean_path(tmp_path, "manual")
        path.parent.mkdir(parents=True)
        path.write_bytes(b"not a parquet")
    with pytest.raises(AcceptedSourceUnavailable, match="Restore/provision"):
        refresh_sources_independently(config)
    report = pd.read_csv(tmp_path / "metadata/source_refresh_status.csv")
    assert report.clean_refresh_status.iloc[0] == "accepted_data_unavailable"
    assert "No readable accepted" in report.detail.iloc[0]


def test_failed_initial_clean_removes_new_output_and_stops_without_claiming_retention(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("new_source"))
    calls = []
    _successful_apis(monkeypatch, calls)

    def fail(config, *, source_filter, strict):
        _write_product(_clean_path(tmp_path, source_filter))
        raise ValueError("bad new source")

    monkeypatch.setattr("src.refresh_sources.clean_sources", fail)
    with pytest.raises(AcceptedSourceUnavailable):
        refresh_sources_independently(config)
    assert not _clean_path(tmp_path, "new_source").exists()
    assert pd.read_csv(tmp_path / "metadata/source_refresh_status.csv").clean_refresh_status.iloc[0] == "accepted_data_unavailable"


def test_missing_fallback_does_not_skip_later_sources_or_hide_causes(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("offline"), _source("works"), _source("manual", automatic=False),
                     _source("fails_cleaning"), _source("last"))
    calls = []
    _successful_apis(monkeypatch, calls)

    def acquire(config, *, source_filter, **options):
        if source_filter == "offline":
            _report(config, source_filter, "automatic_refresh_failed", True, "Provider unavailable")
            raise SourceRefreshBlocked("Inspect the source report")
        _report(config, source_filter)

    def clean(config, *, source_filter, strict):
        _write_product(_clean_path(config.root, source_filter))
        if source_filter == "fails_cleaning":
            raise ValueError("bad schema")

    monkeypatch.setattr("src.refresh_sources.refresh_latest_sources", acquire)
    monkeypatch.setattr("src.refresh_sources.clean_sources", clean)
    with pytest.raises(AcceptedSourceUnavailable, match="offline, manual, fails_cleaning"):
        refresh_sources_independently(config)
    report = pd.read_csv(tmp_path / "metadata/source_refresh_status.csv").set_index("source_id")
    assert report.clean_refresh_status.tolist() == [
        "accepted_data_unavailable", "verified_no_endpoint_regression", "accepted_data_unavailable",
        "accepted_data_unavailable", "verified_no_endpoint_regression",
    ]
    assert "Provider unavailable" in report.loc["offline", "action_required"]
    assert "offline.parquet" in report.loc["offline", "action_required"]
    assert "bad schema" in report.loc["fails_cleaning", "detail"]
    assert "Official provider export required" in report.loc["manual", "detail"]
    assert not _clean_path(tmp_path, "fails_cleaning").exists()
    assert calls == [("verify", "works"), ("verify", "last")]
    saved = tmp_path / "output/refresh" / report.refresh_run_id.iloc[0] / "source_refresh_status.csv"
    assert saved.read_bytes() == (tmp_path / "metadata/source_refresh_status.csv").read_bytes()


def test_failed_hsh_download_restores_active_inventory_and_continues(tmp_path, monkeypatch):
    sid = "hsh_county_quarterly_reports"
    config = _config(tmp_path, _source(sid), _source("other"))
    _write_product(_clean_path(tmp_path, sid))
    _write_product(_clean_path(tmp_path, sid).with_name("reports.parquet"))
    folder = tmp_path / "output/qa/hsh_quarterly_reports"
    folder.mkdir(parents=True)
    active = [folder / name for name in ("inventory.json", "inventory.csv")]
    for path in active:
        path.write_text("previous inventory")
    calls = []
    _successful_apis(monkeypatch, calls)

    def acquire(config, *, source_filter, **kwargs):
        if source_filter == sid:
            for path in active:
                path.write_text("incomplete inventory")
            (folder / "inventory_attempt.json").write_text("download evidence")
            raise ValueError("missing PDF")
        _report(config, source_filter)

    monkeypatch.setattr("src.refresh_sources.refresh_latest_sources", acquire)
    result = refresh_sources_independently(config)
    assert result.accepted_ids == ("other",)
    assert result.failed_ids == (sid,)
    assert all(path.read_text() == "previous inventory" for path in active)
    assert (folder / "inventory_attempt.json").read_text() == "download evidence"


def test_hdis_empty_canonical_table_requires_both_nonempty_native_products(tmp_path):
    config = _config(tmp_path, _source("ca_hdis_system_performance"))
    path = _clean_path(tmp_path, "ca_hdis_system_performance")
    path.parent.mkdir(parents=True)
    pd.DataFrame(columns=["value"]).to_parquet(path)
    for part in ("native", "dictionary"):
        _write_product(tmp_path / "data/interim" / f"ca_hdis_system_performance_{part}.parquet")
    _require_retained_source(config, "ca_hdis_system_performance")
    (tmp_path / "data/interim/ca_hdis_system_performance_dictionary.parquet").unlink()
    with pytest.raises(AcceptedSourceUnavailable):
        _require_retained_source(config, "ca_hdis_system_performance")


def test_hsh_directory_is_restored_on_interrupt_and_interrupt_propagates(tmp_path):
    cache = tmp_path / "data/interim/hsh_quarterly_reports"
    cache.mkdir(parents=True)
    original = cache / "selected_flow_qa.json"
    original.write_text("accepted")
    with pytest.raises(KeyboardInterrupt):
        with _Checkpoint(tmp_path, "hsh_county_quarterly_reports"):
            original.write_text("failed")
            (cache / "new_artifact.txt").write_text("unaccepted")
            raise KeyboardInterrupt()
    assert original.read_text() == "accepted"
    assert not (cache / "new_artifact.txt").exists()


def test_restore_guard_never_allows_raw_or_unrelated_files(tmp_path):
    for path in (tmp_path / "data/raw/source.csv", tmp_path / "metadata/raw_file_manifest.csv", tmp_path.parent / "outside.txt"):
        with pytest.raises(SourceCheckpointError, match="non-generated"):
            _safe_generated_path(tmp_path, path)


def test_malformed_provider_hold_is_fatal_before_any_acquisition(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("normal"), holds={"not_configured": "review"})
    monkeypatch.setattr("src.refresh_sources.refresh_latest_sources", lambda *a, **k: pytest.fail("must not acquire"))
    with pytest.raises(ValueError, match="Unknown source_refresh_review_holds"):
        refresh_sources_independently(config)


def test_malformed_history_policy_is_fatal_before_any_acquisition(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("normal"))
    config.pipeline["source_history_update_policies"] = {"zillow_county_zhvi": "replace"}
    monkeypatch.setattr("src.refresh_sources.refresh_latest_sources", lambda *a, **k: pytest.fail("must not acquire"))
    with pytest.raises(ValueError, match="Unsupported source history update policy"):
        refresh_sources_independently(config)


def test_acquisition_error_before_report_write_replaces_not_started_action(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("normal"))
    _write_product(_clean_path(tmp_path, "normal"))

    def fail(*args, **kwargs):
        raise OSError("request failed before status write")

    monkeypatch.setattr("src.refresh_sources.refresh_latest_sources", fail)
    result = refresh_sources_independently(config)
    row = result.report.iloc[0]
    assert row.refresh_status == "automatic_refresh_failed"
    assert "request failed before status write" in row.action_required
    assert "did not reach" not in row.action_required


def test_restore_failure_is_fatal_and_preserves_recovery_checkpoint(tmp_path, monkeypatch):
    _write_product(_clean_path(tmp_path, "normal"))
    checkpoint = _Checkpoint(tmp_path, "normal")

    def fail_restore(*args, **kwargs):
        raise OSError("restore destination unavailable")

    monkeypatch.setattr("src.common.source_checkpoint.shutil.copy2", fail_restore)
    with pytest.raises(SourceCheckpointError, match="restoration incomplete"):
        with checkpoint:
            _write_product(_clean_path(tmp_path, "normal"), 20.0)
            raise ValueError("cleaning failed")
    assert checkpoint.directory.is_dir()
    assert any(checkpoint.directory.iterdir())


def test_local_file_requires_one_supported_source_before_acquisition(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("normal"))
    monkeypatch.setattr("src.refresh_sources.refresh_latest_sources", lambda *a, **k: pytest.fail("must not acquire"))
    with pytest.raises(ValueError, match="one explicitly selected"):
        refresh_sources_independently(config, local_file="official.csv")


def test_successful_source_keeps_backups_pending_until_combined_publication(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("normal"))
    _write_product(_clean_path(tmp_path, "normal"), 10.0)
    calls = []
    _successful_apis(monkeypatch, calls)
    result = refresh_sources_independently(config)
    assert pd.read_parquet(_clean_path(tmp_path, "normal")).value.iloc[0] == 20.0
    receipt = json.loads(next((tmp_path/"output/refresh/checkpoints").glob("source_*/receipt.json")).read_text())
    assert receipt["status"] == "source_completed_pending_publication"
    assert receipt["run_id"] == result.run_id
    entry = next(row for row in receipt["entries"] if row["path"] == "data/clean/normal.parquet")
    assert pd.read_parquet(tmp_path/entry["backup_path"]).value.iloc[0] == 10.0
    with pytest.raises(SourceCheckpointError, match="Pending source checkpoints"):
        assert_no_pending_source_checkpoints(tmp_path, tmp_path/"database/housing.duckdb")


def test_hard_killed_clean_cannot_be_retained_on_next_acquisition_failure(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("normal"))
    path = _clean_path(tmp_path, "normal")
    _write_product(path, 10.0)
    run = "refresh_hard_exit"
    script = ("import os\nfrom pathlib import Path\nimport pandas as pd\n"
              "from src.refresh_sources import _Checkpoint\n"
              f"root=Path({str(tmp_path)!r})\n"
              f"with _Checkpoint(root,'normal',run_id={run!r}):\n"
              f"    pd.DataFrame({{'observation_date':[pd.Timestamp('2026-08-31')],'value':[10.1]}}).to_parquet(Path({str(path)!r}),index=False)\n"
              "    os._exit(42)\n")
    completed = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1])
    assert completed.returncode == 42
    assert pd.read_parquet(path).value.iloc[0] == 10.1
    calls = []
    def unavailable(*args, **kwargs):
        calls.append("acquisition")
        raise SourceRefreshBlocked("Provider unavailable")
    monkeypatch.setattr("src.refresh_sources.refresh_latest_sources", unavailable)
    with pytest.raises(SourceCheckpointError, match="Pending source checkpoints"):
        refresh_sources_independently(config)
    assert calls == []  # the same-shape replacement cannot become a retained baseline
    plan = recover_source_run(tmp_path, tmp_path/"database/housing.duckdb", run)
    assert not plan["applied"] and pd.read_parquet(path).value.iloc[0] == 10.1
    recovered = recover_source_run(tmp_path, tmp_path/"database/housing.duckdb", run, apply=True)
    assert recovered["applied"] and pd.read_parquet(path).value.iloc[0] == 10.0
    quarantined = list((tmp_path/"output/refresh/checkpoints").glob("source_*/rejected/*.parquet"))
    assert len(quarantined) == 1
    assert pd.read_parquet(quarantined[0]).value.iloc[0] == 10.1
    assert_no_pending_source_checkpoints(tmp_path, tmp_path/"database/housing.duckdb")


def test_combined_failure_recovery_reverses_sources_and_preserves_attempt_history(tmp_path):
    _config(tmp_path, _source("first"), _source("second"))
    baseline = tmp_path/"metadata/source_clean_coverage_baseline.csv"
    baseline.write_text("original baseline\n")
    raw = tmp_path/"data/raw/fixture/provider.csv"
    raw.parent.mkdir(parents=True)
    raw.write_text("immutable fixture archive")
    for sid in ["first", "second"]:
        _write_product(_clean_path(tmp_path, sid), 10.0)
    run = "refresh_combined_failed"
    event = dict(transformation_id="clean", source_id="first", output_file="data/clean/first.parquet", executed_at="2026-12-09T00:00:00Z")
    record_transformations(tmp_path, [event], "cleaning")
    with transformation_run(tmp_path, run, tmp_path/"output/refresh"/run/"audit"):
        before = transformation_paths(tmp_path)["current"].read_bytes()
        for sid in ["first", "second"]:
            with _Checkpoint(tmp_path, sid, run_id=run):
                _write_product(_clean_path(tmp_path, sid), 20.0)
                baseline.write_text(sid + " new baseline\n")
                record_transformations(tmp_path, [event | {"source_id": sid, "executed_at": "2026-12-10T00:00:00Z"}], "cleaning")
        history = transformation_paths(tmp_path)["history"].read_bytes()
    plan = recover_source_run(tmp_path, tmp_path/"database/housing.duckdb", run)
    assert plan["restoration_order"] == ["second", "first"]
    recover_source_run(tmp_path, tmp_path/"database/housing.duckdb", run, apply=True)
    assert baseline.read_text() == "original baseline\n"
    for sid in ["first", "second"]:
        assert pd.read_parquet(_clean_path(tmp_path, sid)).value.iloc[0] == 10.0
    assert (tmp_path/"output/refresh"/run/"audit/transformation_log.csv").read_bytes() == before
    assert (tmp_path/"output/refresh"/run/"audit/transformation_history.csv").read_bytes() == history
    assert raw.read_text() == "immutable fixture archive"


def test_committed_source_run_is_allowed_and_can_never_be_rolled_back(tmp_path):
    _config(tmp_path, _source("normal"))
    run = "refresh_committed"
    with _Checkpoint(tmp_path, "normal", run_id=run):
        _write_product(_clean_path(tmp_path, "normal"), 20.0)
    database = tmp_path/"database/housing.duckdb"
    database.parent.mkdir()
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE SCHEMA metadata")
        connection.execute("CREATE TABLE metadata.transformation_publications(publication_id VARCHAR,source_run_id VARCHAR)")
        connection.execute("INSERT INTO metadata.transformation_publications VALUES ('other_audit_run',?)", [run])
    assert assert_no_pending_source_checkpoints(tmp_path, database)["pending_source_runs_proven_committed"] == [run]
    with pytest.raises(SourceCheckpointError, match="rollback is prohibited"):
        recover_source_run(tmp_path, database, run, apply=True)
    assert pd.read_parquet(_clean_path(tmp_path, "normal")).value.iloc[0] == 20.0


def test_corrupt_backup_blocks_whole_run_before_any_restore(tmp_path):
    _config(tmp_path, _source("normal"))
    path = _clean_path(tmp_path, "normal")
    _write_product(path, 10.0)
    with _Checkpoint(tmp_path, "normal", run_id="bad_backup") as checkpoint:
        _write_product(path, 20.0)
    record = json.loads(checkpoint.receipt_path.read_text())
    entry = next(row for row in record["entries"] if row["path"].endswith("normal.parquet"))
    (tmp_path/entry["backup_path"]).write_bytes(b"tampered backup")
    with pytest.raises(SourceCheckpointError, match="backup checksum"):
        recover_source_run(tmp_path, tmp_path/"database/housing.duckdb", "bad_backup", apply=True)
    assert pd.read_parquet(path).value.iloc[0] == 20.0


@pytest.mark.parametrize("qa_fails", [False, True])
def test_actual_all_source_publication_proves_or_blocks_checkpoint_reuse(tmp_path, monkeypatch, qa_fails):
    from src import refresh_all

    config = _config(tmp_path, _source("normal"))
    config = replace(config, pipeline={**config.pipeline, "database_path": "database/housing.duckdb"})
    live = tmp_path / "database/housing.duckdb"
    live.parent.mkdir()
    with duckdb.connect(str(live)) as connection:
        connection.execute("CREATE TABLE marker AS SELECT 10.0 AS value")
    clean = _clean_path(tmp_path, "normal")
    _write_product(clean)
    calls = []
    _successful_apis(monkeypatch, calls)
    for name in ("discover_sources", "build_analytical_outputs", "build_catalog_outputs",
                 "refresh_variable_metadata", "export_outputs"):
        monkeypatch.setattr(refresh_all, name, lambda *args, **kwargs: None)

    def build(actual):
        candidate = actual.root / actual.pipeline["database_path"]
        assert candidate != live
        with duckdb.connect(str(candidate)) as connection:
            connection.execute("UPDATE marker SET value=?", [float(pd.read_parquet(clean).value.iloc[0])])

    monkeypatch.setattr(refresh_all, "build_database", build)
    monkeypatch.setattr(refresh_all, "run_qa", lambda actual: pd.DataFrame({
        "severity": ["error"], "failure_count": [int(qa_fails)]}))
    if qa_fails:
        with pytest.raises(RuntimeError, match="Structural QA"):
            refresh_all.refresh_all_sources(config)
    else:
        summary = refresh_all.refresh_all_sources(config)
    receipt_path = next((tmp_path/"output/refresh/checkpoints").glob("source_*/receipt.json"))
    receipt = json.loads(receipt_path.read_text())
    run_id = receipt["run_id"]
    assert receipt["status"] == "source_completed_pending_publication"
    assert pd.read_parquet(clean).value.iloc[0] == 20.0
    with duckdb.connect(str(live), read_only=True) as connection:
        assert connection.execute("SELECT value FROM marker").fetchone()[0] == (10.0 if qa_fails else 20.0)
    if qa_fails:
        calls.clear()
        with pytest.raises(SourceCheckpointError, match="Pending source checkpoints"):
            refresh_all.refresh_all_sources(config)
        assert calls == []
        recover_source_run(tmp_path, live, run_id, apply=True)
        assert pd.read_parquet(clean).value.iloc[0] == 10.0
        assert_no_pending_source_checkpoints(tmp_path, live)
    else:
        assert summary.run_id == run_id
        assert assert_no_pending_source_checkpoints(tmp_path, live)["pending_source_runs_proven_committed"] == [run_id]
        with pytest.raises(SourceCheckpointError, match="rollback is prohibited"):
            recover_source_run(tmp_path, live, run_id, apply=True)
