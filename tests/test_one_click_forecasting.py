"""The single forecasting command owns all stages and one fresh output folder."""

from datetime import date, datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

import duckdb
import pytest

from c_modeling import c0_one_click as launcher
from c_modeling import c1_prepare_inputs as prepare
from c_modeling import c2_model_train as train
from c_modeling import c3_model_summaries as summarize
from c_modeling import tuning
from src.forecasting import recent_run


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project with spaces"
    (root / "config").mkdir(parents=True)
    monkeypatch.setattr(launcher, "PROJECT_ROOT", root)
    monkeypatch.chdir(tmp_path)
    return root


def test_missing_db_stops_without_creating_one(project, capsys):
    assert launcher.main([]) == 1
    assert "housing.duckdb" in capsys.readouterr().err
    assert not (project / "database").exists()
    assert not (project / "output").exists()


def test_validation_cutoff_is_checked_before_any_fit(project, monkeypatch, capsys):
    (project / "database").mkdir()
    (project / "database/housing.duckdb").touch()
    (project / "config/forecasting_finalization.json").write_text("{}")
    monkeypatch.setattr(tuning, "settings", lambda root, cutoff: {
        "validation_origins": ["2023-10"], "horizons": [3, 6, 12], "as_of": str(cutoff)})
    assert launcher.main(["--tuned-as-of", "2024-10-01"]) == 1
    assert "2024-10-31" in capsys.readouterr().err


@pytest.mark.parametrize("args", [
    ["--stage", "county"], ["--check"], ["--dry-run"], ["--workers", "0"],
    ["--run-root", "output/forecasting/current"], ["--run-root", "data/raw/example"],
    ["--run-root", "output/forecasting/../../elsewhere"], ["--run-root", "output/forecasting"],
])
def test_invalid_settings_or_alternative_execution_rejected(project, args):
    with pytest.raises(SystemExit) as error:
        launcher.main(args)
    assert error.value.code == 2
    assert not (project / "output").exists()


def test_single_public_entry_and_stata_map():
    root = launcher.PROJECT_ROOT
    entry = root / "c_modeling/c0_one_click.py"
    assert not list(root.glob("run_*forecasting.py"))
    assert not list(root.glob("one_click_forecasting.*"))
    assert not (root / "run_model_scorecard.py").exists()
    assert not (root / "scripts/rerun_tuned.py").exists()
    for folder in (root / "c_modeling", root / "src/forecasting"):
        for module in folder.glob("*.py"):
            if module != entry:
                text = module.read_text(encoding="utf-8")
                assert "__main__" not in text and "ArgumentParser(" not in text, module
    guide = (root / "stata/README.md").read_text(encoding="utf-8")
    for file in (root / "stata").glob("*.do"):
        assert f"]({file.name})" in guide


def test_script_resolves_project_from_another_directory(tmp_path):
    command = [sys.executable, str(launcher.PROJECT_ROOT / "c_modeling/c0_one_click.py"), "--help"]
    result = subprocess.run(command, cwd=tmp_path, text=True, capture_output=True, check=True)
    assert "--run-root" in result.stdout
    assert "--stage" not in result.stdout


@pytest.fixture
def chain(project, monkeypatch):
    calls = []
    live = {"canonical_rows": 10}

    def check(root, *, tuned_as_of):
        calls.append(("c1", root, tuned_as_of))
        return live

    def fit(root, output, *, workers, tuned_as_of):
        assert (output / "request.json").exists()
        calls.append(("c2", root, output, workers, tuned_as_of))

    def report(root, output):
        calls.append(("c3", root, output))

    monkeypatch.setattr(prepare, "run", check)
    monkeypatch.setattr(train, "run", fit)
    monkeypatch.setattr(summarize, "run", report)
    monkeypatch.setattr(recent_run, "identity", lambda db: live)
    return calls


def test_one_command_passes_the_same_folder_through_all_stages(project, chain):
    relative = "output/forecasting/run_one"
    output = project / relative
    output.mkdir(parents=True)
    cutoff = date(2026, 12, 15)
    args = ["--workers", "2", "--tuned-as-of", str(cutoff), "--run-root", relative]
    assert launcher.main(args) == 0
    assert chain == [
        ("c1", project, cutoff), ("c2", project, output, 2, cutoff), ("c3", project, output)]
    receipt = json.loads((output / "completed.json").read_text())
    assert receipt["stages"] == ["C1", "C2", "C3"]
    with pytest.raises(SystemExit):
        launcher.main(args)
    assert len(chain) == 3


def test_default_runs_are_isolated(project, chain, monkeypatch):
    local_start = datetime(2026, 12, 15, 18, 49, 27).astimezone()

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return local_start.astimezone(tz)

    monkeypatch.setattr(launcher, "datetime", FixedClock)
    assert launcher.main([]) == launcher.main([]) == 0
    assert len(list(project.glob("output/forecasting/Forecast */completed.json"))) == 2
    assert chain[1][2].name == "Forecast 2026-12-15 18-49"
    assert chain[4][2].name == "Forecast 2026-12-15 18-49 (2)"
    receipt = json.loads((chain[1][2] / "request.json").read_text())
    assert receipt["started_at"] == local_start.astimezone(timezone.utc).isoformat()


def test_interrupted_receipt_is_never_published(project, chain, monkeypatch):
    write_json = json.dump

    def interrupt_receipt(value, stream, **options):
        if "completed_at" in value:
            stream.write("{")
            raise OSError("interrupted write")
        write_json(value, stream, **options)

    monkeypatch.setattr(json, "dump", interrupt_receipt)
    assert launcher.main([]) == 1
    output = chain[1][2]
    assert (output / "request.json").is_file()
    assert not (output / "completed.json").exists()


@pytest.mark.parametrize("failed_stage", ["C1", "C2", "C3", "drift"])
def test_failures_never_report_completion(project, chain, monkeypatch, failed_stage):
    def fail(*args, **kwargs):
        raise ValueError("stopped")

    if failed_stage == "drift":
        monkeypatch.setattr(recent_run, "identity", lambda db: {"canonical_rows": 11})
    else:
        monkeypatch.setattr({"C1": prepare, "C2": train, "C3": summarize}[failed_stage], "run", fail)
    assert launcher.main([]) == 1
    assert len(chain) == {"C1": 0, "C2": 1, "C3": 2, "drift": 3}[failed_stage]
    assert not list(project.glob("output/forecasting/*/completed.json"))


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
            prepare.check_housing(con, "2025-11-01")
        prepare.check_housing(con, "2025-11-30")
        con.execute("UPDATE analytics.fact_housing_observation SET value=NULL WHERE variable_id='active_inventory'")
        with pytest.raises(ValueError, match="inventory"):
            prepare.check_housing(con, "2025-11-30")
