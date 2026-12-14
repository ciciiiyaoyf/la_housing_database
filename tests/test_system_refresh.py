from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
import duckdb

from src.common.config import ProjectConfig
from src.system_refresh import _check_database_access, _existing_c_cutoff, _source_actions, main
from src.common.transformation_log import record_transformations, transformation_run
from src.common.audit_publication import embed_audit, restore_audit_mirrors, verify_audit_mirrors


def _config(root: Path) -> ProjectConfig:
    (root / "database").mkdir(exist_ok=True)
    with duckdb.connect(str(root / "database/housing.duckdb")):
        pass
    (root / "config").mkdir(exist_ok=True)
    (root / "config/version_b_monthly_hist.yaml").write_text(
        "output_path: data/final/housing_finance_monthly_hist.parquet\n"
        "lineage_output_path: data/final/housing_finance_monthly_hist_lineage.parquet\n",
        encoding="utf-8",
    )
    (root / "config/version_c_monthly_rt.yaml").write_text(
        "output_root: data/final/housing_finance_monthly_rt\n"
        "lineage_output_root: data/final/housing_finance_monthly_rt_lineage\n",
        encoding="utf-8",
    )
    return ProjectConfig(
        root=root,
        verified_at="2026-08-24",
        sources=(),
        pipeline={"database_path": "database/housing.duckdb"},
        variables=(),
        geographies=(),
        crosswalk_version="test",
    )


def test_system_refresh_runs_general_then_b_c_and_integrated_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []
    monkeypatch.setattr("src.system_refresh.load_config", lambda: _config(tmp_path))
    monkeypatch.setattr(
        "src.system_refresh.verify_version_a_freeze",
        lambda root: calls.append(("freeze", root)),
    )
    monkeypatch.setattr(
        "src.system_refresh.general_pipeline_main",
        lambda argv: calls.append(("general", tuple(argv))) or 0,
    )
    monkeypatch.setattr(
        "src.system_refresh.monthly_finance_main",
        lambda version, argv: calls.append((version, tuple(argv))) or 0,
    )
    monkeypatch.setattr(
        "src.system_refresh.build_database",
        lambda config: calls.append("database"),
    )
    monkeypatch.setattr(
        "src.system_refresh.run_qa", lambda config: calls.append("qa") or pd.DataFrame({"severity": ["error"], "failure_count": [0]})
    )
    monkeypatch.setattr(
        "src.system_refresh.build_catalog_outputs",
        lambda config: calls.append("catalog"),
    )
    monkeypatch.setattr(
        "src.system_refresh.export_outputs",
        lambda config: calls.append("export"),
    )
    monkeypatch.setattr(
        "src.system_refresh.refresh_variable_metadata",
        lambda config: calls.append("metadata"),
    )

    result = main(["--information-cutoff", "2026-08-24"])

    assert result == 0
    assert calls[1] == ("general", ("--stage", "refresh", "--log-level", "INFO"))
    assert calls[2] == ("B", ("--stage", "all"))
    assert calls[3] == (
        "C",
        ("--stage", "all", "--information-cutoff", "2026-08-24"),
    )
    assert calls[4:9] == ["database", "catalog", "metadata", "qa", "export"]
    assert calls[-1][0] == "freeze"
    log = pd.read_csv(tmp_path / "metadata" / "system_refresh_run_log.csv")
    assert log.loc[0, "status"] == "succeeded"
    assert log.loc[0, "version_a_action"] == "verified_frozen_not_rebuilt"
    assert bool(log.loc[0, "integrated_completed"])
    assert log.loc[0, "version_c_action"] == "built_new_cutoff"


def test_system_refresh_stops_before_finance_when_general_refresh_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    finance_calls: list[object] = []
    monkeypatch.setattr("src.system_refresh.load_config", lambda: _config(tmp_path))
    monkeypatch.setattr("src.system_refresh.verify_version_a_freeze", lambda root: None)
    monkeypatch.setattr("src.system_refresh.general_pipeline_main", lambda argv: 1)
    monkeypatch.setattr(
        "src.system_refresh.monthly_finance_main",
        lambda *args: finance_calls.append(args) or 0,
    )

    result = main(["--information-cutoff", "2026-08-24"])

    assert result == 1
    assert finance_calls == []
    log = pd.read_csv(tmp_path / "metadata" / "system_refresh_run_log.csv")
    assert log.loc[0, "status"] == "failed"
    assert "General source refresh" in log.loc[0, "error"]
    assert not bool(log.loc[0, "general_completed"])
    assert not bool(log.loc[0, "version_b_rebuilt"])
    assert not bool(log.loc[0, "version_c_rebuilt"])
    assert log.loc[0, "version_c_action"] == "not_started"


@pytest.mark.parametrize("qa_errors", [0, 1])
def test_integrated_finance_audit_and_database_commit_together(successful_refresh, monkeypatch, qa_errors):
    config = successful_refresh
    live = config.root / "database/housing.duckdb"
    with duckdb.connect(str(live)) as con:
        con.execute("CREATE TABLE fixture_marker AS SELECT 1 AS value")
    event = dict(transformation_id="fixture_clean", source_id="fixture",
                 output_file="fixture.parquet", executed_at="2026-12-09T12:00:00Z")
    record_transformations(config.root, [event], "cleaning")
    current = config.root / "metadata/transformation_log.csv"
    accepted_log = current.read_bytes()

    def finance(version, args):
        record_transformations(config.root, [event | {"transformation_id": "fixture_"+version,
            "executed_at": "2026-12-10T12:00:00Z"}], "finance_"+version)
        assert current.read_bytes() == accepted_log
        return 0

    def build(candidate_config):
        path = candidate_config.root / candidate_config.pipeline["database_path"]
        assert path != live
        with duckdb.connect(str(path)) as con:
            con.execute("UPDATE fixture_marker SET value=2")

    monkeypatch.setattr("src.system_refresh.monthly_finance_main", finance)
    monkeypatch.setattr("src.system_refresh.build_database", build)
    monkeypatch.setattr("src.system_refresh.run_qa", lambda actual: pd.DataFrame(
        {"severity": ["error"], "failure_count": [qa_errors]}))
    assert main([]) == (1 if qa_errors else 0)
    with duckdb.connect(str(live), read_only=True) as con:
        assert con.execute("SELECT value FROM fixture_marker").fetchone()[0] == (1 if qa_errors else 2)
        if not qa_errors:
            assert con.execute("SELECT count(*) FROM metadata.transformation_history").fetchone()[0] == 3
    if qa_errors:
        assert current.read_bytes() == accepted_log
    else:
        assert verify_audit_mirrors(config.root, live)["matches_accepted_database"]


def test_system_refresh_rejects_timestamp_cutoff() -> None:
    with pytest.raises(SystemExit):
        main(["--information-cutoff", "2026-08-24T12:00:00Z"])


@pytest.fixture
def successful_refresh(tmp_path, monkeypatch):
    config = _config(tmp_path)
    monkeypatch.setattr("src.system_refresh.load_config", lambda: config)
    monkeypatch.setattr("src.system_refresh.verify_version_a_freeze", lambda root: None)
    monkeypatch.setattr("src.system_refresh.general_pipeline_main", lambda argv: 0)
    for name in ("build_database", "build_catalog_outputs", "refresh_variable_metadata", "run_qa", "export_outputs"):
        monkeypatch.setattr(f"src.system_refresh.{name}", lambda config: None)
    monkeypatch.setattr("src.system_refresh.run_qa", lambda config: pd.DataFrame({"severity": ["error"], "failure_count": [0]}))
    monkeypatch.setattr("src.system_refresh.monthly_finance_main", lambda *args: 0)
    return config


def test_same_cutoff_is_validated_and_reused_without_overwriting(successful_refresh, monkeypatch):
    config = successful_refresh
    cutoff = "2026-08-24"
    partition = config.root / "data/final/housing_finance_monthly_rt" / f"information_cutoff_date={cutoff}"
    partition.mkdir(parents=True)
    marker = partition / "_COMPLETE.json"
    marker.write_text("existing immutable fixture", encoding="utf-8")
    calls = []
    monkeypatch.setattr(
        "src.system_refresh.monthly_finance_main",
        lambda version, argv: calls.append((version, argv)) or 0,
    )
    assert main(["--information-cutoff", cutoff]) == 0
    assert calls[-1] == ("C", ["--stage", "validate", "--information-cutoff", cutoff])
    assert marker.read_text(encoding="utf-8") == "existing immutable fixture"
    log = pd.read_csv(config.root / "metadata/system_refresh_run_log.csv")
    assert not bool(log.loc[0, "version_c_rebuilt"])
    assert log.loc[0, "version_c_action"] == "validated_existing_cutoff"


def test_manual_release_actions_have_nonzero_exit_and_truthful_completion(successful_refresh, monkeypatch):
    config = successful_refresh
    monkeypatch.setattr("src.system_refresh._source_actions", lambda *args: ["manual_source: check newest official release"])
    assert main([]) == 2
    log = pd.read_csv(config.root / "metadata/system_refresh_run_log.csv")
    assert log.loc[0, "status"] == "completed_with_action_required"
    assert bool(log.loc[0, "integrated_completed"])
    assert log.loc[0, "action_required_count"] == 1


def test_failed_existing_c_validation_stops_integrated_publication(successful_refresh, monkeypatch):
    config = successful_refresh
    published = []
    monkeypatch.setattr("src.system_refresh._existing_c_cutoff", lambda *args: True)
    monkeypatch.setattr("src.system_refresh.monthly_finance_main", lambda version, argv: 1 if version == "C" else 0)
    monkeypatch.setattr("src.system_refresh.build_database", lambda config: published.append(True))
    assert main([]) == 1
    assert published == []
    log = pd.read_csv(config.root / "metadata/system_refresh_run_log.csv")
    assert bool(log.loc[0, "version_b_rebuilt"])
    assert not bool(log.loc[0, "version_c_rebuilt"])
    assert not bool(log.loc[0, "integrated_completed"])


def test_check_does_not_download_or_rebuild(successful_refresh, monkeypatch):
    calls = []
    monkeypatch.setattr("src.system_refresh.general_pipeline_main", lambda argv: calls.append(argv) or 0)
    assert main(["--check"]) == 0
    assert calls == []
    assert not (successful_refresh.root / "metadata/system_refresh_run_log.csv").exists()


def test_report_shows_only_problem_sources_and_opens_no_database(successful_refresh, monkeypatch, capsys):
    root = successful_refresh.root
    monkeypatch.setattr("src.system_refresh._preflight", lambda *a: pytest.fail("No database access"))
    monkeypatch.setattr("src.system_refresh.general_pipeline_main", lambda *a: pytest.fail("No downloads"))
    path = root / "metadata/source_refresh_status.csv"
    path.parent.mkdir(exist_ok=True)
    pd.DataFrame([
        dict(source_id="works", clean_refresh_status="new_clean_output_verified"),
        dict(source_id="missing", dataset_name="County estimates", refresh_status="automatic_refresh_failed",
             clean_refresh_status="failed_retained_previous", action_required="Provider unreachable"),
    ]).to_csv(path, index=False)
    assert main(["--report"]) == 0
    out = capsys.readouterr().out
    assert "1 of 2 verified" in out and "works" not in out
    assert "missing (County estimates)" in out and "Provider unreachable" in out
    assert not (root / "metadata/system_refresh_run_log.csv").exists()


@pytest.mark.parametrize("current", [True, False])
def test_failed_refresh_reports_only_current_source_errors(successful_refresh, monkeypatch, capsys, current):
    config = successful_refresh
    def general(argv):
        stamp = pd.Timestamp.now(tz="UTC") if current else pd.Timestamp("2020-01-01", tz="UTC")
        path = config.root / "metadata/source_refresh_status.csv"
        path.parent.mkdir(exist_ok=True)
        pd.DataFrame([dict(source_id="hdis", dataset_name="HDIS", attempted_at=stamp.isoformat(),
                           refresh_status="automatic_refresh_failed", clean_refresh_status="accepted_data_unavailable",
                           detail="Provider changed the schema. No readable accepted source product is available.",
                           clean_refresh_detail="data/clean/hdis.parquet")]).to_csv(path, index=False)
        return 1
    monkeypatch.setattr("src.system_refresh.general_pipeline_main", general)
    assert main([]) == 1
    err = capsys.readouterr().err
    assert ("Provider changed the schema" in err) == current
    log = pd.read_csv(config.root / "metadata/system_refresh_run_log.csv")
    assert log.loc[0, "action_required_count"] == int(current)


def test_missing_database_is_not_created_by_preflight(tmp_path):
    config = _config(tmp_path)
    path = tmp_path / "database/housing.duckdb"
    path.unlink()
    with pytest.raises(FileNotFoundError, match="existing database"):
        _check_database_access(config)
    assert not path.exists()


def test_read_only_connection_blocks_refresh_before_network(successful_refresh, monkeypatch):
    config = successful_refresh
    calls = []
    monkeypatch.setattr("src.system_refresh.general_pipeline_main", lambda argv: calls.append(argv) or 0)
    with duckdb.connect(str(config.root / "database/housing.duckdb"), read_only=True):
        assert main([]) == 1
    assert calls == []
    log = pd.read_csv(config.root / "metadata/system_refresh_run_log.csv")
    assert ".quit" in log.loc[0, "error"]


def test_general_action_required_continues_integrated_refresh_and_finance(successful_refresh, monkeypatch):
    config = successful_refresh
    calls = []
    monkeypatch.setattr("src.system_refresh.general_pipeline_main", lambda argv: 2)
    monkeypatch.setattr("src.system_refresh._source_actions", lambda *args: ["held_source: accepted history retained"])
    monkeypatch.setattr("src.system_refresh.monthly_finance_main", lambda version, argv: calls.append(version) or 0)
    monkeypatch.setattr("src.system_refresh.build_database", lambda actual_config: calls.append("database"))
    assert main([]) == 2
    assert calls == ["B", "C", "database"]
    log = pd.read_csv(config.root / "metadata/system_refresh_run_log.csv")
    assert bool(log.loc[0, "general_completed"])
    assert bool(log.loc[0, "integrated_completed"])
    assert log.loc[0, "general_exit_code"] == 2
    assert log.loc[0, "status"] == "completed_with_action_required"
    assert "held_source" in log.loc[0, "action_required_detail"]


def test_general_action_required_without_details_cannot_be_reported_as_success(successful_refresh, monkeypatch, capsys):
    config = successful_refresh
    monkeypatch.setattr("src.system_refresh.general_pipeline_main", lambda argv: 2)
    monkeypatch.setattr("src.system_refresh._source_actions", lambda *args: [])
    assert main([]) == 2
    log = pd.read_csv(config.root / "metadata/system_refresh_run_log.csv")
    assert log.loc[0, "action_required_count"] == 1
    assert "Detailed source actions were not available" in log.loc[0, "action_required_detail"]
    assert log.loc[0, "status"] == "completed_with_action_required"
    output = capsys.readouterr()
    assert "general sources: completed_with_action_required" in output.out
    assert "unresolved updates retained their accepted data" in output.err


@pytest.mark.parametrize("skip_flags,expected_b,expected_c,action_count", [
    ([], "retained_pending_input_policy", "retained_pending_input_policy", 2),
    (["--skip-version-b"], "skipped", "retained_pending_input_policy", 1),
    (["--skip-version-c"], "retained_pending_input_policy", "skipped", 1),
    (["--skip-version-b", "--skip-version-c"], "skipped", "skipped", 0),
])
def test_append_only_zillow_automatically_retains_incompatible_finance_inputs(
    successful_refresh, monkeypatch, capsys, skip_flags, expected_b, expected_c, action_count,
):
    config = successful_refresh
    config.pipeline["source_history_update_policies"] = {"zillow_county_zhvi": "append_only"}
    calls = []
    monkeypatch.setattr("src.system_refresh.general_pipeline_main", lambda argv: calls.append("general") or 0)
    monkeypatch.setattr(
        "src.system_refresh.monthly_finance_main",
        lambda *args: pytest.fail("Raw finance loader cannot apply the accepted Zillow history policy"),
    )
    monkeypatch.setattr(
        "src.system_refresh._existing_c_cutoff",
        lambda *args: pytest.fail("Retained or skipped C must not inspect/rebuild a cutoff"),
    )
    for function in ("build_database", "build_catalog_outputs", "refresh_variable_metadata", "run_qa", "export_outputs"):
        monkeypatch.setattr(f"src.system_refresh.{function}", lambda actual_config, name=function: calls.append(name))
    assert main(skip_flags) == (2 if action_count else 0)
    assert calls[0] == "general"
    if action_count:
        assert "build_database" not in calls
    assert calls == ["general"]
    log = pd.read_csv(config.root / "metadata/system_refresh_run_log.csv")
    assert bool(log.loc[0, "general_completed"]) and bool(log.loc[0, "integrated_completed"])
    assert not bool(log.loc[0, "version_b_rebuilt"]) and not bool(log.loc[0, "version_c_rebuilt"])
    assert log.loc[0, "version_b_action"] == expected_b
    assert log.loc[0, "version_c_action"] == expected_c
    assert log.loc[0, "action_required_count"] == action_count
    output = capsys.readouterr()
    if action_count:
        assert "raw Zillow input loader" in output.err
        assert "retained_pending_input_policy" in output.out
    else:
        assert "raw Zillow input loader" not in output.err


@pytest.mark.parametrize("skip_finance", [False, True])
def test_preflight_reports_automatic_finance_hold_without_network(successful_refresh, monkeypatch, capsys, skip_finance):
    config = successful_refresh
    config.pipeline["source_history_update_policies"] = {"zillow_county_zhvi": "append_only"}
    monkeypatch.setattr("src.system_refresh.general_pipeline_main", lambda *args: pytest.fail("Check must not acquire data"))
    monkeypatch.setattr("src.system_refresh.monthly_finance_main", lambda *args: pytest.fail("Check must not rebuild finance"))
    flags = ["--check"] + (["--skip-version-b", "--skip-version-c"] if skip_finance else [])
    assert main(flags) == (0 if skip_finance else 2)
    output = capsys.readouterr()
    assert ("Finance B: existing output retained" in output.out) is (not skip_finance)
    assert ("Finance C: existing output retained" in output.out) is (not skip_finance)
    assert "No data downloaded or rebuilt" in output.out
    assert not (config.root / "metadata/system_refresh_run_log.csv").exists()


def test_general_retained_sources_and_finance_hold_are_both_reported(successful_refresh, monkeypatch):
    config = successful_refresh
    config.pipeline["source_history_update_policies"] = {"zillow_county_zhvi": "append_only"}
    monkeypatch.setattr("src.system_refresh.general_pipeline_main", lambda argv: 2)
    monkeypatch.setattr("src.system_refresh._source_actions", lambda *args: ["redfin_county_monthly: methodology hold remains"])
    monkeypatch.setattr("src.system_refresh.monthly_finance_main", lambda *args: pytest.fail("Finance is held"))
    assert main([]) == 2
    log = pd.read_csv(config.root / "metadata/system_refresh_run_log.csv")
    assert log.loc[0, "action_required_count"] == 3
    assert "methodology hold remains" in log.loc[0, "action_required_detail"]
    assert "Finance B" in log.loc[0, "action_required_detail"]
    assert "Finance C" in log.loc[0, "action_required_detail"]
    assert log.loc[0, "general_exit_code"] == 2
    assert log.loc[0, "version_c_action"] == "retained_pending_input_policy"


@pytest.mark.parametrize("intervening_state", ["pending_finance", "stale_audit_mirror"])
def test_locked_finance_recheck_blocks_state_changed_after_general_refresh(successful_refresh, monkeypatch, intervening_state):
    config = successful_refresh
    live = config.root / "database/housing.duckdb"
    def general(argv):
        if intervening_state == "pending_finance":
            receipt = config.root / "output/refresh/integrated_refresh_competing/finance_checkpoint.json"
            receipt.parent.mkdir(parents=True)
            receipt.write_text('{"status":"pending_candidate_publication"}', encoding="utf-8")
        else:
            with transformation_run(config.root, "competing", config.root/"competing_audit") as paths:
                record_transformations(config.root, [dict(transformation_id="competing_method", source_id="fixture",
                    output_file="fixture.parquet", executed_at="2026-12-10T00:00:00Z")], "cleaning")
                embed_audit(live, paths, run_id="competing", validation={"qa_error_checks": 0})
            restore_audit_mirrors(config.root, live)
            (config.root/"metadata/transformation_log.csv").unlink()
        return 0
    monkeypatch.setattr("src.system_refresh.general_pipeline_main", general)
    monkeypatch.setattr("src.system_refresh.monthly_finance_main", lambda *args: pytest.fail("Finance must not consume an intervening unaccepted state"))
    assert main(["--information-cutoff", "2026-08-24"]) == 1
    log = pd.read_csv(config.root/"metadata/system_refresh_run_log.csv")
    assert bool(log.loc[0, "general_completed"])
    assert not bool(log.loc[0, "integrated_completed"])
    expected = "Pending finance checkpoint" if intervening_state == "pending_finance" else "--recover-mirrors"
    assert expected in log.loc[0, "error"]
    assert not any((config.root/"output/refresh").glob("integrated_refresh_*/audit/transformation_log.csv"))
