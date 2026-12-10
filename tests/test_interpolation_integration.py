"""A derived forecasting layer cannot silently escape project structural QA."""
from types import SimpleNamespace

import duckdb

from src.validation.qa import forecast_interpolation_failures


def test_absent_optional_layer_does_not_require_an_experiment(tmp_path):
    config = SimpleNamespace(root=tmp_path, pipeline={'database_path': 'housing.duckdb'})
    with duckdb.connect(str(tmp_path / 'housing.duckdb')) as connection:
        connection.execute('CREATE SCHEMA analytics')
    assert forecast_interpolation_failures(config).empty


def test_malformed_modeling_layer_is_a_structural_failure(tmp_path):
    config = SimpleNamespace(root=tmp_path, pipeline={'database_path': 'housing.duckdb'})
    with duckdb.connect(str(tmp_path / 'housing.duckdb')) as connection:
        connection.execute('CREATE SCHEMA analytics')
        connection.execute('CREATE TABLE analytics.forecast_input_imputations AS SELECT 1 AS invalid')
    assert len(forecast_interpolation_failures(config)) == 1


def test_interpolation_stage_does_not_rewrite_base_delivery(tmp_path, monkeypatch):
    import run_final_forecasting
    from src.forecasting import interpolation_run
    observed=[]
    monkeypatch.setattr(run_final_forecasting, 'ROOT', tmp_path)
    monkeypatch.setattr('sys.argv', ['run_final_forecasting.py', '--stage', 'interpolation'])
    monkeypatch.setattr(interpolation_run, 'run', lambda root, **kwargs: observed.append(root))
    run_final_forecasting.main()
    assert observed == [tmp_path]
    assert list(tmp_path.iterdir()) == []


def test_custom_full_run_cannot_silently_use_another_baseline(tmp_path, monkeypatch):
    import json
    import pytest
    import run_final_forecasting
    (tmp_path/'config').mkdir()
    (tmp_path/'config/forecasting_finalization.json').write_text(json.dumps({'interpolation':{'enabled':True}}))
    monkeypatch.setattr(run_final_forecasting, 'ROOT', tmp_path)
    monkeypatch.setattr('sys.argv', ['run_final_forecasting.py', '--stage', 'all', '--output', str(tmp_path/'custom')])
    with pytest.raises(ValueError, match='Custom base output'):
        run_final_forecasting.main()
    assert not (tmp_path/'custom').exists()


def _native_adopted_fixture(out):
    """Two fully observed synthetic current jobs, one with upstream ZIP policy role."""
    import pandas as pd
    for level, geo, job_id in [('county', 'COUNTY_06037', 1), ('zip', 'ZIP_90001', 2)]:
        native = out/level/'stata_input'
        native.mkdir(parents=True)
        months = pd.period_range('2020-01', '2025-12', freq='M').astype(str)
        pd.DataFrame({'geo_level': level, 'geo_id': geo, 'month': months,
                      'p': range(100, 100+len(months))}).to_csv(native/'model_panel.csv', index=False)
        pd.DataFrame([dict(spec_id='M1', family='M1', variables='p', lags=3,
                           **{'lambda': .2}, window_months=0, model_type='BVAR')]).to_csv(native/'model_specifications.csv', index=False)
        pd.DataFrame([dict(job_id=job_id, geo_level=level, geo_id=geo, spec_id='M1',
                           origin_month='2025-12', phase='current', horizon=3,
                           train_start='2020-01', outcomes='p',
                           source_phase='operational' if level=='zip' else '')]).to_csv(native/'forecast_jobs.csv', index=False)
        pd.DataFrame([dict(job_id=job_id, outcome='p', forecast=180)]).to_csv(native/'python_reference_forecasts.csv', index=False)
        pd.DataFrame([dict(geo_level=level, geo_id=geo, outcome='p', horizon=3,
                           spec_id='M1')]).to_csv(native/'selected_models.csv', index=False)
        pd.DataFrame([dict(alias='p', variable_id='synthetic_price', transformation='logdiff100')]).to_csv(native/'variable_contract.csv', index=False)


def test_adopted_zip_jobs_join_native_current_selection_map(tmp_path):
    import json
    import pandas as pd
    from src.forecasting.interpolation_run import assemble
    out = tmp_path/'delivery'
    _native_adopted_fixture(out)
    assemble(tmp_path, out)
    jobs = pd.read_csv(out/'stata_input/forecast_jobs.csv', keep_default_na=False)
    selected = pd.read_csv(out/'stata_input/selected_models.csv')
    assert jobs.source_phase.eq('').all()
    assert jobs.loc[jobs.geo_level.eq('zip'), 'upstream_source_phase'].eq('operational').all()
    # Match the native publisher's ordinary-current join, including ZIP choices.
    candidates = jobs[jobs.source_phase.ne('operational')].rename(columns={'outcomes':'outcome'})
    keys = ['geo_level', 'geo_id', 'outcome', 'horizon', 'spec_id']
    joined = selected.merge(candidates, on=keys, how='left', validate='one_to_one')
    assert joined.job_id.notna().all()
    audit = json.loads((out/'stata_static_contract_audit.json').read_text())
    assert audit['approved_jobs']==2 and audit['warnings']==[]
    assert audit['stata_executed'] is False


def test_adopted_native_handoff_rejects_missing_current_selection(tmp_path):
    import pandas as pd
    import pytest
    from src.forecasting.interpolation_run import assemble
    out = tmp_path/'delivery'
    _native_adopted_fixture(out)
    path = out/'zip/stata_input/selected_models.csv'
    selected = pd.read_csv(path)
    selected['horizon'] = 6
    selected.to_csv(path, index=False)
    with pytest.raises(ValueError, match='native selection map is incomplete'):
        assemble(tmp_path, out)
