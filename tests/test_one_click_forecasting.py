"""Test the complete launch sequence without re-estimating the housing models."""

from datetime import date
import json
import subprocess
import sys

import duckdb
import pytest

import one_click_forecasting as launcher


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project with spaces"
    (root / "config").mkdir(parents=True)
    (root / "config/forecasting_recent_windows.json").write_text(
        json.dumps({"output_directory": "output/forecasting/windows"}), encoding="utf-8")
    monkeypatch.setattr(launcher, "ROOT", root)
    monkeypatch.chdir(tmp_path)
    return root


def test_dry_run_works_without_inputs_or_environment(project, monkeypatch, capsys):
    monkeypatch.setattr(launcher, "preflight", lambda *args: pytest.fail("opened DuckDB"))
    monkeypatch.setattr(subprocess, "run", lambda *args, **kw: pytest.fail("ran a command"))
    assert launcher.main(["--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "run_final_forecasting.py --stage all" in output
    assert "scripts/rerun_tuned.py --workers 4" in output
    assert "finished" not in output
    assert not (project / "output").exists()


def test_missing_db_stops_without_creating_one(project, capsys):
    assert launcher.main([]) == 1
    assert "housing.duckdb" in capsys.readouterr().err
    assert not (project / "database").exists()


def test_validation_cutoff_is_checked_before_any_fit(project, capsys):
    (project / "database").mkdir()
    (project / "database/housing.duckdb").touch()
    (project / "config/forecasting_finalization.json").write_text("{}")
    (project / "config/forecasting_tuning.json").write_text(
        json.dumps({"validation_origins": ["2023-10"], "horizons": [3, 6, 12]}))
    assert launcher.main(["--tuned-as-of", "2024-10-01"]) == 1
    assert "2024-10-31" in capsys.readouterr().err


def test_check_does_not_run_models_or_qa(project, monkeypatch):
    called = []
    monkeypatch.setattr(launcher, "preflight", lambda *args: called.append(args) or 0)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kw: pytest.fail("ran a command"))
    assert launcher.main(["--check", "--tuned-as-of", "2026-12-15"]) == 0
    assert called == [(project, date(2026, 12, 15))]


def test_no_unvalidated_or_partial_run(project, monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kw: pytest.fail("ran a command"))
    monkeypatch.setattr(launcher, "preflight", lambda *args: 2)
    assert launcher.main([]) == 2

    def locked(*args):
        raise duckdb.IOException("database is locked")

    monkeypatch.setattr(launcher, "preflight", locked)
    assert launcher.main([]) == 1
    assert "database is locked" in capsys.readouterr().err


def test_housing_check_requires_observations_within_geography_and_cutoff():
    with duckdb.connect() as con:
        con.execute("""
            CREATE SCHEMA analytics;
            CREATE SCHEMA metadata;
            CREATE TABLE metadata.geography AS SELECT * FROM (VALUES
                ('COUNTY_06037', 'county', '06', '06037', NULL),
                ('ZIP_00001', 'postal_zip', '06', '06037', '00001')
            ) g(geo_id, geo_type, state_fips, county_fips, postal_zip);
            CREATE TABLE analytics.fact_housing_observation AS SELECT * FROM (VALUES
                ('COUNTY_06037', 'zhvi', 1, DATE '2025-10-31'),
                ('COUNTY_06037', 'active_inventory', 1, DATE '2025-10-31'),
                ('ZIP_00002', 'zhvi', 1, DATE '2025-10-31'),
                ('ZIP_00001', 'zhvi', NULL, DATE '2025-10-31'),
                ('ZIP_00001', 'zhvi', 1, DATE '2025-11-30')
            ) f(geo_id, variable_id, value, observation_date)
        """)
        with pytest.raises(ValueError, match="postal ZIP"):
            launcher.check_housing(con, "2025-11-01")
        launcher.check_housing(con, "2025-11-30")
        con.execute("UPDATE analytics.fact_housing_observation SET value=NULL WHERE variable_id='active_inventory'")
        with pytest.raises(ValueError, match="inventory"):
            launcher.check_housing(con, "2025-11-30")


def test_full_plan_reuses_existing_runners_in_order(project, monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "preflight", lambda *args: 0)

    def run(command, *, cwd):
        assert cwd == project and command[0] == sys.executable
        calls.append(command[1:])
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert launcher.main(["--workers", "2", "--tuned-as-of", "2026-12-15"]) == 0
    assert calls == [
        ["run_pipeline.py", "--stage", "validate"],
        ["run_forecasting.py", "--output", "output/forecasting/historical/week1"],
        ["run_payment_forecasting.py", "--output", "output/forecasting/historical/payment"],
        ["run_final_forecasting.py", "--stage", "all"],
        ["run_model_scorecard.py"],
        ["run_recent_forecasting.py", "--stage", "all"],
        ["-m", "src.forecasting.recent_evidence", "--run", "output/forecasting/windows",
         "--output", "output/forecasting/windows/joint_review"],
        ["scripts/rerun_tuned.py", "--workers", "2", "--as-of", "2026-12-15"],
    ]


@pytest.mark.parametrize("stop_at,code", [(1, 1), (4, 9), (8, 2)])
def test_child_failure_stops_and_preserves_status(project, monkeypatch, capsys, stop_at, code):
    commands = []
    monkeypatch.setattr(launcher, "preflight", lambda *args: 0)

    def run(command, *, cwd):
        commands.append(command)
        return subprocess.CompletedProcess(command, code if len(commands) == stop_at else 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert launcher.main([]) == code
    assert len(commands) == stop_at
    messages = capsys.readouterr()
    assert f"Stopped at step {stop_at}" in messages.err
    assert "All Python steps finished" not in messages.out


def test_entry_points_and_stata_map():
    root = launcher.ROOT
    for _, args in launcher.steps(root, 4, None):
        relative = args[1].replace(".", "/") + ".py" if args[0] == "-m" else args[0]
        assert (root / relative).is_file()
    for suffix in ["cmd", "command"]:
        assert "one_click_forecasting.py" in (root / f"one_click_forecasting.{suffix}").read_text()
    guide = (root / "stata/README.md").read_text(encoding="utf-8")
    for file in (root / "stata").glob("*.do"):
        assert f"]({file.name})" in guide
