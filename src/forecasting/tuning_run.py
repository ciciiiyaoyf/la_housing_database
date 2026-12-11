"""Reproducible BVAR grid search from live DuckDB; numerical evidence only.

Historical selection uses validation only. Existing experiments, finished
documents, canonical facts and archived raw sources are never overwritten.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import itertools
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd

from . import final_county, final_zip
from .final_core import benchmark
from .interpolation import load_layer, overlay_panel, prepare_layer
from .recent_run import current_origin, identity, load_zip_inputs, specifications
from .recent_windows import training_start
from .tuning_core import prepare_design, fit_prepared, predict
from .tuning_selection import score_forecasts, select_validation

CHOICE_FILES=['selected_bvar','family_selected_bvar','finite_bvar_sensitivity','family_finite_bvar_sensitivity',
              'baseline_bvar','family_baseline_bvar','family_finite_baseline_bvar','selected_AR3','selected_NAIVE']


def code_fingerprint():
    directory=Path(__file__).parent
    names=['tuning_run.py','tuning_core.py','tuning_selection.py','final_core.py','final_county.py',
           'final_zip.py','recent_run.py','recent_windows.py','interpolation.py','payment_bvar.py']
    return hashlib.sha256(''.join(name+digest(directory/name) for name in names).encode()).hexdigest()


def panel_fingerprint(panel):
    values=pd.util.hash_pandas_object(panel,index=True).to_numpy().tobytes()
    return hashlib.sha256('|'.join(panel.columns).encode()+values).hexdigest()


def dump(path, obj):
    Path(path).write_text(json.dumps(obj,indent=2,default=str)+'\n',encoding='utf-8')


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def validate_config(config):
    val=[pd.Period(x,'M') for x in config['validation_origins']]
    later=[pd.Period(x,'M') for x in config['assessment_origins']]
    if len(set(val))!=len(val) or len(set(later))!=len(later):
        raise ValueError('Duplicate forecast origins')
    if max(val)+max(config['horizons'])>=min(later):
        raise ValueError('Validation target periods overlap later forecast origins')
    if not set(config['lags']).issubset({1,3,6}) or max(config['lags'])>config['common_holdback']:
        raise ValueError('Invalid lag/holdback grid')
    if any(x<=0 for x in config['prior_lambdas']):
        raise ValueError('Nonpositive prior grid')
    if set(config['rate_modes'])!={'level','difference'}:
        raise ValueError('Rate representation grid must retain level and difference')


def variants(spec,config):
    modes=config['rate_modes'] if 'm' in spec['variables'] else ['level']
    for window,lag,seasonal,mode in itertools.product(config['windows'],config['lags'],config['seasonal_options'],modes):
        means=config['rate_prior_means'] if mode=='level' and 'm' in spec['variables'] else ([0.] if mode=='difference' else [1.])
        yield window,lag,seasonal,mode,list(itertools.product(config['prior_lambdas'],means))


def candidate_id(spec_id,window_id,lag,lam,mode,mean,seasonal):
    return f'{spec_id}|{window_id}|p{lag}|l{lam:g}|{mode}|m{mean:g}|s{int(seasonal)}'


def setting(spec,window,lag,lam,mode,mean,seasonal):
    return dict(spec_id=spec['spec_id'],family=spec['family'],cohort=spec['cohort'],estimator='BVAR',
        variables='|'.join(spec['variables']),window_id=window['window_id'],window_months=window['months'],
        lag=lag,prior_lambda=lam,rate_mode=mode,rate_prior_mean=mean,seasonal=bool(seasonal),
        candidate_id=candidate_id(spec['spec_id'],window['window_id'],lag,lam,mode,mean,seasonal),
        baseline=bool(lag==3 and lam==.2 and mode=='level' and mean==1. and not seasonal))


def save_frame(frame,path):
    path=Path(path)
    if not len(frame):
        frame=pd.DataFrame({'status':pd.Series(dtype=str)})
    frame.to_parquet(path,index=False)


def read_frame(path):
    frame=pd.read_parquet(path)
    return frame if len(frame) else pd.DataFrame()


def _score_and_select(forecasts, config, directory):
    scores=score_forecasts(forecasts,config)
    if 'baseline' not in scores:
        scores['baseline']=pd.Series(dtype=bool)
    save_frame(scores,directory/'validation_scores.parquet')
    results={}
    for stable,name in [(True,'selected_bvar'),(False,'finite_bvar_sensitivity')]:
        for per_family in (False,True):
            key=('family_' if per_family else '')+name
            results[key]=select_validation(scores,config,require_stable=stable,per_family=per_family)
    baseline=scores[(scores.estimator=='BVAR') & scores.baseline.eq(True)]
    results['baseline_bvar']=select_validation(baseline,config)
    results['family_baseline_bvar']=select_validation(baseline,config,per_family=True)
    results['family_finite_baseline_bvar']=select_validation(baseline,config,per_family=True,require_stable=False)
    for est in ('AR3','NAIVE'):
        results['selected_'+est]=select_validation(scores[scores.estimator.eq(est)],config,only_bvar=False)
    for name,frame in results.items():
        save_frame(frame,directory/(name+'.parquet'))
    return results


def evaluate_geography(gid,panel,geo_level,config,directory,source_hash=None):
    """Worker receives only panels freshly read from the live DB by its parent."""
    started=time.monotonic(); directory=Path(directory); directory.mkdir(parents=True,exist_ok=True)
    records,diagnostics,failures=[],[],[]
    base=dict(geo_level=geo_level,geo_id=gid,phase='validation')
    for spec in specifications(geo_level):
        if geo_level=='county' and spec['family']=='M8' and gid!='COUNTY_06037':
            continue
        variables=spec['variables']
        for window,lag,seasonal,mode,prior_grid in variants(spec,config):
            for date in config['validation_origins']:
                origin=pd.Period(date,'M')
                prep_fields=base|dict(origin=date,train_end=date,spec_id=spec['spec_id'],family=spec['family'],
                    window_id=window['window_id'],lag=lag,seasonal=seasonal,rate_mode=mode)
                try:
                    start=training_start(panel,variables,origin,window)
                    prepared=prepare_design(panel,variables,start,origin,lag=lag,holdback=config['common_holdback'],
                        minimum_responses=config['minimum_response_rows'],rate_mode=mode,seasonal=seasonal)
                except (ValueError,KeyError,np.linalg.LinAlgError,FloatingPointError) as exc:
                    failures.append(prep_fields|dict(stage='prepare',failed_candidates=len(prior_grid),reason=str(exc)))
                    continue
                for lam,mean in prior_grid:
                    job=base|setting(spec,window,lag,lam,mode,mean,seasonal)|dict(origin=date,train_end=date,
                        train_start=str(start),level_months=len(prepared.raw),response_rows=prepared.n,q=prepared.q)
                    try:
                        fitted=fit_prepared(prepared,prior_lambda=lam,rate_prior_mean=mean)
                        predicted=predict(fitted,max(config['horizons']))
                        job.update(stable=bool(fitted.radius<1),spectral_radius=float(fitted.radius))
                        diagnostics.append(job|dict(status='fitted'))
                        for outcome in spec['outcomes']:
                            for h in config['horizons']:
                                target=origin+h
                                actual=float(panel.at[target,outcome]) if target in panel.index else np.nan
                                value=float(predicted[h-1,variables.index(outcome)])
                                records.append(job|dict(outcome=outcome,horizon=h,target_month=str(target),
                                    origin_value=float(panel.at[origin,outcome]),predicted=value,actual=actual,error=value-actual))
                    except (ValueError,KeyError,np.linalg.LinAlgError,FloatingPointError) as exc:
                        failures.append(job|dict(stage='fit',failed_candidates=1,reason=str(exc)))
    for outcome in (['p','r'] if geo_level=='zip' else ['p','r','i','s']):
        for window,date,estimator in itertools.product(config['windows'],config['validation_origins'],['AR3','NAIVE']):
            origin=pd.Period(date,'M')
            job=base|dict(spec_id=f'{geo_level}_{estimator}_{outcome}',family=estimator,estimator=estimator,
                cohort='price_rent' if outcome=='r' else 'price_only',variables=outcome,window_id=window['window_id'],
                window_months=window['months'],lag=3 if estimator=='AR3' else 0,prior_lambda=0.,rate_mode='level',
                rate_prior_mean=0.,seasonal=False,baseline=False,origin=date,train_end=date,
                candidate_id=f'{geo_level}_{estimator}_{outcome}|{window["window_id"]}',q=4 if estimator=='AR3' else 0)
            try:
                start=training_start(panel,[outcome],origin,window)
                predicted,radius=benchmark(panel,outcome,start,origin,estimator,max(config['horizons']))
                job.update(train_start=str(start),level_months=origin.ordinal-start.ordinal+1,
                    response_rows=origin.ordinal-start.ordinal-6,stable=bool(radius<1),spectral_radius=float(radius))
                diagnostics.append(job|dict(status='fitted'))
                for h in config['horizons']:
                    target=origin+h; actual=float(panel.at[target,outcome]) if target in panel.index else np.nan
                    value=float(predicted[h-1]); records.append(job|dict(outcome=outcome,horizon=h,target_month=str(target),
                        origin_value=float(panel.at[origin,outcome]),predicted=value,actual=actual,error=value-actual))
            except (ValueError,KeyError,np.linalg.LinAlgError,FloatingPointError) as exc:
                failures.append(job|dict(stage='benchmark',failed_candidates=1,reason=str(exc)))
    forecasts=pd.DataFrame(records)
    save_frame(forecasts,directory/'validation_forecasts.parquet')
    save_frame(pd.DataFrame(diagnostics),directory/'fit_diagnostics.parquet')
    save_frame(pd.DataFrame(failures),directory/'failures.parquet')
    choices=_score_and_select(forecasts,config,directory)
    manifest=dict(geo_id=gid,geo_level=geo_level,fits=len(diagnostics),failures=len(failures),
        forecasts=len(forecasts),elapsed_seconds=round(time.monotonic()-started,2),
        selected_bvar=len(choices['selected_bvar']),config_sha256=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest(),
        source_code_sha256=source_hash or code_fingerprint(),panel_sha256=panel_fingerprint(panel),
        output_sha256={p.name:digest(p) for p in directory.glob('*.parquet')})
    dump(directory/'manifest.json',manifest)
    return manifest


def evaluate_choices(panels,geo_level,output,config,layer):
    names=CHOICE_FILES
    frames={name:[] for name in names}; records=[]; failures=[]
    for gid,panel in sorted(panels.items()):
        directory=output/'geographies'/gid
        local=[]
        for name in names:
            selected=read_frame(directory/(name+'.parquet'))
            if len(selected):
                frames[name].append(selected)
                local.append(selected)
        if not local: continue
        choices=pd.concat(local,ignore_index=True).drop_duplicates(['candidate_id','outcome','horizon'])
        for _,row in choices.iterrows():
            window=next(w for w in config['windows'] if w['window_id']==row.window_id)
            variables=row.variables.split('|'); outcome=row.outcome; horizon=int(row.horizon)
            endpoint=current_origin(panel,outcome)
            schedule=[('assessment',pd.Period(x,'M')) for x in config['assessment_origins']]
            if endpoint is not None: schedule.append(('current',endpoint))
            for phase,origin in schedule:
                use=overlay_panel(panel,gid,final_county.ALIASES if geo_level=='county' else final_zip.ALIASES,origin,layer)[0] if phase=='current' else panel
                job={k:row[k] for k in ['geo_level','geo_id','spec_id','family','cohort','estimator','candidate_id','variables',
                    'window_id','lag','prior_lambda','rate_mode','rate_prior_mean','seasonal','baseline']}
                job.update(phase=phase,origin=str(origin),train_end=str(origin),outcome=outcome,horizon=horizon)
                try:
                    start=training_start(use,variables,origin,window)
                    if row.estimator=='BVAR':
                        prep=prepare_design(use,variables,start,origin,lag=int(row.lag),holdback=config['common_holdback'],
                            minimum_responses=config['minimum_response_rows'],rate_mode=row.rate_mode,seasonal=bool(row.seasonal))
                        fitted=fit_prepared(prep,prior_lambda=float(row.prior_lambda),rate_prior_mean=float(row.rate_prior_mean))
                        value=float(predict(fitted,horizon)[horizon-1,variables.index(outcome)]); radius=fitted.radius;q=fitted.q
                    else:
                        path,radius=benchmark(use,outcome,start,origin,row.estimator,horizon);value=float(path[-1]);q=int(row.q)
                    target=origin+horizon
                    actual=float(panel.at[target,outcome]) if target in panel.index else np.nan
                    fills=int((panel.loc[start:origin,variables].isna()&use.loc[start:origin,variables].notna()).to_numpy().sum())
                    records.append(job|dict(train_start=str(start),level_months=origin.ordinal-start.ordinal+1,
                        response_rows=origin.ordinal-start.ordinal-6,q=q,stable=bool(radius<1),spectral_radius=float(radius),
                        target_month=str(target),predicted=value,actual=actual,error=value-actual,
                        origin_value=float(panel.at[origin,outcome]),imputed_training_cells=fills))
                except (ValueError,KeyError,np.linalg.LinAlgError,FloatingPointError) as exc:
                    failures.append(job|dict(reason=str(exc)))
    for name,parts in frames.items():
        frame=pd.concat(parts,ignore_index=True) if parts else pd.DataFrame()
        frame.to_csv(output/(name+'.csv'),index=False)
    forecasts=pd.DataFrame(records)
    save_frame(forecasts,output/'selected_later_current_forecasts.parquet')
    pd.DataFrame(failures).to_csv(output/'selected_later_current_failures.csv',index=False)
    later=score_forecasts(forecasts[forecasts.phase.eq('assessment')] if len(forecasts) else forecasts,config)
    later.to_csv(output/'selected_assessment_scores.csv',index=False)
    for name,parts in frames.items():
        if not parts: continue
        selected=pd.concat(parts,ignore_index=True)
        keys=['geo_level','geo_id','candidate_id','outcome','horizon']
        fields=keys+['n','rmse','mae','complete','stable_all','max_radius','train_start_min','train_start_max']
        merged=selected.rename(columns={c:'validation_'+c for c in fields if c not in keys}).merge(
            later[fields].rename(columns={c:'assessment_'+c for c in fields if c not in keys}),on=keys,how='left',validate='one_to_one')
        merged['assessment_used_for_selection']=False
        merged.to_csv(output/(name+'_comparison.csv'),index=False)
    return dict(later_current_forecasts=len(forecasts),later_current_failures=len(failures))


def transformation_records(geo_level):
    aliases=final_county.ALIASES if geo_level=='county' else final_zip.ALIASES
    records=[]
    for alias,variable in aliases.items():
        records.append(dict(alias=alias,variable_id=variable,variant='level',
            formula='percentage-point level' if alias in ('m','u','cu') else '100*log(value[t]/value[t-1])',
            inverse='identity' if alias in ('m','u','cu') else 'origin_value*exp(cumulative_prediction/100)',
            missing_policy='reject internal gaps; no housing fills; flagged authorized macro overlay current only'))
    records.append(dict(alias='m',variable_id=aliases['m'],variant='difference',formula='m[t]-m[t-1] in percentage points',
        inverse='origin_rate+cumulative_predicted_changes',missing_policy='same observed response sample; first transformed month discarded'))
    records.append(dict(alias='month_Feb_to_Dec',variable_id='forecast_calendar_month_dummies',variant='seasonal',
        formula='11 deterministic monthly indicators; January reference',inverse='included in recursive forecast equation',
        missing_policy='calendar only; no observation imputation'))
    return records


def run(root,config_path,stage,workers=4,resume=False,limit=None):
    root=Path(root).resolve(); config=json.loads(Path(config_path).read_text(encoding='utf-8'));validate_config(config)
    database=root/'database/housing.duckdb'; output=root/config['output_directory']
    before=identity(database); source_hash=code_fingerprint(); output.mkdir(parents=True,exist_ok=True)
    if (output/'resolved_config.json').exists() and json.loads((output/'resolved_config.json').read_text())!=config:
        raise ValueError('Changed tuning grid requires a new output directory')
    if (output/'live_database_identity.json').exists() and json.loads((output/'live_database_identity.json').read_text())!=before:
        raise ValueError('Live database changed; choose a new run output directory')
    dump(output/'resolved_config.json',config);dump(output/'live_database_identity.json',before)
    if stage=='inputs':
        prepare_layer(database,output/'macro_inputs',root/'config/forecasting_interpolation.json')
        result={'macro_layer':'rebuilt with unchanged authorization'}
    elif stage in ('county','zip'):
        directory=output/stage;directory.mkdir(exist_ok=True)
        panels=final_county.load_inputs(database,directory,as_of=config['as_of'])[0] if stage=='county' else load_zip_inputs(database,directory,config)
        if limit is not None: panels=dict(list(sorted(panels.items()))[:limit])
        pd.DataFrame(transformation_records(stage)).to_csv(directory/'transformation_log.csv',index=False)
        pd.DataFrame(transformation_records(stage)).to_csv(directory/'tuning_variable_dictionary.csv',index=False)
        config_hash=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
        pending=[]; completed=[]
        for gid,panel in sorted(panels.items()):
            dest=directory/'geographies'/gid; manifest=dest/'manifest.json'
            if resume and manifest.exists():
                saved=json.loads(manifest.read_text())
                required={n+'.parquet' for n in CHOICE_FILES}|{'validation_scores.parquet','validation_forecasts.parquet','fit_diagnostics.parquet','failures.parquet'}
                if (saved.get('geo_id')!=gid or saved.get('geo_level')!=stage or saved['config_sha256']!=config_hash
                    or saved.get('source_code_sha256')!=source_hash or saved.get('panel_sha256')!=panel_fingerprint(panel)
                    or not required.issubset(saved['output_sha256'])
                    or any(not (dest/n).is_file() or digest(dest/n)!=h for n,h in saved['output_sha256'].items())):
                    raise ValueError('Changed or mixed completed geography '+gid)
                completed.append(saved)
            else: pending.append((gid,panel,stage,config,dest,source_hash))
        started=time.monotonic()
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures={pool.submit(evaluate_geography,*args):args[0] for args in pending}
            for future in as_completed(futures):
                result=future.result();completed.append(result)
                print(json.dumps(dict(stage=stage,done=len(completed),total=len(panels),last=result['geo_id'],
                    elapsed_seconds=round(time.monotonic()-started,1),last_fits=result['fits'])),flush=True)
        layer=load_layer(database,root/'config/forecasting_interpolation.json')
        result=evaluate_choices(panels,stage,directory,config,layer)
        result.update(geographies=len(panels),fits=sum(x['fits'] for x in completed),
            validation_forecasts=sum(x['forecasts'] for x in completed),partial_geography_limit=limit)
        dump(directory/'run_manifest.json',dict(config=config,live_identity=before,**result))
    elif stage=='finance':
        from .tuning_finance import run as run_finance
        result=run_finance(database,output/'finance',config)
    elif stage=='summarize':
        from .tuning_evidence import build_summary
        result=build_summary(output,config)
    else: raise ValueError('Unknown stage')
    after=identity(database)
    if before!=after:raise ValueError('Canonical facts changed during tuning; results cannot be compared')
    if code_fingerprint()!=source_hash:raise ValueError('Forecasting source code changed during tuning; rerun this stage')
    dump(output/(stage+'_verification.json'),dict(canonical_before=before,canonical_after=after,
        canonical_facts_unchanged=True,source_code_sha256=source_hash,
        config_sha256=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest(),result=result))
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=Path('config/forecasting_tuning.json'))
    parser.add_argument('--stage',choices=['inputs','county','zip','finance','summarize'],required=True)
    parser.add_argument('--workers',type=int,default=4)
    parser.add_argument('--resume',action='store_true')
    parser.add_argument('--limit-geographies',type=int)
    args=parser.parse_args()
    if args.workers<1:parser.error('workers must be positive')
    print(json.dumps(run(Path.cwd(),args.config,args.stage,args.workers,args.resume,args.limit_geographies),indent=2))


if __name__=='__main__':main()
