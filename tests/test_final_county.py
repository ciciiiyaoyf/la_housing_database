"""Prevent retrospective selection leakage and incomparable county comparisons."""
import duckdb
import pandas as pd
import pytest

from src.forecasting.final_county import VALIDATION, configurations, export_stata_input, load_inputs, run_county, select_validation, specification_sample


def candidate(**changes):
    row = dict(geo_id="COUNTY_06037", outcome="p", horizon=3, phase="validation", cohort="price_only",
               spec_id="county_M1_price_only", family="M1", estimator="BVAR", variables="p|i", train_start="2015-01",
               n=5, origins="|".join(VALIDATION), rmse=10.0, mae=8.0, stable_all=True,
               complete_origin_cohort=True, matched_AR3=True, matched_NAIVE=True)
    return {**row, **changes}


def test_county_selection_ignores_later_results_and_unstable_validation():
    rows = [candidate(), candidate(spec_id="county_M2_price_only", rmse=1, stable_all=False),
            candidate(spec_id="county_M3_price_only", rmse=.01, phase="retrospective"),
            candidate(spec_id="county_M8_price_only", rmse=.001, complete_origin_cohort=False, n=4)]
    chosen = select_validation(pd.DataFrame(rows))
    assert chosen.spec_id.tolist() == ["county_M1_price_only"]
    assert not chosen.test_used_for_selection.any()
    assert not chosen.production_ready.any()


def test_county_benchmarks_are_real_selection_candidates_and_ties_prefer_simple():
    rows = [candidate(), candidate(estimator="AR3"), candidate(estimator="NAIVE")]
    chosen = select_validation(pd.DataFrame(rows))
    assert chosen.estimator.tolist() == ["NAIVE"]


def test_county_training_starts_cannot_be_mixed():
    rows = [candidate(), candidate(spec_id="county_M2_price_only", train_start="2016-01")]
    with pytest.raises(ValueError, match="incomparable training starts"):
        select_validation(pd.DataFrame(rows))


def test_county_sample_does_not_restart_after_internal_gap():
    panel = pd.DataFrame({"p": [1., 2., None, 4., 5.], "i": [10., 11., 12., 13., 14.]},
                         index=pd.period_range("2015-01", periods=5, freq="M"))
    start, endpoint, reason = specification_sample(panel, ["p", "i"])
    assert str(start) == "2015-01"
    assert str(endpoint) == "2015-05"
    assert reason == ""
    # The fitter receives the entire frozen interval, including the gap.
    assert panel.loc[start:endpoint].isna().any().any()


def test_county_outcomes_are_native_and_m4_does_not_claim_rent():
    specifications = configurations()
    m4 = next(s for s in specifications if s["family"] == "M4")
    assert m4["variables"] == ["p", "i", "s", "n"]
    assert m4["outcomes"] == ["p", "i", "s"]
    for specification in specifications:
        assert set(specification["outcomes"]) <= set(specification["variables"])


def test_stata_export_assigns_single_estimators_and_univariate_benchmarks(tmp_path):
    metrics = pd.DataFrame([candidate(), candidate(estimator="AR3"), candidate(estimator="NAIVE")])
    forecasts = metrics.assign(job_id=500000, origin="2020-12", predicted=100.)
    (tmp_path / "model_panel.csv").write_text("geo_level,geo_id,month,p,i\ncounty,COUNTY_06037,2020-12,100,10\n")
    (tmp_path / "fact_inputs_and_provenance.csv").write_text("geo_id,value\nCOUNTY_06037,100\n")
    export_stata_input(tmp_path, forecasts, metrics, select_validation(metrics), configurations(), as_of="2027-01-15")
    output = tmp_path / "stata_input"
    specs = pd.read_csv(output / "model_specifications.csv")
    assert set(specs.model_type) == {"BVAR", "AR", "NAIVE"}
    assert specs.loc[specs.model_type.isin(["AR", "NAIVE"]), "variables"].tolist() == ["p", "p"]
    jobs = pd.read_csv(output / "forecast_jobs.csv")
    assert jobs.job_id.nunique() == 3
    assert jobs.issue_month.eq("2027-01").all()
    selected = pd.read_csv(output / "selected_models.csv")
    assert selected.spec_id.iloc[0].endswith("_NAIVE_p")
    assert (output / "data/model_panel.csv").is_file()


def test_county_as_of_date_excludes_unfinished_month_without_changing_history(tmp_path):
    database = tmp_path / "inputs.duckdb"
    geographies = pd.DataFrame({
        "geo_id": ["COUNTY_06037", *[f"COUNTY_TEST{x:02d}" for x in range(57)]],
        "geo_name": ["Los Angeles", *[f"Test {x}" for x in range(57)]],
        "county_fips": ["06037", *[f"06{x:03d}" for x in range(57)]],
        "geo_type": "county", "state_fips": "06",
    })
    facts = pd.DataFrame({
        "geo_id": ["COUNTY_06037", "COUNTY_06037", "US", "US"],
        "variable_id": ["zhvi", "active_inventory", "mortgage_rate_30y_monthly_average", "mortgage_rate_30y_monthly_average"],
        "observation_date": pd.to_datetime(["2026-10-31", "2026-10-31", "2026-11-30", "2026-12-31"]),
        "value": [500000., 10000., 6., 6.1],
        "source_id": "fixture", "source_vintage": "fixture", "retrieved_at": "2026-12-10",
        "source_filename": "fixture.csv", "checksum_sha256": "a"*64,
        "is_imputed": False, "is_interpolated": False,
    })
    manifest = facts[["source_id", "source_vintage", "retrieved_at", "source_filename", "checksum_sha256"]].drop_duplicates().rename(columns={"source_vintage": "data_vintage"})
    manifest = manifest.assign(relative_path="fixture.csv", download_url="fixture", provider_release_date="", provider_release_date_status="unknown")
    dictionary = pd.DataFrame({"variable_id": facts.variable_id.unique()})
    with duckdb.connect(str(database)) as con:
        for schema in ["metadata", "analytics", "raw"]:
            con.execute(f"CREATE SCHEMA {schema}")
        con.execute("CREATE TABLE metadata.geography AS SELECT * FROM geographies")
        con.execute("CREATE TABLE metadata.variable_dictionary AS SELECT * FROM dictionary")
        con.execute("CREATE TABLE analytics.fact_housing_observation AS SELECT * FROM facts")
        con.execute("CREATE TABLE raw.file_manifest AS SELECT * FROM manifest")
    early = tmp_path / "early"; early.mkdir()
    panels, selected = load_inputs(database, early, as_of="2026-12-10")
    assert selected.observation_date.max() == pd.Timestamp("2026-11-30")
    excluded = pd.read_csv(early / "unfinished_month_exclusions.csv")
    assert excluded.observation_date.tolist() == ["2026-12-31"]
    assert panels["COUNTY_06037"].loc["2026-10", "p"] == 500000.
    later = tmp_path / "later"; later.mkdir()
    _, selected = load_inputs(database, later, as_of="2027-01-15")
    assert selected.observation_date.max() == pd.Timestamp("2026-12-31")


def test_county_example_target_must_be_after_actual_issue_month(tmp_path):
    with pytest.raises(ValueError, match="after the issue month"):
        run_county(tmp_path / "unused.duckdb", tmp_path / "unused", as_of="2027-03-10", example_target="2027-03")
