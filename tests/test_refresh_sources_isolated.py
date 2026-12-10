"""Independent source refresh must never publish failed cleaner products."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from src.common.config import ProjectConfig, SourceConfig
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

    monkeypatch.setattr("src.refresh_sources.shutil.copy2", fail_restore)
    with pytest.raises(SourceCheckpointError, match="restoration failed"):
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


def test_checkpoint_cleanup_failure_after_success_is_fatal_not_reported_as_retained(tmp_path, monkeypatch):
    config = _config(tmp_path, _source("normal"))
    _write_product(_clean_path(tmp_path, "normal"), 10.0)
    calls = []
    _successful_apis(monkeypatch, calls)
    original_rmtree = __import__("shutil").rmtree

    def fail_checkpoint_cleanup(path, *args, **kwargs):
        if Path(path).parent == tmp_path / "output/refresh/checkpoints":
            raise OSError("checkpoint cleanup denied")
        return original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr("src.refresh_sources.shutil.rmtree", fail_checkpoint_cleanup)
    with pytest.raises(SourceCheckpointError, match="Could not remove checkpoint"):
        refresh_sources_independently(config)
    # Successful clean output remains staged; the fatal controller result stops
    # publication and must not claim that the old clean output was restored.
    assert pd.read_parquet(_clean_path(tmp_path, "normal")).value.iloc[0] == 20.0
    report = pd.read_csv(tmp_path / "metadata/source_refresh_status.csv")
    assert report.clean_refresh_status.iloc[0] == "checkpoint_or_restore_failed"
    assert "checkpoint cleanup denied" in report.clean_refresh_detail.iloc[0]
    assert "retained_previous" not in report.clean_refresh_status.iloc[0]
    assert list((tmp_path / "output/refresh/checkpoints").glob("source_*"))
