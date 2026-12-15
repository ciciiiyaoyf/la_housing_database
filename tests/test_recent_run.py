"""Source and temporal boundaries of the live recent-window experiment."""
from copy import deepcopy
from pathlib import Path
import json

import duckdb
import numpy as np
import pandas as pd
import pytest

from src.forecasting import recent_run


def config():
    return dict(as_of="2026-12-10", lag=3, prior_lambda=.2, common_holdback=6,
                minimum_response_rows=36, horizons=[3],
                windows=[dict(window_id="full", months=None, floor="2015-01")],
                validation_origins=["2022-01"], assessment_origins=["2024-12"])


def panel():
    rng = np.random.default_rng(9471)
    index = pd.period_range("2015-01", "2026-11", freq="M")
    result = pd.DataFrame(index=index)
    for variable, level in [("p", 100000.), ("r", 1500.), ("i", 500.), ("s", 200.), ("n", 250.)]:
        result[variable] = level * np.exp(np.cumsum(rng.normal(.003, .025, len(index))))
    result["u"] = 5 + np.cumsum(rng.normal(0, .03, len(index)))
    result.loc["2026-11", "p"] = np.nan
    return result


def noop_overlay(raw, *args, **kwargs):
    return raw.copy(), pd.DataFrame()


def test_historical_prediction_is_invariant_to_future_data(tmp_path, monkeypatch):
    monkeypatch.setattr(recent_run, "overlay_panel", noop_overlay)
    monkeypatch.setattr(recent_run, "specifications", lambda level: [dict(
        family="M1", spec_id="county_M1_price_only", cohort="price_only",
        variables=["p", "i"], outcomes=["p", "i"])])
    raw = panel()
    revised = raw.copy()
    revised.loc["2022-02":, ["p", "i"]] *= 1.4
    first = tmp_path / "first"; first.mkdir()
    second = tmp_path / "second"; second.mkdir()
    f, _ = recent_run.evaluate_panels({"COUNTY_06037": raw}, "county", first, config(), None)
    g, _ = recent_run.evaluate_panels({"COUNTY_06037": revised}, "county", second, config(), None)
    columns = ["estimator", "outcome", "horizon"]
    a = f[f.phase.eq("validation")].sort_values(columns).reset_index(drop=True)
    b = g[g.phase.eq("validation")].sort_values(columns).reset_index(drop=True)
    assert len(a) and a[columns].equals(b[columns])
    np.testing.assert_allclose(a.predicted, b.predicted, rtol=0, atol=0)
    assert not np.allclose(a.actual, b.actual)


def test_current_october_origin_cannot_use_november_macro_anchor(tmp_path, monkeypatch):
    raw = panel()
    raw.loc["2025-11":, "p"] = np.nan
    raw.loc["2025-10", "u"] = np.nan
    seen_origins = []

    def guarded_overlay(frame, gid, aliases, origin, layer):
        seen_origins.append(str(origin))
        copied = frame.copy()
        if origin >= pd.Period("2025-11", "M"):
            copied.loc["2025-10", "u"] = (frame.loc["2025-09", "u"] + frame.loc["2025-11", "u"]) / 2
        return copied, pd.DataFrame()

    monkeypatch.setattr(recent_run, "overlay_panel", guarded_overlay)
    monkeypatch.setattr(recent_run, "specifications", lambda level: [dict(
        family="M3", spec_id="county_M3_price_only", cohort="price_only",
        variables=["p", "i", "u"], outcomes=["p"])])
    f, _ = recent_run.evaluate_panels({"COUNTY_06037": raw}, "county", tmp_path, config(), None)
    assert seen_origins == ["2025-10"]
    assert f[f.phase.eq("current") & f.estimator.eq("BVAR")].empty
    failures = pd.read_csv(tmp_path / "failures.csv")
    failure = failures[failures.phase.eq("current") & failures.spec_id.eq("county_M3_price_only")]
    assert len(failure) == 1 and "2025-10:u" in failure.reason.iloc[0]


def test_each_current_target_uses_same_endpoint_as_its_benchmark(tmp_path, monkeypatch):
    raw = panel()
    raw.loc["2026-10":, "s"] = np.nan
    monkeypatch.setattr(recent_run, "overlay_panel", noop_overlay)
    monkeypatch.setattr(recent_run, "specifications", lambda level: [dict(
        family="M4", spec_id="county_M4_price_only", cohort="price_only",
        variables=["p", "i", "s", "n"], outcomes=["p", "i", "s"])])
    f, _ = recent_run.evaluate_panels({"COUNTY_06037": raw}, "county", tmp_path, config(), None)
    current = f[f.phase.eq("current")]
    sales = current[current.outcome.eq("s")]
    assert set(sales.estimator) == {"BVAR", "AR3", "NAIVE"}
    assert set(sales.origin) == {"2026-09"}
    assert set(current[current.outcome.isin(["p", "i"])].origin) == {"2026-10"}
    # A sales gap blocks M4 price/inventory at the newer origin rather than
    # quietly giving that system a different information date.
    assert current[current.outcome.isin(["p", "i"]) & current.estimator.eq("BVAR")].empty


def test_live_zip_loader_excludes_unfinished_month_and_county_rent(tmp_path):
    db = tmp_path / "inputs.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE SCHEMA metadata; CREATE SCHEMA analytics; CREATE SCHEMA raw")
        con.execute("CREATE TABLE metadata.geography(postal_zip VARCHAR, county_fips VARCHAR)")
        con.execute("INSERT INTO metadata.geography VALUES ('00123','06037'),('00124','06037')")
        con.execute("""CREATE TABLE analytics.fact_housing_observation(
            geo_id VARCHAR, variable_id VARCHAR, observation_date DATE, value DOUBLE,
            source_id VARCHAR, source_vintage VARCHAR, retrieved_at TIMESTAMP,
            source_filename VARCHAR, checksum_sha256 VARCHAR, is_imputed BOOLEAN, is_interpolated BOOLEAN)""")
        con.execute("""CREATE TABLE raw.file_manifest(source_id VARCHAR, data_vintage VARCHAR,
            retrieved_at TIMESTAMP, source_filename VARCHAR, checksum_sha256 VARCHAR, relative_path VARCHAR)""")
        checksum = "a" * 64
        con.execute("INSERT INTO raw.file_manifest VALUES ('official','2026','2026-12-01','fixture.csv',?,'raw/fixture.csv')", [checksum])
        for geo, var, month, value in [
            ("ZIP_00123", "zhvi", "2026-10-31", 100.),
            ("ZIP_00123", "zhvi", "2026-12-31", 999.),
            ("COUNTY_06037", "zori_smoothed_sa", "2026-10-31", 2000.),
            ("COUNTY_06037", "active_inventory", "2026-11-30", 500.),
        ]:
            con.execute("INSERT INTO analytics.fact_housing_observation VALUES (?,?,?,?, 'official','2026','2026-12-01','fixture.csv',?,false,false)", [geo,var,month,value,checksum])
    out = tmp_path / "loaded"
    panels = recent_run.load_zip_inputs(db, out, config())
    assert list(panels) == ["ZIP_00123"]
    assert panels["ZIP_00123"].loc["2026-12", "p"] != panels["ZIP_00123"].loc["2026-12", "p"]
    assert panels["ZIP_00123"].r.isna().all()
    assert str(recent_run.current_origin(panels["ZIP_00123"], "p")) == "2026-10"
    excluded = pd.read_csv(out / "unfinished_month_exclusions.csv")
    assert excluded.value.tolist() == [999.]


def test_assessment_origins_follow_all_validation_targets():
    settings = json.loads((Path(__file__).resolve().parents[1] / "config/forecasting_recent_windows.json").read_text())
    recent_run.validate_schedule(settings)
    bad = deepcopy(settings)
    bad["assessment_origins"][0] = "2024-10"
    with pytest.raises(ValueError, match="Validation targets"):
        recent_run.validate_schedule(bad)


def saved_dependencies(output, settings):
    """Small completed-stage evidence fixture; no observations or fits."""
    output.mkdir()
    live = {'canonical_rows': 3, 'canonical_value_provenance_hash': '123'}
    recent_run.dump(output/'resolved_config.json', settings)
    recent_run.dump(output/'live_database_identity.json', live)
    receipt = dict(canonical_before=live, canonical_after=live, canonical_facts_unchanged=True)
    for name in ('inputs', 'county', 'zip', 'finance'):
        recent_run.dump(output/(name+'_verification.json'), receipt)
    for name in ('county', 'zip'):
        directory = output/name; directory.mkdir()
        recent_run.dump(directory/'live_database_identity.json', live)
        for filename in ('scores.csv', 'forecasts.csv'):
            (directory/filename).write_text('fixture\n1\n')
        recent_run.dump(directory/'run_manifest.json', dict(config=settings, output_sha256={
            filename: recent_run.digest(directory/filename) for filename in ('scores.csv', 'forecasts.csv')}))
    finance = output/'finance'; finance.mkdir()
    (finance/'scores.csv').write_text('fixture\n1\n')
    recent_run.dump(finance/'resolved_config.json', settings | {'database_read_only': True})
    recent_run.dump(finance/'run_summary.json', {'successful_fits': 1})
    recent_run.dump(finance/'artifact_manifest.json', {
        name: recent_run.digest(finance/name) for name in ('scores.csv', 'run_summary.json', 'resolved_config.json')})
    return live


def test_dependencies_accept_reviewed_legacy_receipts_and_matching_config(tmp_path):
    output = tmp_path/'saved'; settings = config()
    live = saved_dependencies(output, settings)
    recent_run.verify_dependencies(output, settings, live, 'county')
    recent_run.verify_dependencies(output, settings, live, 'zip')
    recent_run.verify_dependencies(output, settings, live, 'summarize')
    receipt = json.loads((output/'county_verification.json').read_text())
    receipt['config_sha256'] = recent_run._config_digest(settings)
    recent_run.dump(output/'county_verification.json', receipt)
    recent_run.verify_dependencies(output, settings, live, 'summarize')


@pytest.mark.parametrize('relative', ['county/scores.csv', 'zip/forecasts.csv', 'finance/scores.csv'])
def test_summary_rejects_modified_dependency_artifacts(tmp_path, relative):
    output = tmp_path/'saved'; settings = config()
    live = saved_dependencies(output, settings)
    (output/relative).write_text('fixture\n2\n')
    with pytest.raises(ValueError, match='Changed or unverified dependency artifact'):
        recent_run.verify_dependencies(output, settings, live, 'summarize')


def test_summary_rejects_incomplete_dependency_receipt(tmp_path):
    output = tmp_path/'saved'; settings = config()
    live = saved_dependencies(output, settings)
    receipt = json.loads((output/'zip_verification.json').read_text())
    receipt['canonical_facts_unchanged'] = False
    recent_run.dump(output/'zip_verification.json', receipt)
    with pytest.raises(ValueError, match='zip dependency was not completed'):
        recent_run.verify_dependencies(output, settings, live, 'summarize')


def test_recent_receipt_records_the_requested_run_folder(tmp_path, monkeypatch):
    template = Path(__file__).resolve().parents[1] / 'config/forecasting_recent_windows.json'
    settings = json.loads(template.read_text())
    recent_run.dump(tmp_path / 'template.json', settings)
    output = Path('output/forecasting/fresh run/recent')
    monkeypatch.setattr(recent_run, 'identity', lambda db: {'canonical_rows': 0})
    monkeypatch.setattr(recent_run, 'prepare_layer', lambda *args: None)
    recent_run.run(tmp_path, 'template.json', output, 'inputs')
    resolved = json.loads((tmp_path / output / 'resolved_config.json').read_text())
    assert resolved == settings | {'output_directory': output.as_posix()}
    receipt = json.loads((tmp_path / output / 'inputs_verification.json').read_text())
    assert receipt['config_sha256'] == recent_run._config_digest(resolved)
    assert json.loads((tmp_path / 'template.json').read_text()) == settings


def test_stale_summary_fails_before_rewriting_saved_config(tmp_path, monkeypatch):
    settings = json.loads((Path(__file__).resolve().parents[1]/'config/forecasting_recent_windows.json').read_text())
    settings['output_directory'] = 'saved'
    output = tmp_path/'saved'
    live = saved_dependencies(output, settings)
    prior = (output/'resolved_config.json').read_bytes()
    path = tmp_path/'config.json'; recent_run.dump(path, settings)
    monkeypatch.setattr(recent_run, 'identity', lambda db: live | {'canonical_rows': 4})
    with pytest.raises(ValueError, match='current live database'):
        recent_run.run(tmp_path, path, output, 'summarize')
    assert (output/'resolved_config.json').read_bytes() == prior
    assert not (output/'summarize_verification.json').exists()


def test_changed_config_fails_before_rewriting_old_experiment(tmp_path, monkeypatch):
    settings = json.loads((Path(__file__).resolve().parents[1]/'config/forecasting_recent_windows.json').read_text())
    settings['output_directory'] = 'saved'
    output = tmp_path/'saved'
    live = saved_dependencies(output, settings)
    prior = (output/'resolved_config.json').read_bytes()
    changed = settings | {'as_of': '2026-12-09'}
    path = tmp_path/'changed.json'; recent_run.dump(path, changed)
    monkeypatch.setattr(recent_run, 'identity', lambda db: live)
    with pytest.raises(ValueError, match='Saved run configuration differs'):
        recent_run.run(tmp_path, path, output, 'inputs')
    assert (output/'resolved_config.json').read_bytes() == prior


def test_summary_rejects_stage_configuration_from_another_experiment(tmp_path):
    output = tmp_path/'saved'; settings = config()
    live = saved_dependencies(output, settings)
    path = output/'county/run_manifest.json'
    manifest = json.loads(path.read_text())
    manifest['config'] = settings | {'as_of': '2026-12-09'}
    recent_run.dump(path, manifest)
    with pytest.raises(ValueError, match='county results use a different configuration'):
        recent_run.verify_dependencies(output, settings, live, 'summarize')
