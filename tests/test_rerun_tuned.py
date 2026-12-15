"""C2 tuning uses a fresh local study and calls all five stages internally."""
from datetime import date
import json

import duckdb
import pytest

from c_modeling import c1_prepare_inputs as prepare, tuning


@pytest.fixture
def workspace(tmp_path):
    review = tmp_path / "output/forecasting/tuned_review"
    review.mkdir(parents=True)
    (tmp_path / "config").mkdir()
    (tmp_path / "database").mkdir()
    config = json.dumps({"as_of": "2026-12-11", "output_directory": "original", "lags": [1, 3, 6],
                         "validation_origins": ["2022-01"], "assessment_origins": ["2024-12"],
                         "prior_lambdas": [0.2], "rate_modes": ["level", "difference"],
                         "horizons": [3, 6, 12], "common_holdback": 6})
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
            1 AS value""", [[prepare.M6_VARIABLE, prepare.DEBT_VARIABLE], prepare.CUTOFF])
        con.execute("""CREATE TABLE metadata.housing_finance_monthly_rt_lineage AS
            SELECT * FROM analytics.housing_finance_monthly_rt""")
    (review / "live_database_identity.json").write_text(json.dumps(prepare.identity(db)))
    output = tmp_path / "output/forecasting/run_example/tuned"
    output.parent.mkdir()
    return tmp_path, db, output


def test_all_tuning_stages_run_in_order_with_one_config(workspace, monkeypatch):
    root, db, output = workspace
    calls = []

    def run(project, cfg, stage, *, workers):
        assert project == root and workers == 2 and cfg == output / "config.json"
        assert json.loads(cfg.read_text())["as_of"] == "2026-12-15"
        calls.append(stage)
        if stage == "summarize":
            (output / "summarize_verification.json").write_text(json.dumps(
                dict(canonical_after=tuning.identity(db), canonical_facts_unchanged=True)))

    monkeypatch.setattr(tuning.tuning_run, "run", run)
    tuning.run(root, output, workers=2, as_of=date(2026, 12, 15))
    assert calls == ["inputs", "county", "zip", "finance", "summarize"]
    assert json.loads((output / "config.json").read_text())["output_directory"] == "output/forecasting/run_example/tuned"
    assert (root / "output/forecasting/tuned_review/best_bvar_by_location.csv").read_text() == "reviewed"
    with pytest.raises(FileExistsError):
        tuning.run(root, output, workers=2, as_of=None)


def test_finance_checks_actual_values_and_lineage(workspace, capsys):
    _, db, _ = workspace
    prepare.input_dates(db, "2026-12-11")
    assert "LA ZIP zhvi  2026-10-31  1/2" in capsys.readouterr().out
    assert prepare.missing_finance(db) == []
    with duckdb.connect(str(db)) as con:
        con.execute("UPDATE analytics.housing_finance_monthly_rt SET value=NULL WHERE variable_id=?",
                    [prepare.M6_VARIABLE])
        con.execute("DROP TABLE metadata.housing_finance_monthly_rt_lineage")
    assert len(prepare.missing_finance(db)) == 2


def test_changed_grid_or_failed_stage_cannot_continue(workspace, monkeypatch):
    root, _, output = workspace
    calls = []

    def fail(project, cfg, stage, *, workers):
        calls.append(stage)
        raise ValueError("failed input preparation")

    monkeypatch.setattr(tuning.tuning_run, "run", fail)
    with pytest.raises(ValueError, match="failed input"):
        tuning.run(root, output, workers=1, as_of=None)
    assert calls == ["inputs"]
    (root / "config/forecasting_tuning.json").write_text("{}")
    with pytest.raises(ValueError, match="grid"):
        tuning.settings(root, None)
