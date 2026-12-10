"""All-source refresh publishes accepted inputs only after combined validation."""
from dataclasses import replace
import json
from types import SimpleNamespace

import duckdb
import pandas as pd
import pytest

from src.common.config import load_config
from src import pipeline, refresh_all


@pytest.fixture
def candidate_refresh(tmp_path, monkeypatch):
    config = replace(load_config(), root=tmp_path)
    live = tmp_path / config.pipeline["database_path"]
    live.parent.mkdir(parents=True)
    with duckdb.connect(str(live)) as connection:
        connection.execute("CREATE TABLE marker AS SELECT 1 AS value")
    summary = SimpleNamespace(
        run_id="refresh_test", accepted_ids=["zillow_county_zhvi", "regular"],
        action_ids=["unavailable"], failed_ids=["unavailable"], report=pd.DataFrame(),
    )
    calls = []
    monkeypatch.setattr(refresh_all, "load_accepted_zillow_history", lambda *args: None)
    monkeypatch.setattr(refresh_all, "discover_sources", lambda actual, **kwargs: calls.append("discover"))
    monkeypatch.setattr(refresh_all, "refresh_sources_independently", lambda actual: summary)
    monkeypatch.setattr(refresh_all, "build_analytical_outputs", lambda actual: calls.append("harmonize"))

    def build(actual):
        path = actual.root / actual.pipeline["database_path"]
        assert path != live
        with duckdb.connect(str(path)) as connection:
            connection.execute("UPDATE marker SET value=2")
        calls.append("candidate")

    def qa(actual):
        with duckdb.connect(str(live), read_only=True) as connection:
            assert connection.execute("SELECT value FROM marker").fetchone()[0] == 1
        calls.append("qa")
        return pd.DataFrame({"severity": ["error", "warning"], "failure_count": [0, 1]})

    monkeypatch.setattr(refresh_all, "build_database", build)
    monkeypatch.setattr(refresh_all, "run_qa", qa)
    for function, label in [("build_catalog_outputs", "catalog"),
                            ("refresh_variable_metadata", "metadata"), ("export_outputs", "export")]:
        monkeypatch.setattr(refresh_all, function, lambda actual, name=label: calls.append(name))
    return config, live, summary, calls


def test_candidate_replaces_live_only_after_qa_and_exports(candidate_refresh):
    config, live, summary, calls = candidate_refresh
    assert refresh_all.refresh_all_sources(config) is summary
    assert calls == ["discover", "harmonize", "candidate", "qa", "catalog", "metadata", "export"]
    with duckdb.connect(str(live), read_only=True) as connection:
        assert connection.execute("SELECT value FROM marker").fetchone()[0] == 2
    publication = json.loads((config.root / "output/refresh/refresh_test/publication.json").read_text())
    assert publication["published"] is True
    assert publication["status"] == "completed_with_action_required"
    assert publication["failed_sources_retained"] == ["unavailable"]


@pytest.mark.parametrize("failure_stage", ["build_database", "run_qa", "export_outputs"])
def test_failed_combined_build_keeps_live_database(candidate_refresh, monkeypatch, failure_stage):
    config, live, _, _ = candidate_refresh

    def fail(*args):
        raise ValueError("intentional structural failure")

    monkeypatch.setattr(refresh_all, failure_stage, fail)
    with pytest.raises(ValueError, match="structural failure"):
        refresh_all.refresh_all_sources(config)
    with duckdb.connect(str(live), read_only=True) as connection:
        assert connection.execute("SELECT value FROM marker").fetchone()[0] == 1
    publication = json.loads((config.root / "output/refresh/refresh_test/publication.json").read_text())
    assert publication["published"] is False
    assert publication["status"] == "failed"


def test_nonraising_error_summary_still_prevents_publication(candidate_refresh, monkeypatch):
    config, live, _, _ = candidate_refresh
    monkeypatch.setattr(refresh_all, "run_qa", lambda actual: pd.DataFrame(
        {"severity": ["error"], "failure_count": [1]}
    ))
    with pytest.raises(RuntimeError, match="Structural QA"):
        refresh_all.refresh_all_sources(config)
    with duckdb.connect(str(live), read_only=True) as connection:
        assert connection.execute("SELECT value FROM marker").fetchone()[0] == 1


def test_missing_live_database_stops_before_acquisition(candidate_refresh, monkeypatch):
    config, live, _, _ = candidate_refresh
    live.unlink()
    monkeypatch.setattr(refresh_all, "refresh_sources_independently", lambda *args: pytest.fail("No acquisition allowed"))
    with pytest.raises(FileNotFoundError, match="existing accepted"):
        refresh_all.refresh_all_sources(config)


def test_missing_live_zillow_history_cannot_fall_back_to_clean_files(candidate_refresh, monkeypatch):
    config, _, _, calls = candidate_refresh

    def missing_history(*args):
        raise ValueError("No accepted DuckDB history exists")

    monkeypatch.setattr(refresh_all, "load_accepted_zillow_history", missing_history)
    monkeypatch.setattr(refresh_all, "refresh_sources_independently", lambda *args: pytest.fail("No acquisition allowed"))
    with pytest.raises(ValueError, match="accepted DuckDB history"):
        refresh_all.refresh_all_sources(config)
    assert calls == []


@pytest.mark.parametrize("has_actions,expected_exit", [(False, 0), (True, 2)])
def test_default_refresh_uses_one_all_source_workflow(candidate_refresh, monkeypatch, has_actions, expected_exit):
    config, _, summary, _ = candidate_refresh
    summary.action_ids = ["unavailable"] if has_actions else []
    monkeypatch.setattr(pipeline, "load_config", lambda: config)
    monkeypatch.setattr(pipeline, "_run_stage", lambda *args, **kwargs: pytest.fail("No second source-wide clean"))
    calls = []
    monkeypatch.setattr(refresh_all, "refresh_all_sources", lambda actual: calls.append(actual) or summary)
    assert pipeline.main(["--stage", "refresh"]) == expected_exit
    assert calls == [config]
    log = pd.read_csv(config.root / "metadata/pipeline_run_log.csv")
    assert log.iloc[-1]["status"] == ("completed_with_action_required" if has_actions else "succeeded")


def test_interrupted_refresh_is_never_logged_as_success(candidate_refresh, monkeypatch):
    config, live, _, _ = candidate_refresh
    monkeypatch.setattr(pipeline, "load_config", lambda: config)

    def interrupt(actual):
        raise KeyboardInterrupt()

    monkeypatch.setattr(refresh_all, "run_qa", interrupt)
    with pytest.raises(KeyboardInterrupt):
        pipeline.main(["--stage", "refresh"])
    log = pd.read_csv(config.root / "metadata/pipeline_run_log.csv")
    assert log.iloc[-1]["status"] == "failed"
    assert "interrupted" in log.iloc[-1]["error"]
    publication = json.loads((config.root / "output/refresh/refresh_test/publication.json").read_text())
    assert publication["status"] == "failed" and publication["published"] is False
    with duckdb.connect(str(live), read_only=True) as connection:
        assert connection.execute("SELECT value FROM marker").fetchone()[0] == 1


def test_selected_refresh_limits_acquisition_and_publishes_full_candidate(candidate_refresh, monkeypatch):
    config, live, summary, calls = candidate_refresh
    summary.accepted_ids = ["redfin_county_monthly"]
    summary.action_ids = summary.failed_ids = []
    selections = []
    monkeypatch.setattr(
        refresh_all, "discover_sources",
        lambda actual, **kwargs: selections.append(("discover", actual, kwargs)),
    )
    monkeypatch.setattr(
        refresh_all, "refresh_sources_independently",
        lambda actual, **kwargs: selections.append(("refresh", actual, kwargs)) or summary,
    )
    monkeypatch.setattr(
        refresh_all, "load_accepted_zillow_history",
        lambda *args: pytest.fail("County-only refresh must not acquire Zillow history"),
    )
    assert refresh_all.refresh_all_sources(config, source_filter="redfin_county_monthly") is summary
    assert selections == [
        ("discover", config, {"source_filter": "redfin_county_monthly", "offline": False}),
        ("refresh", config, {"source_filter": "redfin_county_monthly"}),
    ]
    assert calls == ["harmonize", "candidate", "qa", "catalog", "metadata", "export"]
    with duckdb.connect(str(live), read_only=True) as connection:
        assert connection.execute("SELECT value FROM marker").fetchone()[0] == 2
    publication = json.loads((config.root / "output/refresh/refresh_test/publication.json").read_text())
    assert publication["source_filter"] == "redfin_county_monthly"
    assert publication["published"] is True and publication["status"] == "succeeded"


def test_selected_refresh_actions_abort_before_harmonization(candidate_refresh, monkeypatch):
    config, live, summary, calls = candidate_refresh
    summary.action_ids = summary.failed_ids = ["redfin_county_monthly"]
    monkeypatch.setattr(refresh_all, "refresh_sources_independently", lambda actual, **kwargs: summary)
    with pytest.raises(RuntimeError, match="Selected-source refresh requires action"):
        refresh_all.refresh_all_sources(config, source_filter="redfin_county_monthly")
    assert calls == ["discover"]
    with duckdb.connect(str(live), read_only=True) as connection:
        assert connection.execute("SELECT value FROM marker").fetchone()[0] == 1
    run_dir = config.root / "output/refresh/refresh_test"
    assert not (run_dir / "candidate.duckdb").exists()
    publication = json.loads((run_dir / "publication.json").read_text())
    assert publication["published"] is False and publication["status"] == "failed"


def test_selected_candidate_failure_keeps_live_database(candidate_refresh, monkeypatch):
    config, live, summary, _ = candidate_refresh
    summary.action_ids = summary.failed_ids = []
    monkeypatch.setattr(refresh_all, "refresh_sources_independently", lambda actual, **kwargs: summary)
    monkeypatch.setattr(refresh_all, "run_qa", lambda actual: pd.DataFrame(
        {"severity": ["error"], "failure_count": [1]}
    ))
    with pytest.raises(RuntimeError, match="Structural QA"):
        refresh_all.refresh_all_sources(config, source_filter="redfin_county_monthly")
    with duckdb.connect(str(live), read_only=True) as connection:
        assert connection.execute("SELECT value FROM marker").fetchone()[0] == 1
    publication = json.loads((config.root / "output/refresh/refresh_test/publication.json").read_text())
    assert publication["published"] is False and publication["status"] == "failed"


@pytest.mark.parametrize("source", ["redfin_county_monthly", "redfin"])
def test_county_refresh_cli_uses_candidate_workflow(candidate_refresh, monkeypatch, source):
    config, _, summary, _ = candidate_refresh
    summary.action_ids = []
    monkeypatch.setattr(pipeline, "load_config", lambda: config)
    monkeypatch.setattr(pipeline, "_run_stage", lambda *args, **kwargs: pytest.fail("No live stage rebuild"))
    calls = []
    monkeypatch.setattr(
        refresh_all, "refresh_all_sources",
        lambda actual, **kwargs: calls.append((actual, kwargs)) or summary,
    )
    assert pipeline.main(["--stage", "refresh", "--source", source]) == 0
    assert calls == [(config, {"source_filter": source})]


@pytest.mark.parametrize("source", ["redfin_county_monthly", "redfin"])
@pytest.mark.parametrize("date_flag", ["--start-date", "--end-date"])
def test_county_refresh_cli_rejects_partial_history(candidate_refresh, monkeypatch, source, date_flag):
    config, _, _, _ = candidate_refresh
    monkeypatch.setattr(pipeline, "load_config", lambda: config)
    monkeypatch.setattr(pipeline, "_run_stage", lambda *args, **kwargs: pytest.fail("No acquisition allowed"))
    monkeypatch.setattr(refresh_all, "refresh_all_sources", lambda *args, **kwargs: pytest.fail("No acquisition allowed"))
    assert pipeline.main(["--stage", "refresh", "--source", source, date_flag, "2026-01-01"]) == 1
    log = pd.read_csv(config.root / "metadata/pipeline_run_log.csv")
    assert "complete successor history" in log.iloc[-1]["error"]


def test_zip_only_refresh_retains_existing_stage_workflow(candidate_refresh, monkeypatch):
    config, _, _, _ = candidate_refresh
    monkeypatch.setattr(pipeline, "load_config", lambda: config)
    monkeypatch.setattr(refresh_all, "refresh_all_sources", lambda *args, **kwargs: pytest.fail("ZIP-only route unchanged"))
    calls = []
    monkeypatch.setattr(
        pipeline, "_run_stage",
        lambda stage, arguments, **kwargs: calls.append((stage, arguments.source, kwargs)),
    )
    assert pipeline.main(["--stage", "refresh", "--source", "redfin_zip_monthly"]) == 0
    assert calls == [(stage, "redfin_zip_monthly", {"refresh_latest": True}) for stage in pipeline.PIPELINE_STAGES]
