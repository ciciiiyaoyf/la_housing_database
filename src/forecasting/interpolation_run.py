"""Coordinate a separate, provenance-preserving interpolation delivery."""
from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd

AS_OF = '2026-12-10'
BASE = 'output/forecasting/finalization_2026_12_10'
OUTPUT = 'output/forecasting/interpolation_2026_12_10'


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def dump(path, value):
    Path(path).write_text(json.dumps(value, indent=2, default=str) + '\n', encoding='utf-8')


def capture_preservation(root, out):
    """Freeze the supplied baseline for this invocation, retaining earlier audits."""
    history = out / 'verification_history'
    history.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    for name in ('prior_delivery_checksums.json', 'canonical_preservation.json'):
        if (out/name).exists():
            (history/(stamp+'_'+name)).write_bytes((out/name).read_bytes())
    base = root / BASE
    files = [p for p in base.rglob('*') if p.is_file() and p.suffix in {'.csv','.json','.log'}]
    files += [root/'output/pdf/BVAR_Finalization_2026_12_10.pdf',
              root/'output/forecasting/BVAR_Stata_Delivery_2026_12_10.zip']
    dump(out/'prior_delivery_checksums.json', {str(p.relative_to(root)):sha(p) for p in files if p.exists()})
    with duckdb.connect(str(root/'database/housing.duckdb'), read_only=True) as connection:
        count, digest = connection.execute('SELECT count(*),bit_xor(hash(f)) FROM analytics.fact_housing_observation f').fetchone()
    dump(out/'canonical_preservation.json', dict(before_fact_count=count, before_fact_hash=digest,
         captured_at_utc=datetime.now(timezone.utc).isoformat()))


def verify_preservation(root, out):
    protected = out / 'prior_delivery_checksums.json'
    if protected.exists():
        expected = json.loads(protected.read_text())
        changed = [name for name, digest in expected.items()
                   if not (root / name).exists() or sha(root / name) != digest]
        if changed:
            raise ValueError('Previous delivery changed: ' + str(changed))
    else:
        expected = {}
    with duckdb.connect(str(root / 'database/housing.duckdb'), read_only=True) as connection:
        count, digest = connection.execute('SELECT count(*),bit_xor(hash(f)) FROM analytics.fact_housing_observation f').fetchone()
    path = out / 'canonical_preservation.json'
    before = json.loads(path.read_text()) if path.exists() else dict(before_fact_count=count, before_fact_hash=digest)
    if (before['before_fact_count'], before['before_fact_hash']) != (count, digest):
        raise ValueError('Canonical observations changed during interpolation')
    before.update(after_fact_count=count, after_fact_hash=digest, unchanged=True,
                  previous_files_unchanged=len(expected), verified_at_utc=datetime.now(timezone.utc).isoformat())
    dump(path, before)
    return before


def assemble(root, out):
    """Current adopted jobs only; every imputed input is documented separately."""
    destination = out / 'stata_input'
    (destination / 'data').mkdir(parents=True, exist_ok=True)
    panels, specs, jobs, refs, selected, contracts = [], [], [], [], [], []
    for part in ('county', 'zip'):
        folder = out / part
        native = folder / 'stata_input' if (folder / 'stata_input').exists() else folder
        panels.append(pd.read_csv(native / 'model_panel.csv' if (native / 'model_panel.csv').exists() else folder / 'model_panel.csv'))
        specs.append(pd.read_csv(native / 'model_specifications.csv'))
        jobs.append(pd.read_csv(native / 'forecast_jobs.csv'))
        refs.append(pd.read_csv(native / 'python_reference_forecasts.csv'))
        selected.append(pd.read_csv(native / 'selected_models.csv'))
        contracts.append(pd.read_csv(native / 'variable_contract.csv' if (native / 'variable_contract.csv').exists() else folder / 'variable_contract.csv'))
    panel = pd.concat(panels, ignore_index=True)
    panel['month'] = pd.PeriodIndex(panel.month, freq='M').astype(str)
    if panel.duplicated(['geo_level', 'geo_id', 'month']).any():
        raise ValueError('Ambiguous native input panel')
    spec = pd.concat(specs, ignore_index=True).drop_duplicates()
    job = pd.concat(jobs, ignore_index=True)
    # This isolated handoff contains the adopted current policy only. Upstream
    # ZIP exports label these jobs operational because they coexist with the
    # baseline elsewhere; there is no competing baseline in this package.
    # Keep that lineage, but align the native selected-map join with the actual
    # job role so 05_generate_forecasts.do does not drop every ZIP selection.
    if not job.phase.eq('current').all():
        raise ValueError('Interpolation native handoff accepts current jobs only')
    upstream_phase = job['source_phase'].fillna('') if 'source_phase' in job else pd.Series('', index=job.index)
    if not upstream_phase.isin(['', 'operational']).all():
        raise ValueError('Unknown upstream source phase in interpolation handoff')
    job['upstream_source_phase'] = upstream_phase
    job['source_phase'] = ''
    reference = pd.concat(refs, ignore_index=True)
    contract = pd.concat(contracts, ignore_index=True)[['alias','variable_id','transformation']].drop_duplicates()
    selections = pd.concat(selected, ignore_index=True).drop_duplicates()
    if spec.spec_id.duplicated().any() or job.job_id.duplicated().any() or contract.alias.duplicated().any():
        raise ValueError('Duplicate native specification, job or alias')
    if reference.duplicated(['job_id', 'outcome']).any():
        raise ValueError('Duplicate native point reference')
    panel.to_csv(destination / 'data/model_panel.csv', index=False)
    spec.to_csv(destination / 'model_specifications.csv', index=False)
    job.to_csv(destination / 'forecast_jobs.csv', index=False)
    reference.to_csv(destination / 'python_reference_forecasts.csv', index=False)
    selections.to_csv(destination / 'selected_models.csv', index=False)
    contract.to_csv(destination / 'data/variable_contract.csv', index=False)
    manifest = dict(as_of=AS_OF, exported_at_utc=datetime.now(timezone.utc).isoformat(),
        source='Canonical live DuckDB plus separately validated analytics.forecast_input_imputations; original observations unchanged',
        csv_sha256={p.relative_to(destination).as_posix(): sha(p) for p in destination.rglob('*.csv')},
        job_count=len(job), point_reference_count=len(reference), stata_execution_verified=False,
        current_job_role='Adopted current policy only; source_phase is ordinary current for native selected-map joins; upstream_source_phase preserves original export lineage',
        current_output_scope='Native current_forecasts.csv contains selected 3/6/12-month jobs; all_forecasts.csv also contains unique March five-step jobs. Python current_forecasts.csv retains the policy-specific March expansion.',
        interpolation='Only October 2025 county unemployment and LA metro CPI; arithmetic mean of adjacent monthly levels',
        uncertainty='Point forecasts condition on imputed values; imputation uncertainty is not integrated into posterior bands',
        historical_vintages='Not reconstructed; post-gap comparisons are revised-history assessments')
    dump(destination / 'input_manifest.json', manifest)
    from stata.audit_contract import inspect_contract
    audit = inspect_contract(destination)
    if audit['warnings']:
        raise ValueError('Adopted current native selection map is incomplete: ' + str(audit['warnings']))
    dump(out / 'stata_static_contract_audit.json', audit)
    dump(out / 'stata_point_reconciliation.json', dict(status='pending_native_stata_execution',
         native_output_present=False, cross_platform_reconciled=False,
         reason='No licensed local Stata installation; Python and static checks are not native execution.'))
    return manifest


def package(root, out):
    path = root / 'output/forecasting/BVAR_Interpolation_Delivery_2026_12_10.zip'
    files = [p for p in out.rglob('*') if p.is_file() and p.suffix in {'.csv', '.json', '.log'}
             and 'pdf_review' not in p.parts and p.name not in {'delivery_manifest.json', 'package_verification.json'}]
    files += [p for p in (root / 'stata').glob('*') if p.suffix in {'.do', '.py', '.md'}]
    files += [root / 'run_interpolated_forecasting.py', root / 'config/forecasting_interpolation.json',
              root / 'docs/forecasting_interpolation.md', root / 'metadata/forecast_interpolation_dictionary.csv',
              root / 'docs/forecasting_assumptions_and_failures.md', root / 'docs/forecasting_results.md',
              root / 'metadata/final_forecast_dictionary.csv',
              root / 'output/pdf/BVAR_Interpolation_2026_12_10.pdf']
    files += list((root / 'src/forecasting').glob('interpolation*.py'))
    files = sorted(set(files))
    manifest = {p.relative_to(root).as_posix(): sha(p) for p in files}
    note = ('October 2025 macro interpolation research delivery. Original observations remain unchanged.\n'
            'Native Stata execution is UNVERIFIED. A licensed Stata 17+ installation is required.\n'
            'Run: do "stata/run_all.do" "FULL_PROJECT_ROOT" "" "" "0" "output/forecasting/interpolation_2026_12_10"\n'
            'Inputs contain explicitly imputed unemployment/CPI values; read the guide and provenance before use.\n'
            'The complete working project and writable DuckDB must be provisioned separately for Python reruns.\n'
            'No database snapshot, source archive, runtime or license is bundled.\n')
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.writestr('READ_THIS_FIRST.txt', note)
        archive.writestr('delivery_checksums.json', json.dumps(manifest, indent=2))
        for file in files:
            archive.write(file, file.relative_to(root).as_posix())
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise ValueError('ZIP integrity failure')
    dump(out / 'delivery_manifest.json', dict(path=str(path), sha256=sha(path), files=len(files)+2,
         database_snapshot_included=False, stata_execution_verified=False))
    return path


def run(root, *, stage='all', output=None, config=None):
    root = Path(root).resolve()
    from .interpolation import prepare_layer, load_layer, read_config
    settings = read_config(config)
    out = Path(output).resolve() if output else root / settings['output_directory']
    out.mkdir(parents=True, exist_ok=True)
    database = root / 'database/housing.duckdb'
    source = root / BASE
    stages = ['inputs', 'county', 'zip', 'assemble', 'report', 'package'] if stage == 'all' else [stage]
    for name in stages:
        print('START interpolation_' + name, flush=True)
        if name == 'inputs':
            capture_preservation(root, out)
            prepare_layer(database, out / 'inputs', config=settings)
        elif name == 'county':
            from .interpolation_county import run_county_interpolation
            run_county_interpolation(database, source / 'county', out / 'county', load_layer(database, config=settings))
        elif name == 'zip':
            from .interpolation_zip import run as run_zip
            run_zip(database, source / 'zip', out / 'zip', load_layer(database, config=settings), as_of=AS_OF)
        elif name == 'assemble':
            assemble(root, out)
        elif name == 'report':
            from .interpolation_report import build_report
            build_report(root, out)
        elif name == 'package':
            package(root, out)
        else:
            raise ValueError('Unknown interpolation stage')
        verify_preservation(root, out)
        print('DONE interpolation_' + name, flush=True)
    return out
