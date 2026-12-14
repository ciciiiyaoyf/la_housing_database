"""Exercise rerun orchestration with a tiny local database and no model fitting."""
from datetime import date
import json
import subprocess

import duckdb
import pytest

from scripts import rerun_tuned as rerun


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    review = tmp_path / "output/forecasting/tuned_review"
    review.mkdir(parents=True)
    (tmp_path / "config").mkdir()
    (tmp_path / "database").mkdir()
    config = json.dumps({"as_of": "2026-12-11", "output_directory": "original", "lags": [1, 3, 6]})
    (tmp_path / "config/forecasting_tuning.json").write_text(config)
    (review / "resolved_config.json").write_text(config)
    (review / "best_bvar_by_location.csv").write_text("reviewed")
    db = tmp_path / "database/housing.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute("""
            CREATE SCHEMA analytics;
            CREATE SCHEMA metadata;
            CREATE TABLE analytics.fact_housing_observation AS SELECT * FROM (VALUES
               ('ZIP_00001', 'zhvi', DATE '2026-10-31', 1),
               ('ZIP_00002', 'zhvi', DATE '2026-09-30', 1),
               ('ZIP_00002', 'zhvi', DATE '2026-11-30', NULL),
               ('ZIP_00001', 'zhvi', DATE '2026-12-31', 1)
            ) t(geo_id, variable_id, observation_date, value);
            CREATE TABLE analytics.county_monthly_panel AS SELECT '06037' AS county_fips,
                100 AS mortgage_payment_20pct_down, 110 AS mortgage_payment_10pct_down;
        """)
        con.execute("""CREATE TABLE analytics.housing_finance_monthly_rt AS SELECT
            '06037' AS county_fips, unnest(?) AS variable_id, ?::DATE AS information_cutoff_date,
            1 AS value""", [[rerun.M6_VARIABLE, rerun.DEBT_VARIABLE], rerun.CUTOFF])
        con.execute("""CREATE TABLE metadata.housing_finance_monthly_rt_lineage AS
            SELECT * FROM analytics.housing_finance_monthly_rt""")
    (review / "live_database_identity.json").write_text(json.dumps(rerun.identity(db)))
    calls = []

    def launch(command, *, cwd, check):
        assert cwd == tmp_path and check
        calls.append(command)

    monkeypatch.setattr(rerun.subprocess, "run", launch)
    return tmp_path, calls


def stages(calls):
    return [cmd[cmd.index("--stage") + 1] for cmd in calls]


def test_check_then_rerun_preserves_review_and_uses_fresh_paths(workspace, capsys):
    root, calls = workspace
    assert rerun.rerun(root, check=True) == 0
    assert not calls and not list(root.glob("output/forecasting/rerun_*"))
    message = capsys.readouterr().out
    assert "fingerprint and date match" in message
    assert "LA ZIP zhvi  2026-10-31  1/2" in message
    assert rerun.rerun(root) == 0
    assert stages(calls) == ["inputs", "county", "zip", "finance", "summarize"]
    assert rerun.rerun(root, as_of=date(2026, 12, 14)) == 0
    assert "new comparison" in capsys.readouterr().out
    assert len(list(root.glob("output/forecasting/rerun_*"))) == 2
    assert (root / "output/forecasting/tuned_review/best_bvar_by_location.csv").read_text() == "reviewed"


def test_missing_finance_values_or_lineage_still_summarizes_core(workspace):
    root, calls = workspace
    with duckdb.connect(str(root / "database/housing.duckdb")) as con:
        con.execute("UPDATE analytics.housing_finance_monthly_rt SET value=NULL WHERE variable_id=?", [rerun.M6_VARIABLE])
        con.execute("DROP TABLE metadata.housing_finance_monthly_rt_lineage")
    assert rerun.rerun(root) == 2
    assert stages(calls) == ["inputs", "county", "zip", "summarize"]
    request = rerun.read_json(next(root.glob("output/forecasting/rerun_*/request.json")))
    assert len(request["missing_finance"]) == 2


def test_resume_requires_unchanged_run_and_cannot_target_publication(workspace):
    root, calls = workspace
    assert rerun.rerun(root, as_of=date(2026, 12, 14)) == 0
    directory = next(root.glob("output/forecasting/rerun_*"))
    calls.clear()
    assert rerun.rerun(root, resume=directory.relative_to(root)) == 0
    assert all("--resume" in cmd for cmd in calls)
    with pytest.raises(ValueError, match="Resume requires"):
        rerun.rerun(root, resume="output/forecasting/tuned_review")
    with duckdb.connect(str(root / "database/housing.duckdb")) as con:
        con.execute("UPDATE analytics.fact_housing_observation SET value=2")
    with pytest.raises(ValueError, match="inputs or source changed"):
        rerun.rerun(root, resume=directory)


def test_does_not_swallow_stage_failures(workspace, monkeypatch):
    root, calls = workspace

    def fail(command, **kwargs):
        calls.append(command)
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(rerun.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        rerun.rerun(root)
    assert stages(calls) == ["inputs"]
