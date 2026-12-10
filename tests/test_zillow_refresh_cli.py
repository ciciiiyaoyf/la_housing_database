"""Supported refresh commands route the four active Zillow sources together."""
from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from src import pipeline, system_refresh
from src.cleaning.zillow_history import validate_zillow_refresh_dates, zillow_history_policy
from src.common.config import load_config


ZILLOW_SOURCES = (
    "zillow_county_zhvi",
    "zillow_zip_zhvi",
    "zillow_county_zori_smoothed_sa",
    "zillow_zip_zori_smoothed_sa",
)


def test_zillow_group_selects_exactly_four_active_append_only_sources():
    config = load_config()
    selected = config.selected_sources("zillow")
    assert tuple(source.source_id for source in selected) == ZILLOW_SOURCES
    assert all(source.enabled and source.auto_download for source in selected)
    assert all(zillow_history_policy(config, source.source_id) == "append_only" for source in selected)
    assert not set(ZILLOW_SOURCES).intersection(config.pipeline.get("source_refresh_review_holds", {}))
    for source in selected:
        assert config.selected_sources(source.source_id) == (source,)
    assert {source.source_id for source in config.selected_sources("redfin")} == {
        "redfin_county_monthly", "redfin_zip_monthly",
    }
    assert set(ZILLOW_SOURCES).issubset({source.source_id for source in config.selected_sources()})


@pytest.fixture
def staged_zillow_refresh(tmp_path, monkeypatch):
    config = replace(load_config(), root=tmp_path)
    monkeypatch.setattr(pipeline, "load_config", lambda: config)
    monkeypatch.setattr(pipeline, "configure_logging", lambda *args: logging.getLogger(__name__))
    calls = []

    def discover(actual_config, source_filter, offline):
        assert actual_config is config
        assert source_filter == "zillow" and offline is False
        calls.append("discover")

    def acquire(actual_config, *, source_filter, start_date, end_date, local_file):
        assert actual_config is config
        assert tuple(source.source_id for source in actual_config.selected_sources(source_filter)) == ZILLOW_SOURCES
        assert start_date is end_date is local_file is None
        calls.append("acquire")
        return [{"source_id": source_id} for source_id in ZILLOW_SOURCES], [], pd.DataFrame()

    def clean(actual_config, source_filter, vintage, *, strict):
        assert actual_config is config
        assert source_filter == "zillow" and vintage is None and strict is True
        calls.append("clean")

    def verify(actual_config, *, source_filter):
        assert actual_config is config and source_filter == "zillow"
        calls.append("verify")

    monkeypatch.setattr(pipeline, "discover_sources", discover)
    monkeypatch.setattr(pipeline, "refresh_latest_sources", acquire)
    monkeypatch.setattr(pipeline, "sync_source_metadata", lambda actual_config: calls.append("sync"))
    monkeypatch.setattr(pipeline, "clean_sources", clean)
    monkeypatch.setattr(pipeline, "verify_refreshed_clean_outputs", verify)
    for function, label in (
        ("build_analytical_outputs", "harmonize"),
        ("build_database", "database"),
        ("run_qa", "validate"),
        ("build_catalog_outputs", "catalog"),
        ("export_outputs", "export"),
    ):
        monkeypatch.setattr(pipeline, function, lambda *args, name=label: calls.append(name))
    return config, calls


def test_general_zillow_refresh_uses_real_stage_routing_and_shared_build_once(staged_zillow_refresh):
    config, calls = staged_zillow_refresh
    assert pipeline.main(["--stage", "refresh", "--source", "zillow"]) == 0
    assert calls == [
        "discover", "acquire", "sync", "clean", "verify",
        "harmonize", "database", "validate", "catalog", "export",
    ]
    log = pd.read_csv(config.root / "metadata/pipeline_run_log.csv")
    assert log.loc[0, "source_filter"] == "zillow"
    assert log.loc[0, "status"] == "succeeded"
    assert bool(log.loc[0, "refresh_latest"])


def test_zillow_refresh_clean_failure_stops_before_database_publication(staged_zillow_refresh, monkeypatch):
    config, calls = staged_zillow_refresh

    def fail_clean(*args, **kwargs):
        raise ValueError("Zillow accepted-history contract failed")

    monkeypatch.setattr(pipeline, "clean_sources", fail_clean)
    assert pipeline.main(["--stage", "refresh", "--source", "zillow"]) == 1
    assert calls == ["discover", "acquire", "sync"]
    log = pd.read_csv(config.root / "metadata/pipeline_run_log.csv")
    assert log.loc[0, "status"] == "failed"
    assert "accepted-history contract failed" in log.loc[0, "error"]


def test_integrated_zillow_refresh_forwards_group_and_preserves_finance(tmp_path: Path, monkeypatch):
    config = replace(load_config(), root=tmp_path)
    database = tmp_path / config.pipeline["database_path"]
    database.parent.mkdir(parents=True)
    with duckdb.connect(str(database)):
        pass
    metadata = tmp_path / "metadata"
    metadata.mkdir()
    pd.DataFrame({"source_id": ZILLOW_SOURCES, "action_required": [""] * 4}).to_csv(
        metadata / "source_refresh_status.csv", index=False,
    )
    calls = []
    monkeypatch.setattr(system_refresh, "load_config", lambda: config)
    monkeypatch.setattr(system_refresh, "verify_version_a_freeze", lambda root: calls.append("freeze"))
    monkeypatch.setattr(
        system_refresh, "general_pipeline_main",
        lambda arguments: calls.append(("general", arguments)) or 0,
    )
    monkeypatch.setattr(
        system_refresh, "monthly_finance_main",
        lambda *args: pytest.fail("Zillow-only refresh must retain B/C when both skip flags are set"),
    )
    monkeypatch.setattr(
        system_refresh, "_existing_c_cutoff",
        lambda *args: pytest.fail("Skipped finance C must not inspect or recreate a cutoff"),
    )
    for function in ("build_database", "build_catalog_outputs", "refresh_variable_metadata", "run_qa", "export_outputs"):
        monkeypatch.setattr(system_refresh, function, lambda *args, name=function: calls.append(name))

    assert system_refresh.main(["--source", "zillow", "--skip-version-b", "--skip-version-c"]) == 0
    assert calls == [
        "freeze",
        ("general", ["--stage", "refresh", "--log-level", "INFO", "--source", "zillow"]),
        "build_database", "build_catalog_outputs", "refresh_variable_metadata", "run_qa", "export_outputs",
        "freeze",
    ]
    log = pd.read_csv(metadata / "system_refresh_run_log.csv")
    assert log.loc[0, "source_filter"] == "zillow"
    assert log.loc[0, "status"] == "succeeded"
    assert bool(log.loc[0, "general_completed"])
    assert bool(log.loc[0, "integrated_completed"])
    assert not bool(log.loc[0, "version_b_rebuilt"])
    assert not bool(log.loc[0, "version_c_rebuilt"])
    assert log.loc[0, "version_c_action"] == "skipped"
    assert log.loc[0, "action_required_count"] == 0


@pytest.fixture(scope="module")
def project_config():
    return load_config()


@pytest.mark.parametrize("source_filter", [None, "zillow", *ZILLOW_SOURCES])
@pytest.mark.parametrize("bound", ["start_date", "end_date"])
def test_append_refresh_date_guard_covers_group_individual_and_all(project_config, source_filter, bound):
    dates = {"start_date": None, "end_date": None, bound: "2026-01-01"}
    with pytest.raises(ValueError, match="would truncate accepted history"):
        validate_zillow_refresh_dates(project_config, source_filter, **dates)


def test_append_refresh_date_guard_without_bounds_needs_no_config_attributes():
    # Existing callers and lightweight fixtures without bounds remain unchanged.
    validate_zillow_refresh_dates(object(), "zillow", None, None)


@pytest.mark.parametrize("source_filter", [None, "zillow", "zillow_zip_zhvi"])
@pytest.mark.parametrize("flag", ["--start-date", "--end-date"])
def test_general_zillow_date_bounds_fail_before_any_acquisition_or_output(
    tmp_path, monkeypatch, project_config, source_filter, flag,
):
    monkeypatch.setattr(pipeline, "load_config", lambda: replace(project_config, root=tmp_path))
    calls = []
    monkeypatch.setattr(pipeline, "ensure_directories", lambda *args: calls.append("directories"))
    monkeypatch.setattr(pipeline, "_run_stage", lambda *args, **kwargs: calls.append("stage"))
    arguments = ["--stage", "refresh", flag, "2026-01-01"]
    if source_filter is not None:
        arguments += ["--source", source_filter]
    with pytest.raises(SystemExit) as error:
        pipeline.main(arguments)
    assert error.value.code == 2
    assert calls == []
    assert not (tmp_path / "metadata/pipeline_run_log.csv").exists()


@pytest.mark.parametrize("source_filter", [None, "zillow", "zillow_county_zori_smoothed_sa"])
@pytest.mark.parametrize("flag", ["--start-date", "--end-date"])
@pytest.mark.parametrize("check_only", [False, True])
def test_integrated_zillow_date_bounds_fail_in_preflight_before_database_or_download(
    tmp_path, monkeypatch, project_config, source_filter, flag, check_only,
):
    monkeypatch.setattr(system_refresh, "load_config", lambda: replace(project_config, root=tmp_path))
    calls = []
    for function in (
        "_check_database_access", "verify_version_a_freeze", "general_pipeline_main",
        "monthly_finance_main", "build_database",
    ):
        monkeypatch.setattr(system_refresh, function, lambda *args, name=function: calls.append(name))
    arguments = [flag, "2026-01-01", "--skip-version-b", "--skip-version-c"]
    if source_filter is not None:
        arguments += ["--source", source_filter]
    if check_only:
        arguments += ["--check"]
    assert system_refresh.main(arguments) == 1
    assert calls == []
    if not check_only:
        log = pd.read_csv(tmp_path / "metadata/system_refresh_run_log.csv")
        assert log.loc[0, "status"] == "failed"
        assert "would truncate accepted history" in log.loc[0, "error"]


@pytest.mark.parametrize("flag", ["--start-date", "--end-date"])
def test_date_bounds_keep_existing_behavior_for_other_selected_source(
    tmp_path, monkeypatch, project_config, flag,
):
    config = replace(project_config, root=tmp_path)
    monkeypatch.setattr(pipeline, "load_config", lambda: config)
    monkeypatch.setattr(pipeline, "configure_logging", lambda *args: logging.getLogger(__name__))
    calls = []

    def stage(stage_name, arguments, *, refresh_latest):
        assert refresh_latest is True
        assert arguments.source == "fred_fedfunds"
        assert getattr(arguments, flag.removeprefix("--").replace("-", "_")) == "2026-01-01"
        calls.append(stage_name)

    monkeypatch.setattr(pipeline, "_run_stage", stage)
    assert pipeline.main([
        "--stage", "refresh", "--source", "fred_fedfunds", flag, "2026-01-01",
    ]) == 0
    assert calls == list(pipeline.PIPELINE_STAGES)

    monkeypatch.setattr(system_refresh, "load_config", lambda: config)
    monkeypatch.setattr(system_refresh, "_check_database_access", lambda *args: None)
    monkeypatch.setattr(system_refresh, "verify_version_a_freeze", lambda *args: None)
    assert system_refresh.main([
        "--check", "--source", "fred_fedfunds", flag, "2026-01-01",
        "--skip-version-b", "--skip-version-c",
    ]) == 0
