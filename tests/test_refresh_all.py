"""All-source refresh publishes accepted inputs only after combined validation."""
from dataclasses import replace
import json
from types import SimpleNamespace

import duckdb
import pandas as pd
import pytest

from src.common.config import load_config
from src.common.transformation_log import record_transformations
from src.common.audit_publication import AuditMirrorPublicationError, restore_audit_mirrors
from src import pipeline, refresh_all


def test_refresh_preserves_only_exact_accepted_manifest_matches(tmp_path):
    from src.database.build import _retain_fact_lineage

    facts = tmp_path / "fact.parquet"
    keys = dict(source_id="zillow_county_zhvi", data_vintage="v1", retrieved_at="ts",
                source_filename="source.csv", checksum_sha256="a" * 64)
    original = dict(**keys, relative_path="data/raw/sample.csv", ingestion_status="downloaded")
    prior = pd.DataFrame([original, dict(original, retrieved_at="earlier")])
    latest = pd.DataFrame([dict(original, data_vintage="v2", relative_path="data/raw/new.csv")])
    pd.DataFrame([keys, keys]).rename(columns={"data_vintage": "source_vintage"}).to_parquet(facts)
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA raw; CREATE TABLE raw.file_manifest AS SELECT * FROM prior")
        merged = _retain_fact_lineage(con, latest, facts)
        assert merged.data_vintage.tolist() == ["v2", "v1"]
        assert merged.relative_path.tolist() == ["data/raw/new.csv", "data/raw/sample.csv"]
        assert merged.ingestion_status.tolist() == ["downloaded", "retained_from_accepted_database"]
        pd.testing.assert_frame_equal(_retain_fact_lineage(con, merged, facts), merged)
        con.execute("INSERT INTO raw.file_manifest SELECT * FROM prior")
        with pytest.raises(ValueError, match="Ambiguous stored manifest"):
            _retain_fact_lineage(con, latest, facts)
    assert not (tmp_path / "data/raw").exists()


@pytest.mark.parametrize("partial", [False, True])
def test_append_only_rebuild_retains_finance_from_live_not_partial_local_files(tmp_path, partial):
    from src.database.housing_finance import (
        VERSION_B_OBSERVATIONS, VERSION_B_LINEAGE, VERSION_B_LA_VIEW,
        VERSION_C_OBSERVATIONS, VERSION_C_LINEAGE, VERSION_C_LATEST_LA_VIEW,
    )

    live, candidate = tmp_path / "live.duckdb", tmp_path / "candidate.duckdb"
    for path in (live, candidate):
        with duckdb.connect(str(path)) as con:
            con.execute("CREATE SCHEMA analytics; CREATE SCHEMA metadata")
            if path == candidate:
                con.execute(f"CREATE TABLE {VERSION_C_OBSERVATIONS} AS SELECT 99 AS incomplete")
                continue
            for table in (VERSION_B_OBSERVATIONS, VERSION_C_OBSERVATIONS):
                con.execute(f"CREATE TABLE {table} AS SELECT '06037' county_fips, "
                            "DATE '2025-01-01' + i::INT information_cutoff_date, i AS value FROM range(2) t(i)")
            con.execute(f"CREATE TABLE {VERSION_B_LINEAGE} AS SELECT 'b' AS reference_id")
            if not partial:
                con.execute(f"CREATE TABLE {VERSION_C_LINEAGE} AS SELECT 'c' AS reference_id")

    if partial:
        with pytest.raises(ValueError, match="Incomplete accepted finance"):
            refresh_all.retain_accepted_finance(live, candidate)
        return
    counts = refresh_all.retain_accepted_finance(live, candidate)
    assert counts == {VERSION_B_OBSERVATIONS: 2, VERSION_B_LINEAGE: 1,
                      VERSION_C_OBSERVATIONS: 2, VERSION_C_LINEAGE: 1}
    with duckdb.connect(str(candidate), read_only=True) as con:
        assert con.execute(f"SELECT value FROM {VERSION_C_LATEST_LA_VIEW}").fetchall() == [(1,)]
        assert con.execute(f"SELECT count(*) FROM {VERSION_B_LA_VIEW}").fetchone() == (2,)
        assert con.execute(f"SELECT * FROM {VERSION_C_LINEAGE}").fetchone() == ("c",)


@pytest.fixture
def candidate_refresh(tmp_path, monkeypatch):
    config = replace(load_config(), root=tmp_path)
    live = tmp_path / config.pipeline["database_path"]
    live.parent.mkdir(parents=True)
    with duckdb.connect(str(live)) as connection:
        connection.execute("CREATE TABLE marker AS SELECT 1 AS value")
        connection.execute("CREATE SCHEMA analytics")
        connection.execute("""CREATE TABLE analytics.fact_housing_observation(
            source_id VARCHAR, variable_id VARCHAR, geo_id VARCHAR, observation_date DATE,
            unit VARCHAR, value DOUBLE, source_filename VARCHAR, checksum_sha256 VARCHAR,
            source_vintage VARCHAR, retrieved_at VARCHAR)""")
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
    assert publication["revisions"]["observations"]["revised"] == 0
    assert (config.root / publication["revisions"]["directory"] / "variables.csv").exists()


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


def test_rejected_build_restores_clean_and_final_parquets(candidate_refresh, monkeypatch):
    config, live, summary, _ = candidate_refresh
    clean = config.root / "data/clean/zillow_zip_zhvi.parquet"
    panel = config.root / "data/final/zip_monthly_panel.parquet"
    new_table = panel.with_name("nine_constructions.parquet")
    for path in (clean, panel):
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"value": [1.0]}).to_parquet(path)
    before = [p.read_bytes() for p in (clean, panel)]

    def prepare(settings):
        with refresh_all._Checkpoint(settings.root, "zillow_zip_zhvi"):
            pd.DataFrame({"value": [2.0]}).to_parquet(clean)
        return summary

    def rebuild(settings):
        for path in (panel, new_table):
            pd.DataFrame({"value": [2.0]}).to_parquet(path)

    def reject(settings):
        assert pd.read_parquet(clean).equals(pd.read_parquet(panel))
        raise ValueError("Rejected candidate")

    monkeypatch.setattr(refresh_all, "refresh_sources_independently", prepare)
    monkeypatch.setattr(refresh_all, "build_analytical_outputs", rebuild)
    monkeypatch.setattr(refresh_all, "run_qa", reject)
    with pytest.raises(ValueError, match="Rejected candidate"):
        refresh_all.refresh_all_sources(config)
    assert [p.read_bytes() for p in (clean, panel)] == before
    assert not new_table.exists()
    refresh_all.assert_no_pending_source_checkpoints(config.root, live)


def test_replaced_cleaning_method_retires_only_its_current_pointer(tmp_path):
    def event(sid, method):
        return {"source_id": sid, "transformation_id": method, "executed_at": "2026-12-01T00:00:00Z"}
    record_transformations(tmp_path, [event("a", "old"), event("b", "old")], "cleaning")
    record_transformations(tmp_path, [event("a", "panel")], "harmonization")
    current = record_transformations(tmp_path, [event("a", "rebuild")], "cleaning",
                                     replaced_source_ids={"a", "b"})
    assert set(zip(current.source_id, current.transformation_id)) == {
        ("a", "rebuild"), ("b", "old"), ("a", "panel"),
    }
    assert len(pd.read_csv(tmp_path / "metadata/transformation_history.csv")) == 4


def test_zillow_release_qa_rejects_mixed_vintage_and_stale_parquet(tmp_path):
    from src.cleaning.common import OBSERVATION_COLUMNS
    from src.validation.qa import _zillow_release_failures

    sid = "zillow_zip_zori_smoothed_sa"
    config = SimpleNamespace(root=tmp_path, pipeline={
        "database_path": "check.duckdb", "source_history_update_policies": {sid: "latest_verified_history"},
    })
    frame = pd.DataFrame({
        "source_id": sid, "geo_id": "ZIP_91011", "variable_id": "zori_smoothed_sa",
        "observation_date": pd.to_datetime(["2026-08-31", "2026-11-30"]),
        "value": [4332.42557, 4600.0], "source_filename": "current.csv",
        "retrieved_at": "2026-12-16T16:00:00Z", "source_vintage": "2026-12-16",
        "checksum_sha256": "a" * 64,
    }).reindex(columns=OBSERVATION_COLUMNS)
    clean = tmp_path / f"data/clean/{sid}.parquet"
    fact = tmp_path / "data/final/fact_housing_observation.parquet"
    for path in (clean, fact):
        path.parent.mkdir(parents=True)
        frame.to_parquet(path, index=False)
    with duckdb.connect(str(tmp_path / "check.duckdb")) as con:
        con.execute("CREATE SCHEMA clean; CREATE SCHEMA analytics")
        for name in (f"clean.{sid}", "analytics.fact_housing_observation"):
            con.execute(f"CREATE TABLE {name} AS SELECT * FROM read_parquet(?)", [str(clean)])
    assert _zillow_release_failures(config).empty
    frame.loc[0, "value"] = 6746.805556
    frame.to_parquet(clean, index=False)
    assert "clean Parquet" in _zillow_release_failures(config).iloc[0].detail
    with duckdb.connect(str(tmp_path / "check.duckdb")) as con:
        con.execute("UPDATE analytics.fact_housing_observation SET source_filename='old.csv' "
                    "WHERE observation_date = '2026-08-31'")
    assert "one complete release" in _zillow_release_failures(config).iloc[0].detail


def test_changed_retained_month_stops_publication(candidate_refresh, monkeypatch):
    config, live, summary, calls = candidate_refresh
    summary.retained_county_months = ("2015-04",)

    def checked_rows(settings, period):
        assert period == "2015-04"
        return pd.DataFrame({"original": [settings.root / settings.pipeline["database_path"] == live]})

    monkeypatch.setattr("src.cleaning.bps_history.load_accepted_county_month", checked_rows)
    with pytest.raises(RuntimeError, match="Retained county permits changed"):
        refresh_all.refresh_all_sources(config)
    assert "qa" not in calls
    with duckdb.connect(str(live), read_only=True) as connection:
        assert connection.execute("SELECT value FROM marker").fetchone()[0] == 1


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


def test_zip_only_refresh_uses_the_same_validated_candidate_workflow(candidate_refresh, monkeypatch):
    config, _, summary, _ = candidate_refresh
    summary.action_ids = []
    monkeypatch.setattr(pipeline, "load_config", lambda: config)
    calls = []
    monkeypatch.setattr(refresh_all, "refresh_all_sources", lambda actual, **kwargs: calls.append((actual, kwargs)) or summary)
    monkeypatch.setattr(
        pipeline, "_run_stage",
        lambda *args, **kwargs: pytest.fail("No unvalidated live-stage refresh"),
    )
    assert pipeline.main(["--stage", "refresh", "--source", "redfin_zip_monthly"]) == 0
    assert calls == [(config, {"source_filter": "redfin_zip_monthly"})]


def test_source_and_build_audit_remain_staged_until_database_publication(candidate_refresh, monkeypatch):
    config, live, summary, _ = candidate_refresh
    old = dict(transformation_id="proxy", source_id="permits", output_file="panel.parquet",
               executed_at="2026-01-01T00:00:00+00:00", description="accepted previous build")
    record_transformations(config.root, [old], stage="harmonization")
    paths = [config.root/"metadata"/name for name in ["transformation_log.csv", "transformation_history.csv"]]
    before = [path.read_bytes() for path in paths]
    def source(actual):
        record_transformations(actual.root, [old | {"transformation_id": "clean", "executed_at": "2026-02-01T00:00:00+00:00"}], stage="cleaning")
        assert [path.read_bytes() for path in paths] == before
        return summary
    monkeypatch.setattr(refresh_all, "refresh_sources_independently", source)
    def fail_qa(actual):
        assert [path.read_bytes() for path in paths] == before
        raise RuntimeError("candidate failed QA")
    monkeypatch.setattr(refresh_all, "run_qa", fail_qa)
    with pytest.raises(RuntimeError, match="candidate failed"):
        refresh_all.refresh_all_sources(config)
    assert [path.read_bytes() for path in paths] == before
    with duckdb.connect(str(live), read_only=True) as con:
        assert con.execute("SELECT value FROM marker").fetchone()[0] == 1


def test_postcommit_mirror_failure_does_not_claim_database_rollback(candidate_refresh, monkeypatch):
    config, live, summary, _ = candidate_refresh
    def fail(*args):
        raise AuditMirrorPublicationError("simulated mirror recovery required")
    monkeypatch.setattr(refresh_all, "restore_audit_mirrors", fail)
    with pytest.raises(AuditMirrorPublicationError, match="recovery required"):
        refresh_all.refresh_all_sources(config)
    result = json.loads((config.root/"output/refresh/refresh_test/publication.json").read_text())
    assert result["published"] is True
    assert result["status"] == "published_audit_mirror_recovery_required"
    with duckdb.connect(str(live), read_only=True) as con:
        assert con.execute("SELECT value FROM marker").fetchone()[0] == 2
        assert con.execute("SELECT count(*) FROM metadata.transformation_publication").fetchone()[0] == 1
    restore_audit_mirrors(config.root, live)


def test_selected_source_acquisition_options_reach_one_candidate_workflow(candidate_refresh, monkeypatch):
    config, _, summary, _ = candidate_refresh
    summary.action_ids = []
    seen = []
    monkeypatch.setattr(refresh_all, "refresh_sources_independently", lambda actual, **kwargs: seen.append(kwargs) or summary)
    monkeypatch.setattr(refresh_all, "build_analytical_outputs", lambda *args: seen.append(args[1:]))
    refresh_all.refresh_all_sources(config, source_filter="census_bps_county", start_date="2000-01-01", local_file="official.txt")
    assert seen == [{"source_filter": "census_bps_county", "start_date": "2000-01-01", "local_file": "official.txt"}, ()]


@pytest.mark.parametrize("change", ["missing", "stale"])
def test_unrecovered_accepted_mirrors_stop_before_source_acquisition(candidate_refresh, monkeypatch, change):
    config, live, _, calls = candidate_refresh
    refresh_all.refresh_all_sources(config)
    path = config.root/"metadata/transformation_history.csv"
    if change == "missing":
        path.unlink()
    else:
        path.write_bytes(path.read_bytes() + b"unaccepted newer local entry\n")
    calls.clear()
    monkeypatch.setattr(refresh_all, "discover_sources", lambda *args, **kwargs: pytest.fail("No source discovery before recovery"))
    monkeypatch.setattr(refresh_all, "refresh_sources_independently", lambda *args, **kwargs: pytest.fail("No source acquisition before recovery"))
    with pytest.raises(RuntimeError, match="--recover-mirrors"):
        refresh_all.refresh_all_sources(config)
    assert calls == []
    with duckdb.connect(str(live), read_only=True) as con:
        assert con.execute("SELECT value FROM marker").fetchone()[0] == 2


def test_unsupported_audit_configuration_stops_before_acquisition(candidate_refresh, monkeypatch):
    config, _, _, calls = candidate_refresh
    config = replace(config, pipeline={**config.pipeline, "transformation_audit": {"history_policy": "replace_history"}})
    monkeypatch.setattr(refresh_all, "discover_sources", lambda *args, **kwargs: pytest.fail("No acquisition with unknown audit policy"))
    with pytest.raises(ValueError, match="Unsupported transformation_audit policy"):
        refresh_all.refresh_all_sources(config)
    assert calls == []


def test_unvalidated_existing_build_requires_new_qa_before_republication(candidate_refresh, monkeypatch):
    config, live, summary, calls = candidate_refresh
    refresh_all.refresh_all_sources(config)
    summary.run_id = "refresh_revalidation"
    with duckdb.connect(str(live)) as con:
        con.execute("DROP TABLE metadata.transformation_publication")
    checked = []
    def new_qa(actual):
        checked.append(actual.pipeline["database_path"])
        assert str(live) != str(actual.pipeline["database_path"])
        return pd.DataFrame({"severity": ["error"], "failure_count": [0]})
    monkeypatch.setattr(refresh_all, "run_qa", new_qa)
    refresh_all.refresh_all_sources(config)
    assert len(checked) == 1
    result = json.loads((config.root/"output/refresh/refresh_revalidation/publication.json").read_text())
    assert result["audit_preflight"]["status"] == "unvalidated_existing_build"
    assert result["audit_preflight"]["legacy_bootstrap"] is False
    assert result["published"] is True and result["qa_error_checks"] == 0
    with duckdb.connect(str(live), read_only=True) as con:
        assert con.execute("SELECT count(*) FROM metadata.transformation_publications").fetchone()[0] == 2
