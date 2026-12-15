"""Fresh, separately published research comparison of full/60/48-month fits.

All observations are read from live DuckDB. The historical assessment never
selects a window or family. Existing fixed-experiment outputs remain untouched.
"""
from __future__ import annotations
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import duckdb
import numpy as np
import pandas as pd

from . import final_county, final_zip
from .final_core import fit, benchmark
from .payment_bvar import iterate
from .interpolation import prepare_layer, load_layer, overlay_panel, _fact_identity
from .recent_windows import training_start, aggregate_scores, rank_validation


def dump(path, value):
    Path(path).write_text(json.dumps(value, indent=2, default=str), encoding='utf-8')


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def identity(database):
    with duckdb.connect(str(database), read_only=True) as connection:
        count, fingerprint = _fact_identity(connection)
    return {'canonical_rows': int(count), 'canonical_value_provenance_hash': str(fingerprint)}


def _read_required(path):
    path = Path(path)
    if not path.is_file():
        raise ValueError(f'Missing completed dependency: {path}')
    return json.loads(path.read_text(encoding='utf-8'))


def _config_digest(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _check_saved_config(output, config, *, required=False):
    path = output/'resolved_config.json'
    if required or path.exists():
        if _read_required(path) != config:
            raise ValueError('Saved run configuration differs; use a new output directory for a changed experiment')


def _check_completed(output, stage, config, live_identity):
    # Original all-stage runs wrote one final receipt. Accept that format only
    # when the saved stage manifests and identities also reconcile below.
    receipt_path = output/(stage+'_verification.json')
    if not receipt_path.exists():
        receipt_path = output/'all_verification.json'
    receipt = _read_required(receipt_path)
    if (receipt.get('canonical_facts_unchanged') is not True
            or receipt.get('canonical_before') != live_identity
            or receipt.get('canonical_after') != live_identity):
        raise ValueError(f'{stage} dependency was not completed against the current live database; rerun it')
    expected = receipt.get('config_sha256')
    if expected is not None and expected != _config_digest(config):
        raise ValueError(f'{stage} dependency configuration does not match this run')


def _check_hashes(directory, manifest, names):
    for name in names:
        path = directory/name
        if name not in manifest or not path.is_file() or digest(path) != manifest[name]:
            raise ValueError(f'Changed or unverified dependency artifact: {path}')


def verify_dependencies(output, config, live_identity, stage):
    """Reject stale/mixed saved stages before consuming them or writing output.

    These checks read only run receipts and declared artifacts. They never
    substitute exported observations for live model inputs.
    """
    output = Path(output)
    _check_saved_config(output, config, required=stage in ('county', 'zip', 'summarize'))
    if stage in ('county', 'zip'):
        _check_completed(output, 'inputs', config, live_identity)
        if _read_required(output/'live_database_identity.json') != live_identity:
            raise ValueError('Prepared inputs do not match the current live database; rerun inputs')
    if stage == 'summarize':
        for dependency in ('county', 'zip'):
            _check_completed(output, dependency, config, live_identity)
            directory = output/dependency
            if _read_required(directory/'live_database_identity.json') != live_identity:
                raise ValueError(f'{dependency} results do not match the current live database; rerun them')
            manifest = _read_required(directory/'run_manifest.json')
            if manifest.get('config') != config:
                raise ValueError(f'{dependency} results use a different configuration')
            _check_hashes(directory, manifest.get('output_sha256', {}), ('scores.csv', 'forecasts.csv'))
        _check_completed(output, 'finance', config, live_identity)
        directory = output/'finance'
        saved = _read_required(directory/'resolved_config.json')
        if any(saved.get(key) != value for key, value in config.items()):
            raise ValueError('Financing results use a different configuration')
        _check_hashes(directory, _read_required(directory/'artifact_manifest.json'),
                      ('scores.csv', 'run_summary.json', 'resolved_config.json'))


def validate_schedule(config):
    validation = [pd.Period(x, 'M') for x in config['validation_origins']]
    assessment = [pd.Period(x, 'M') for x in config['assessment_origins']]
    if len(set(validation)) != len(validation) or len(set(assessment)) != len(assessment):
        raise ValueError('Duplicate forecast origins')
    if max(validation) + max(config['horizons']) >= min(assessment):
        raise ValueError('Validation targets overlap or follow assessment origins')
    if (config['lag'], config['prior_lambda'], config['common_holdback']) != (3, .2, 6):
        raise ValueError('This experiment changes windows only, not lag/prior/holdback')
    if set(x['window_id'] for x in config['windows']) != {'full', 'rolling60', 'rolling48'}:
        raise ValueError('Unexpected window search')
    expected = {'full': None, 'rolling60': 60, 'rolling48': 48}
    if len(config['windows']) != 3 or any(w['months'] != expected[w['window_id']] or w['floor'] != '2015-01' for w in config['windows']):
        raise ValueError('Window policy must remain full/60/48 with January 2015 floor')
    if config['minimum_response_rows'] != 36 or config['horizons'] != [3,6,12]:
        raise ValueError('Minimum responses and forecast horizons are fixed')


def load_zip_inputs(database, output, config):
    output.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(database), read_only=True) as connection:
        zips = sorted(x[0] for x in connection.execute("SELECT DISTINCT postal_zip FROM metadata.geography WHERE county_fips='06037' AND postal_zip IS NOT NULL").fetchall())
        gids = ['ZIP_' + str(z) for z in zips]
        facts = connection.execute('''SELECT f.*, fm.relative_path AS archive_path
            FROM analytics.fact_housing_observation f LEFT JOIN raw.file_manifest fm
            ON (f.source_id,f.source_vintage,f.retrieved_at,f.source_filename,f.checksum_sha256)
             =(fm.source_id,fm.data_vintage,fm.retrieved_at,fm.source_filename,fm.checksum_sha256)
            WHERE f.geo_id IN (SELECT unnest(?)) AND f.variable_id IN (SELECT unnest(?))
            ORDER BY f.geo_id,f.variable_id,f.observation_date''',
            [gids+['COUNTY_06037','US','METRO_31080'],list(final_zip.ALIASES.values())]).df()
    facts = facts[~(facts.geo_id.eq('COUNTY_06037') & facts.variable_id.isin(['zhvi','zori_smoothed_sa']))].copy()
    dates = pd.to_datetime(facts.observation_date)
    if not dates.dt.is_month_end.all():
        raise ValueError('Non-month-end source observation')
    facts[dates > pd.Timestamp(config['as_of'])].to_csv(output/'unfinished_month_exclusions.csv', index=False)
    facts = facts[dates <= pd.Timestamp(config['as_of'])].copy()
    facts['month'] = pd.to_datetime(facts.observation_date).dt.to_period('M')
    if facts.duplicated(['geo_id','variable_id','month']).any():
        raise ValueError('Duplicate fact key or ambiguous manifest match')
    observed = facts[facts.value.notna()]
    if observed.archive_path.isna().any() or not observed.checksum_sha256.str.fullmatch('[a-fA-F0-9]{64}',na=False).all():
        raise ValueError('Missing exact source lineage')
    if observed.is_imputed.fillna(True).any() or observed.is_interpolated.fillna(True).any():
        raise ValueError('Canonical inputs must not contain unclassified fills')
    facts.to_csv(output/'input_values_and_provenance.csv', index=False)
    lookup = {(g,v):pd.Series(x.value.to_numpy(float),index=pd.PeriodIndex(x.month,freq='M'))
              for (g,v),x in facts.groupby(['geo_id','variable_id'])}
    calendar = pd.period_range('2015-01', pd.Period(config['as_of'][:7],'M'), freq='M')
    panels, coverage, flat = {}, [], []
    for gid in gids:
        panel = pd.DataFrame(index=calendar)
        for alias, variable in final_zip.ALIASES.items():
            source_geo = gid if alias in ('p','r') else 'US' if alias=='m' else 'METRO_31080' if alias=='c' else 'COUNTY_06037'
            panel[alias] = lookup.get((source_geo,variable),pd.Series(dtype=float))
            good = panel[alias].dropna()
            coverage.append(dict(geo_id=gid,postal_zip=gid[4:],alias=alias,source_geo_id=source_geo,
                variable_id=variable,nonmissing=len(good),first_nonmissing=str(good.index.min()) if len(good) else '',
                latest_nonmissing=str(good.index.max()) if len(good) else ''))
        # Registration alone never establishes forecast eligibility.
        if panel['p'].notna().any():
            panels[gid] = panel
        q = panel.copy(); q.insert(0,'month',q.index.astype(str)); q.insert(0,'geo_id',gid)
        flat.append(q.reset_index(drop=True))
    pd.DataFrame(coverage).to_csv(output/'input_coverage.csv',index=False)
    pd.concat(flat,ignore_index=True).to_csv(output/'model_panel.csv',index=False)
    return panels


def specifications(geo_level):
    specs = final_county.configurations() if geo_level=='county' else final_zip.competitive_specifications()
    result = []
    for original in specs:
        s = dict(original)
        rent = s['spec_id'].endswith('price_rent')
        s['cohort'] = 'price_rent' if rent else 'price_only'
        s['outcomes'] = ['r'] if rent else (['p'] if geo_level=='zip' else [x for x in s['variables'] if x in ('p','i','s')])
        result.append(s)
    return result


def current_origin(panel, outcome):
    # Compare all current families and benchmarks at a common information date.
    cols = list(dict.fromkeys(['p', outcome]))
    complete = panel[cols].notna().all(axis=1)
    return complete[complete].index.max() if complete.any() else None


def bvar_predictions(fitted, horizon):
    predicted = iterate(fitted.beta,fitted.values,fitted.lag,horizon)
    for j, variable in enumerate(fitted.variables):
        if variable not in fitted.level_vars:
            with np.errstate(over='raise',invalid='raise'):
                predicted[:,j] = fitted.base[j]*np.exp(np.cumsum(predicted[:,j])/100)
    if not np.isfinite(predicted).all():
        raise ValueError('Nonfinite forecast')
    return predicted


def evaluate_panels(panels, geo_level, output, config, layer):
    """Fit every specified family/window from this run's live-loaded panels."""
    forecasts, diagnostics, failures = [], [], []
    aliases = final_county.ALIASES if geo_level=='county' else final_zip.ALIASES
    level_vars = frozenset({'m','u','cu'})
    specs = specifications(geo_level)
    started = time.monotonic()
    max_horizon = max(config['horizons'])
    for number, (gid, panel) in enumerate(sorted(panels.items()), 1):
        current_panels = {}
        for spec in specs:
            if spec['family']=='M8' and geo_level=='county' and gid!='COUNTY_06037':
                continue
            # A rent series absent entirely is a documented eligibility failure.
            variables = spec['variables']
            for window in config['windows']:
                schedule = [(phase,pd.Period(o,'M'),spec['outcomes']) for phase in ('validation','assessment') for o in config[phase+'_origins']]
                # Target and price share the current information date; system
                # inputs must be complete through it or the fit explicitly fails.
                endpoints = {}
                for outcome in spec['outcomes']:
                    endpoint = current_origin(panel,outcome)
                    if endpoint is not None: endpoints.setdefault(endpoint,[]).append(outcome)
                schedule += [('current',endpoint,outcomes) for endpoint,outcomes in endpoints.items()]
                for phase, origin, job_outcomes in schedule:
                    if phase=='current':
                        if origin not in current_panels:
                            current_panels[origin] = overlay_panel(panel,gid,aliases,origin,layer)[0]
                        use = current_panels[origin]
                    else:
                        use = panel
                    job = dict(geo_level=geo_level,geo_id=gid,cohort=spec['cohort'],family=spec['family'],
                        spec_id=spec['spec_id'],window_id=window['window_id'],window_months=window['months'],
                        estimator='BVAR',origin=str(origin),train_end=str(origin),phase=phase,
                        variables='|'.join(variables),information_status='revised-history research; no historical release-vintage reconstruction')
                    try:
                        start = training_start(use,variables,origin,window)
                        job['train_start'] = str(start)
                        fitted = fit(use,variables,start,origin,lag=config['lag'],prior_lambda=config['prior_lambda'],
                            holdback=config['common_holdback'],minimum_responses=config['minimum_response_rows'],level_vars=level_vars)
                        predicted = bvar_predictions(fitted,max_horizon)
                        filled = int((panel.loc[start:origin,variables].isna() & use.loc[start:origin,variables].notna()).to_numpy().sum())
                        job.update(stable=bool(fitted.radius<1),spectral_radius=float(fitted.radius),response_rows=fitted.n,
                            level_months=len(fitted.raw),imputed_training_cells=filled,status='fitted')
                        diagnostics.append(job.copy())
                        for outcome in job_outcomes:
                            j=variables.index(outcome)
                            for h in config['horizons']:
                                target=origin+h
                                actual=panel.at[target,outcome] if target in panel.index else np.nan
                                value=float(predicted[h-1,j])
                                forecasts.append(job | dict(outcome=outcome,horizon=h,target_month=str(target),
                                    origin_value=float(fitted.base[j]),predicted=value,actual=actual,error=value-actual))
                    except (ValueError,KeyError,np.linalg.LinAlgError,FloatingPointError) as exc:
                        failures.append(job | dict(status='failed',reason=str(exc)))
        # Target-only benchmarks have their own fit/completeness/stability gate.
        # Their windows and exact forecast dates match the family contest.
        for outcome in (['p','r'] if geo_level=='zip' else ['p','r','i','s']):
            for window in config['windows']:
                schedule=[(phase,pd.Period(o,'M')) for phase in ('validation','assessment') for o in config[phase+'_origins']]
                endpoint=current_origin(panel,outcome)
                if endpoint is not None: schedule.append(('current',endpoint))
                for phase,origin in schedule:
                    for estimator in ('AR3','NAIVE'):
                        job=dict(geo_level=geo_level,geo_id=gid,cohort='price_rent' if outcome=='r' else 'price_only',
                            family=estimator,spec_id=f'{geo_level}_{estimator}_{outcome}',estimator=estimator,
                            window_id=window['window_id'],window_months=window['months'],origin=str(origin),
                            train_end=str(origin),phase=phase,variables=outcome,imputed_training_cells=0,
                            information_status='target-only benchmark; revised history')
                        try:
                            start=training_start(panel,[outcome],origin,window)
                            job['train_start']=str(start)
                            values,radius=benchmark(panel,outcome,start,origin,estimator,max_horizon)
                            if not np.isfinite(values).all(): raise ValueError('Nonfinite benchmark forecast')
                            job.update(stable=bool(radius<1),spectral_radius=float(radius),level_months=origin.ordinal-start.ordinal+1,
                                response_rows=origin.ordinal-start.ordinal-6,status='fitted')
                            diagnostics.append(job.copy())
                            for h in config['horizons']:
                                target=origin+h; actual=panel.at[target,outcome] if target in panel.index else np.nan
                                value=float(values[h-1])
                                forecasts.append(job | dict(outcome=outcome,horizon=h,target_month=str(target),
                                    predicted=value,actual=actual,error=value-actual,origin_value=float(panel.at[origin,outcome])))
                        except (ValueError,KeyError,np.linalg.LinAlgError,FloatingPointError) as exc:
                            failures.append(job | dict(status='failed',reason=str(exc)))
        if number%20==0 or number==len(panels):
            print(json.dumps(dict(stage=geo_level,geographies_done=number,total=len(panels),fits=len(diagnostics),
                failed_jobs=len(failures),elapsed_seconds=round(time.monotonic()-started,1))),flush=True)
    f=pd.DataFrame(forecasts); d=pd.DataFrame(diagnostics); failures=pd.DataFrame(failures)
    f.to_csv(output/'forecasts.csv',index=False); d.to_csv(output/'fit_diagnostics.csv',index=False)
    failures.to_csv(output/'failures.csv',index=False)
    scores=aggregate_scores(f,config)
    scores.to_csv(output/'scores.csv',index=False)
    ranked=rank_validation(scores[scores.phase.eq('validation')].copy())
    ranked.to_csv(output/'validation_ranking.csv',index=False)
    dump(output/'run_manifest.json',dict(as_of=config['as_of'],geo_level=geo_level,geographies=len(panels),
        fits=len(d),failures=len(failures),forecasts=len(f),config=config,
        inputs='Fresh read of current DuckDB, no saved observations or forecast reuse',
        output_sha256={n:digest(output/n) for n in ['forecasts.csv','fit_diagnostics.csv','failures.csv','scores.csv','validation_ranking.csv']}))
    return f,scores


def run(root, config_path, output=None, stage='all'):
    root=Path(root).resolve(); database=root/'database/housing.duckdb'
    config=json.loads((root/config_path).read_text(encoding='utf-8')); validate_schedule(config)
    output=(root/(output or config['output_directory'])).resolve()
    # Bind the configuration before creating any receipts or per-study manifests.
    config['output_directory']=output.relative_to(root).as_posix()
    before=identity(database)
    stages=['inputs','county','zip','finance','summarize'] if stage=='all' else [stage]
    _check_saved_config(output, config)
    # Check a standalone stage before overwriting even the saved configuration.
    if stage != 'all':
        verify_dependencies(output, config, before, stage)
    output.mkdir(parents=True,exist_ok=True)
    dump(output/'resolved_config.json',config)
    for current in stages:
        verify_dependencies(output, config, before, current)
        print('START',current,flush=True)
        if current=='inputs':
            prepare_layer(database, output/'macro_inputs', root/'config/forecasting_interpolation.json', root)
            dump(output/'live_database_identity.json',before)
        elif current in ('county','zip'):
            out=output/current; out.mkdir(exist_ok=True)
            layer=load_layer(database,root/'config/forecasting_interpolation.json')
            panels=final_county.load_inputs(database,out,as_of=config['as_of'])[0] if current=='county' else load_zip_inputs(database,out,config)
            evaluate_panels(panels,current,out,config,layer)
            timestamp=datetime.now(timezone.utc).isoformat()
            aliases=final_county.ALIASES if current=='county' else final_zip.ALIASES
            pd.DataFrame([dict(alias=k,variable_id=v,transformation='percentage-point level' if k in ('m','u','cu') else '100*diff(log(value))',
                inverse='identity' if k in ('m','u','cu') else 'origin_value*exp(cumulative_prediction/100)',
                missing_policy='fail; only nine explicitly logged current macro midpoints allowed',
                window_policy='expanding2015 or trailing60/48 monthly levels; exact starts recorded',executed_at=timestamp)
                for k,v in aliases.items()]).to_csv(out/'transformation_log.csv',index=False)
            dump(out/'live_database_identity.json',before)
        elif current=='finance':
            from .recent_finance import run as run_finance
            run_finance(database,output/'finance',config)
        elif current=='summarize':
            from .recent_summary import build_summary
            build_summary(output,config)
        after_stage=identity(database)
        if before!=after_stage:
            raise ValueError('Live canonical facts changed during the stage; rerun before comparing results')
        dump(output/(current+'_verification.json'),dict(canonical_before=before,canonical_after=after_stage,
            canonical_facts_unchanged=True,config_sha256=_config_digest(config),
            completed_at_utc=datetime.now(timezone.utc).isoformat()))
        print('DONE',current,flush=True)
    after=identity(database)
    if before!=after: raise ValueError('Live canonical facts changed during the run; rerun before comparing results')
    dump(output/(stage+'_verification.json'),dict(canonical_before=before,canonical_after=after,
        canonical_facts_unchanged=True,config_sha256=_config_digest(config),completed_at_utc=datetime.now(timezone.utc).isoformat()))
