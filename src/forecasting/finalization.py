"""Retain M5 evidence and assemble transparent final forecasting deliverables."""
from __future__ import annotations
import json
import zipfile
from datetime import datetime,timezone
from pathlib import Path
import numpy as np
import pandas as pd
from .final_zip import sha,dump
from .payment_bvar import load_payment_inputs


def retain_m5(root,out,*,source=None,as_of="2026-12-10"):
    """Retain the M5 design, reconciling freshly refitted evidence to live inputs."""
    root,out=Path(root),Path(out)
    source=Path(source) if source is not None else root/'output/forecasting/m5_payment_revision_2026_12_10'
    source_config=json.loads((source/'resolved_config.json').read_text(encoding='utf-8'))
    out.mkdir(parents=True,exist_ok=True)
    panel,provenance,dictionary=load_payment_inputs(root/'database/housing.duckdb')
    old=pd.read_csv(source/'model_panel.csv',index_col='month')
    old.index=pd.PeriodIndex(old.index,freq='M')
    vs=['p','i','m','sale_price','pay20']
    if old.index.duplicated().any():
        raise ValueError('Duplicate M5 input months')
    fit_end=source_config['current_common_origin']
    expected=pd.period_range(source_config['train_start'],fit_end,freq='M')
    old=old.reindex(expected)[vs]
    current=panel.reindex(expected)[vs]
    if not np.isclose(old.to_numpy(),current.to_numpy(),rtol=1e-12,atol=1e-8,equal_nan=True).all():
        raise ValueError('Refitted M5 estimation inputs no longer reconcile with live DuckDB')
    configs={'rate_baseline':['p','i','m'], 'underlying_price_control':['p','i','m','sale_price'],
             'M5_payment_20pct':['p','i','m','pay20']}
    if source_config['models'] != configs:
        raise ValueError('M5 finalization must retain exactly the three authorized specifications')
    pred=pd.read_csv(source/'forecasts.csv')
    if (source/'fixed_target_month_forecasts.csv').exists():
        extra=pd.read_csv(source/'fixed_target_month_forecasts.csv')
        pred=pd.concat([pred,extra],ignore_index=True).drop_duplicates(
            ['phase','model_id','estimator','outcome','origin','horizon'])
    pred=pred[pred.model_id.isin(configs)].copy()
    pred['phase']=pred.phase.replace({'previously_examined_retrospective':'retrospective','current':'current','latest':'current','latest_complete_panel':'current'})
    for outcome in ['p','i']:
        pick=pred.outcome.eq(outcome)
        pred.loc[pick,'origin_value']=[panel.loc[pd.Period(p,'M'),outcome] for p in pred.loc[pick,'origin']]
    pred['direction_correct']=np.where(pred.actual.notna(),np.sign(pred.predicted-pred.origin_value)==np.sign(pred.actual-pred.origin_value),np.nan)
    pred.to_csv(out/'retained_forecasts.csv',index=False)
    pred[pred.phase.eq('current')].to_csv(out/'current_forecasts.csv',index=False)
    pred[pred.phase.eq('current') & pred.target_month.eq('2027-03')].to_csv(out/'march_2027_forecasts.csv',index=False)
    (out/'fit_diagnostics.csv').write_bytes((source/'fit_diagnostics.csv').read_bytes())
    metrics=pd.read_csv(source/'metrics.csv')
    metrics=metrics[metrics.model_id.isin(configs)]
    metrics.to_csv(out/'retained_metrics.csv',index=False)
    direction=pred.groupby(['phase','model_id','estimator','outcome','horizon']).direction_correct.mean().reset_index()
    direction.to_csv(out/'directional_accuracy.csv',index=False)
    specs=[];jobs=[];refs=[];job_id=950000
    for name,variables in configs.items():
        specs.append(dict(spec_id='retained_'+name,family='M5' if name.startswith('M5') else 'M5_control',variables='|'.join(variables),lags=3,**{'lambda':.2},window_months=0,model_type='BVAR'))
    native=pred[pred.estimator.eq('BVAR') & pred.phase.isin(['validation','retrospective','current'])]
    for (name,origin,phase,h),g in native.groupby(['model_id','origin','phase','horizon']):
        jobs.append(dict(job_id=job_id,geo_level='county',geo_id='COUNTY_06037',spec_id='retained_'+name,
            origin_month=origin,phase=phase,horizon=h,train_start='2015-01',outcomes='p|i'))
        refs.extend(dict(job_id=job_id,outcome=r.outcome,forecast=r.predicted) for r in g.itertuples())
        job_id+=1
    pd.DataFrame(specs).to_csv(out/'model_specifications.csv',index=False)
    pd.DataFrame(jobs).to_csv(out/'forecast_jobs.csv',index=False)
    pd.DataFrame(refs).to_csv(out/'python_reference_forecasts.csv',index=False)
    last_completed=pd.Period(as_of[:7],'M')-1
    current=panel[vs].loc[source_config['train_start']:last_completed].copy()
    current.insert(0,'month',current.index.astype(str));current.insert(0,'geo_id','COUNTY_06037');current.insert(0,'geo_level','county')
    current.reset_index(drop=True).to_csv(out/'model_panel.csv',index=False)
    provenance.to_csv(out/'input_provenance.csv',index=False)
    dictionary.to_csv(out/'source_variable_dictionary.csv',index=False)
    cover=[]
    for alias in vs:
        values=panel[alias].dropna()
        completed=values[values.index<pd.Period(as_of[:7],'M')]
        cover.append(dict(alias=alias,first_month=str(values.index.min()),latest_month=str(values.index.max()),
            latest_complete_month=str(completed.index.max()) if len(completed) else '',nonmissing=len(values),
            latest_month_status='partial_current_month' if values.index.max()==pd.Period(as_of[:7],'M') else 'completed_month'))
    pd.DataFrame(cover).to_csv(out/'input_coverage.csv',index=False)
    dump(out/'model_joint_coverage.json',{name:{'training_floor':'2015-01','latest_joint_month':str(panel[variables].dropna().index.max()),
          'variables':variables,'refitted_fit_end':fit_end} for name,variables in configs.items()})
    (out/'transformation_log.csv').write_bytes((source/'transformation_log.csv').read_bytes())
    pd.DataFrame([dict(alias=a,variable_id={'p':'zhvi','i':'active_inventory','m':'mortgage_rate_30y_monthly_average','sale_price':'median_sale_price','pay20':'mortgage_payment_20pct_down'}[a],
        transformation='level' if a=='m' else 'logdiff100') for a in vs]).to_csv(out/'variable_contract.csv',index=False)
    summary={'status':'refitted_existing_specifications_from_live_DuckDB','as_of':as_of,'current_origin':fit_end,'estimation_inputs_reconciled':True,'new_10pct_or_3_5pct_run':False,
        'm6_estimated':False,'selected_for_deployment':False,'source_checksums':{n:sha(source/n) for n in ['forecasts.csv','metrics.csv','model_panel.csv','resolved_config.json']},
        'interpretation':'The existing M5 design has been refitted; judge it by matched errors and stability. This comparison is not a deployment selection or an untouched future test.'}
    dump(out/'summary.json',summary)
    return summary


def _csv(path,**kw):
    return pd.read_csv(path,**kw)


def assemble(root,out,*,as_of='2026-12-10'):
    """Unify audited exports without importing fitted coefficients into Stata."""
    base=out/'stata_input';(base/'data').mkdir(parents=True,exist_ok=True)
    dirs=[out/'zip',out/'county',out/'m7',out/'m5']
    if (out/'operational/model_panel.csv').exists(): dirs.append(out/'operational')
    panels=[];specs=[];jobs=[];refs=[];contracts=[];selected=[]
    for folder in dirs:
        native=folder/'stata_input' if (folder/'stata_input').exists() else folder
        p=_csv(folder/'model_panel.csv',dtype={'geo_id':str,'geo_level':str,'month':str})
        p['month']=pd.PeriodIndex(p.month,freq='M').astype(str)
        panels.append(p)
        specs.append(_csv(native/('specs.csv' if folder.name=='m7' else 'model_specifications.csv')))
        j=_csv(native/('jobs.csv' if folder.name=='m7' else 'forecast_jobs.csv'),dtype={'geo_id':str,'geo_level':str})
        if folder.name=='operational':
            j['source_phase']=j['phase']
            j['phase']='current'
        if 'issue_month' not in j: j['issue_month']=as_of[:7]
        else: j['issue_month']=j.issue_month.fillna(as_of[:7])
        jobs.append(j)
        refpath=native/'python_reference_forecasts.csv'
        if not refpath.exists(): refpath=folder/'point_reference.csv'
        refs.append(_csv(refpath))
        contract=folder/'variable_contract.csv'
        if contract.exists():
            d=_csv(contract)
            d['transformation']=np.where(d.alias.isin(['m','u','cu']),'level','logdiff100')
            contracts.append(d)
        else:
            d=_csv(folder/'variable_dictionary.csv')
            d['transformation']=np.where(d.alias.isin(['m','u','cu']),'level','logdiff100');contracts.append(d)
        sp=native/'selected_models.csv'
        if not sp.exists(): sp=folder/'selected_models.csv'
        if sp.exists():
            s=_csv(sp)
            if 'geo_level' not in s:s['geo_level']='county' if folder.name!='zip' else 'zip'
            selected.append(s[['geo_level','geo_id','outcome','horizon','spec_id']])
    allpanel=pd.concat(panels,ignore_index=True)
    keys=['geo_level','geo_id','month']
    numeric=[c for c in allpanel if c not in keys]
    # Multiple analysis views must agree wherever they share a nonmissing cell.
    group=allpanel.groupby(keys,dropna=False)
    for name in numeric:
        low,high=group[name].min(),group[name].max()
        mismatch=~np.isclose(low,high,rtol=1e-12,atol=1e-8,equal_nan=True)
        if mismatch.any():
            raise ValueError('Inconsistent live export views for '+name+': '+str(low.index[mismatch].tolist()[:3]))
    panel=group[numeric].first().reset_index().sort_values(keys)
    # Insert missing calendar rows, with missing values preserved, for Stata xtset.
    complete=[]
    for (level,gid),g in panel.groupby(['geo_level','geo_id']):
        g=g.set_index(pd.PeriodIndex(g.month,freq='M'))
        g=g.reindex(pd.period_range(g.index.min(),g.index.max(),freq='M'))
        g['month']=g.index.astype(str);g['geo_level']=level;g['geo_id']=gid;complete.append(g.reset_index(drop=True))
    panel=pd.concat(complete,ignore_index=True)
    panel.to_csv(base/'data/model_panel.csv',index=False)
    spec=pd.concat(specs,ignore_index=True)[['spec_id','family','variables','lags','lambda','window_months','model_type']].drop_duplicates()
    if spec.spec_id.duplicated().any(): raise ValueError('Duplicate specification identities')
    spec.to_csv(base/'model_specifications.csv',index=False)
    job=pd.concat(jobs,ignore_index=True)
    if job.job_id.duplicated().any():raise ValueError('Duplicate native job identifiers')
    job.to_csv(base/'forecast_jobs.csv',index=False)
    ref=pd.concat(refs,ignore_index=True)
    if ref.duplicated(['job_id','outcome']).any(): raise ValueError('Ambiguous point fixtures')
    ref.to_csv(base/'python_reference_forecasts.csv',index=False)
    contract=pd.concat(contracts,ignore_index=True)[['alias','variable_id','transformation']].drop_duplicates()
    if contract.alias.duplicated().any():raise ValueError('Ambiguous alias transform')
    contract.to_csv(base/'data/variable_contract.csv',index=False)
    # Original validation choices remain authoritative; operational choices are a separate table.
    selection=pd.concat(selected,ignore_index=True).drop_duplicates()
    selection.to_csv(base/'selected_models.csv',index=False)
    opath=out/'operational/operational_selected_models.csv'
    if opath.exists():
        _csv(opath).to_csv(base/'operational_selected_models.csv',index=False)
    manifest={'as_of':as_of,'exported_at_utc':datetime.now(timezone.utc).isoformat(),
        'database_path':str((root/'database/housing.duckdb').resolve()),'database_read_only':True,
        'source':'Live DuckDB; ZIP, county and existing M5 specifications refitted; export views independently reconciled against current inputs',
        'stata_execution_verified':False,'stata_license_available':False,
        'source_provenance_files':[str(p.relative_to(out)) for p in out.rglob('*provenance*.csv')],
        'csv_sha256':{str(p.relative_to(base)).replace('\\','/'):sha(p) for p in base.rglob('*.csv')},
        'job_count':len(job),'specification_count':len(spec),'point_fixture_count':len(ref),
        'operational_phase_adapter':'ZIP operational jobs are current estimation jobs; source_phase preserves their separate policy. Frozen validation map and operational map remain separate.',
        'march_examples':'For each 3/6/12-month selected policy, March is an illustration at its required actual lead; no March-specific ranking or single universal March winner.',
        'separate_provisioning':'Git does not contain the ignored live DuckDB, source vintages or prior experiment outputs; provision working project separately. This package is CSV inputs, not a database snapshot.'}
    dump(base/'input_manifest.json',manifest)
    return manifest


def package_delivery(root,out,*,as_of='2026-12-10'):
    """Package native code, explicit CSV inputs and audit evidence; no DuckDB copy."""
    slug=as_of.replace('-','_')
    destination=root/f'output/forecasting/BVAR_Stata_Delivery_{slug}.zip'
    files=[p for p in (root/'stata').rglob('*') if p.is_file() and
           p.suffix in {'.do','.py','.md'} and '__pycache__' not in p.parts]
    files+=list((out/'stata_input').rglob('*.csv'))+list((out/'stata_input').glob('*.json'))
    files += [root/'config/forecasting_finalization.json',root/'config/forecasting_m5_finalization.yaml',root/'metadata/final_forecast_dictionary.csv',
              root/'docs/forecasting_finalization.md',root/f'output/pdf/BVAR_Finalization_{slug}.pdf']
    for name in ['final_summary_table.csv','task_status.csv','qa_results.json','stata_static_contract_audit.json','stata_point_reconciliation.json',
                 'pytest.log','pipeline_validate.log','end_to_end.log','archive_permission_retry.json','pdf_verification.json',
                 'resolved_config.json','previous_run_comparison.csv','march_2027_selected_forecasts.csv',
                 'bvar_vs_baselines_by_location.csv','bvar_vs_baselines_summary.csv','input_database_audit.json',
                 'previous_delivery_checksums.json','preservation_verification.json','report_content.json','finance_rerun_verification.json']:
        path=out/name
        if path.exists():files.append(path)
    for sub in ['zip','county','m5','m7','operational']:
        for p in (out/sub).glob('*'):
            if p.is_file() and any(word in p.name for word in ['provenance','coverage','lineage','dictionary','transformation','summary','selection_lock','operational_policy','selected','current_forecasts','retained_metrics','retained_forecasts','matched_comparison','failed_jobs','fit_failures','fit_diagnostics','verification','all_zip_outcome_status','target_selection_status','march_2027_forecasts']):
                files.append(p)
    missing=[str(p) for p in files if not p.exists()]
    if missing:raise FileNotFoundError('Missing delivery artifact: '+str(missing))
    note=(f'Native Stata research forecasting delivery - {as_of}\n\n'
          'Stata is not bundled. A licensed Stata 17+ installation is required. Native execution is UNVERIFIED.\n'
          'Extract this archive preserving directories. In Stata run: do "stata/run_all.do" "FULL_EXTRACTED_ROOT"\n'
          'Read stata/README.md first. Run one geography, reconcile points, then the full frozen schedule.\n'
          'The CSV inputs and Python point references are provided. Stata estimates from levels, not imported coefficients.\n'
          'No database snapshot, raw archive, license key, legacy installer or Stata executable is included.\n'
          'To refresh/rebuild Python inputs, provision the full working project, live writable DuckDB and source vintages separately through the documented Git/CLI workflow.\n'
          'Updated validation choices and operational fallbacks are separate. No untouched prospective test has been completed.\n')
    manifest={str(p.relative_to(root)).replace('\\','/'):sha(p) for p in sorted(set(files))}
    with zipfile.ZipFile(destination,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
        z.writestr('READ_THIS_FIRST.txt',note)
        z.writestr('delivery_checksums.json',json.dumps(manifest,indent=2))
        for p in sorted(set(files)):z.write(p,str(p.relative_to(root)).replace('\\','/'))
    with zipfile.ZipFile(destination) as z:
        if z.testzip() is not None:raise ValueError('Delivery ZIP integrity failure')
    dump(out/'delivery_manifest.json',{'path':str(destination),'sha256':sha(destination),'files':len(files)+2,
         'bytes':destination.stat().st_size,'database_snapshot_included':False,'stata_runtime_included':False,'stata_execution_verified':False})
    return destination
