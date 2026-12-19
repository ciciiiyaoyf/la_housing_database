"""The interpolation study extends the current fixed study without changing it."""
from datetime import date
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
from unittest.mock import Mock, call

import duckdb
import pytest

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


def test_training_runs_every_study_in_order_with_one_destination(tmp_path, monkeypatch):
    from c_modeling import c2_model_train as train, tuning

    studies = Mock()
    monkeypatch.setattr(train.week1, 'run_week1', studies.week1)
    monkeypatch.setattr(train.payment_bvar, 'run_payment_experiment', studies.payment)
    monkeypatch.setattr(train, 'run_fixed', studies.fixed)
    monkeypatch.setattr(train.recent_run, 'run', studies.recent)
    monkeypatch.setattr(tuning, 'run', studies.tuned)
    database = tmp_path / 'database/housing.duckdb'
    destination = tmp_path / 'output/forecasting/example'
    cutoff = date(2026, 12, 11)
    train.run(tmp_path, destination, workers=3, tuned_as_of=cutoff)
    assert studies.mock_calls == [
        call.week1(database, tmp_path / 'config/forecasting_week1.yaml', destination / 'historical/week1'),
        call.payment(database, tmp_path / 'config/forecasting_m5_payment.yaml', destination / 'historical/payment'),
        call.fixed(tmp_path, destination),
        call.recent(tmp_path, tmp_path / 'config/forecasting_recent_windows.json', output=destination / 'recent'),
        call.tuned(tmp_path, destination / 'tuned', workers=3, as_of=cutoff),
    ]


def test_full_study_uses_this_runs_fixed_inputs_and_packages(tmp_path, monkeypatch):
    from zipfile import ZipFile
    from c_modeling import c2_model_train as train
    from src.forecasting import interpolation, interpolation_county, interpolation_evidence, interpolation_zip

    # Exercise real assembly, evidence preservation and packaging on a small,
    # isolated checkout. Only fitting and the numerical summaries are stubbed.
    project = Path(__file__).resolve().parents[1]
    root = tmp_path / 'test project'
    for relative in (
        'config/forecasting_finalization.json', 'config/forecasting_interpolation.json',
        'config/forecasting_m5_finalization.yaml', 'c_modeling/c2_model_train.py',
        'metadata/final_forecast_dictionary.csv', 'metadata/forecast_interpolation_dictionary.csv',
        'docs/forecasting_assumptions_and_failures.md', 'docs/forecasting_results.md',
        'docs/forecasting_interpolation.md', 'docs/forecasting_finalization.md', 'stata/run_all.do',
    ):
        (root / relative).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(project / relative, root / relative)
    database = root / 'database/housing.duckdb'
    database.parent.mkdir()
    with duckdb.connect(str(database)) as connection:
        connection.execute('CREATE SCHEMA analytics')
        connection.execute('CREATE TABLE analytics.fact_housing_observation (value DOUBLE)')
    relative = Path('output/forecasting/run 1')
    destination = root / relative
    fixed, extension = destination / 'fixed', destination / 'interpolation'
    for out in (fixed, extension):
        _native_adopted_fixture(out)
        (out / 'pytest.log').write_text('stale')
    for module, name in (
        (train.final_zip, 'run_zip'), (train.final_county, 'run_county'),
        (train.payment_bvar, 'run_payment_experiment'), (train.finalization, 'retain_m5'),
        (train.final_m7, 'run'), (train.final_operational, 'run'),
        (train.final_evidence, 'export_summary'), (interpolation, 'prepare_layer'),
        (interpolation_county, 'run_county_interpolation'), (interpolation_zip, 'run'),
        (interpolation_evidence, 'export_summary'),
    ):
        monkeypatch.setattr(module, name, Mock())
    monkeypatch.setattr(train.finalization, 'assemble',
                        lambda root, out, **kw: train.interpolation_run.assemble(root, out))
    monkeypatch.setattr(interpolation, 'load_layer', Mock(return_value='test layer'))
    train.run_fixed(root, relative)

    cfg = json.loads((fixed / 'resolved_config.json').read_text())
    assert root / cfg['output_directory'] == fixed
    assert root / cfg['m5_source_directory'] == destination / 'payment20'
    assert root / cfg['interpolation']['output_directory'] == extension
    train.payment_bvar.run_payment_experiment.assert_called_once_with(
        database, root / 'config/forecasting_m5_finalization.yaml', destination / 'payment20'
    )
    assert train.finalization.retain_m5.call_args.kwargs['source'] == destination / 'payment20'
    interpolation_county.run_county_interpolation.assert_called_once_with(
        database, fixed / 'county', extension / 'county', 'test layer'
    )
    interpolation_zip.run.assert_called_once_with(
        database, fixed / 'zip', extension / 'zip', 'test layer', as_of=cfg['as_of']
    )
    assert list(destination.parent.iterdir()) == [destination]
    checks = json.loads((extension / 'prior_delivery_checksums.json').read_text())
    assert str(relative / 'fixed/resolved_config.json') in checks
    assert str(relative / 'BVAR_Stata_Delivery_2026_12_10.zip') in checks
    assert json.loads((extension / 'canonical_preservation.json').read_text())['unchanged']
    for out, label in [(fixed, 'Stata'), (extension, 'Interpolation')]:
        with ZipFile(destination / f'BVAR_{label}_Delivery_2026_12_10.zip') as archive:
            prefix = out.relative_to(root).as_posix()
            assert prefix in archive.read('READ_THIS_FIRST.txt').decode()
            assert f'{prefix}/stata_input/forecast_jobs.csv' in archive.namelist()
            assert not any(p.endswith('.log') for p in archive.namelist())
            if out == extension:
                assert 'c_modeling/c2_model_train.py' in archive.namelist()
                assert archive.read(f'{prefix}/canonical_preservation.json') == (
                    extension / 'canonical_preservation.json'
                ).read_bytes()
    (fixed / 'resolved_config.json').write_text('{}')
    with pytest.raises(ValueError, match='Previous delivery changed'):
        train.interpolation_run.verify_preservation(root, extension)


def test_interpolation_rejects_overlapping_directories_before_writing(tmp_path):
    from src.forecasting import interpolation_run

    with pytest.raises(ValueError, match='separate directories'):
        interpolation_run.run(tmp_path, baseline='fixed', output='fixed/interpolation')
    assert not (tmp_path / 'fixed').exists()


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
    manifest = assemble(tmp_path, out)
    assert '2025-12' in manifest['current_output_scope']
    assert 'five-step' not in manifest['current_output_scope']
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
