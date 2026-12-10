"""Refit fixed LA ZIP comparisons from live DuckDB and freeze validation choices."""
from __future__ import annotations
import hashlib
import json
import time
from pathlib import Path
import duckdb
import numpy as np
import pandas as pd
from .final_core import fit, paths, benchmark

VALIDATION = ['2020-12','2021-03','2021-06','2021-09','2021-12']
RETROSPECTIVE = [str(p) for p in pd.period_range('2023-01','2025-04',freq='3M')]
ALIASES = {'p':'zhvi','r':'zori_smoothed_sa','ci':'active_inventory',
           'cs':'homes_sold','cn':'new_listings','cu':'unemployment_rate',
           'm':'mortgage_rate_30y_monthly_average','c':'cpi_u_all_items_la_nsa'}


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1048576),b''): h.update(block)
    return h.hexdigest()


def dump(path, value):
    Path(path).write_text(json.dumps(value,indent=2,default=str),encoding='utf-8')


def metrics(frame):
    rows=[]
    for keys,g in frame.groupby(['geo_id','outcome','horizon','spec_id','estimator','phase']):
        g=g[g.actual.notna() & g.predicted.notna()]
        if g.empty: continue
        e=g.predicted-g.actual
        rows.append(dict(zip(['geo_id','outcome','horizon','spec_id','estimator','phase'],keys)) |
                    dict(n=len(g),origins='|'.join(sorted(g.origin)),train_start=g.train_start.iloc[0],
                         rmse=float(np.sqrt(np.mean(e**2))),mae=float(np.mean(np.abs(e))),
                         direction_accuracy=float(np.mean(np.sign(g.predicted-g.origin_value)==np.sign(g.actual-g.origin_value))),
                         stable_all=bool(g.stable.all())))
    return pd.DataFrame(rows)


def choose(validation_metrics):
    """No retrospective metrics accepted; complete identical five-origin cohort."""
    if not validation_metrics.phase.eq('validation').all():
        raise ValueError('Selection accepts validation only')
    eligible=validation_metrics[validation_metrics.n.eq(5) &
        validation_metrics.origins.eq('|'.join(VALIDATION)) & validation_metrics.stable_all].copy()
    winners=[]
    for key,g in eligible.groupby(['geo_id','outcome','horizon']):
        if g.train_start.nunique()!=1:
            raise ValueError('Unmatched training starts in candidate cohort')
        g=g.sort_values(['rmse','mae','spec_id','estimator'],kind='stable')
        r=g.iloc[0].to_dict()
        b=g[g.estimator.eq('BVAR')]
        r['best_bvar_spec_id']=b.iloc[0].spec_id if len(b) else ''
        r['best_bvar_rmse']=float(b.iloc[0].rmse) if len(b) else np.nan
        r['selection_status']='frozen_validation_choice_research_only'
        winners.append(r)
    return pd.DataFrame(winners)


def competitive_specifications():
    """The existing competitive set, without new lags or financing scenarios."""
    result = []
    for family, additions in [("M1", []), ("M2", ["m"]), ("M3", ["cu"]),
                              ("M8", ["m", "cu", "c"])]:
        for cohort, core in [("price_rent", ["p", "r", "ci"]),
                             ("price_only", ["p", "ci"])]:
            result.append(dict(spec_id=f"{family}_shared_county_{cohort}", family=family,
                variables=core + additions,
                interpretation="ZIP targets with explicitly shared LA County controls", sensitivity=False))
    result.append(dict(spec_id="M4_shared_county_activity", family="M4",
        variables=["p", "ci", "cs", "cn"],
        interpretation="ZIP price with county inventory/sales/listings; no native ZIP activity target", sensitivity=False))
    return result


def refit_history(panels, configurations, *, validation=VALIDATION, retrospective=RETROSPECTIVE):
    """Reestimate the prior experiment's exact specifications and dated folds.

    Starts are fixed per system at max(2015-01, each required series' first
    nonmissing month), never restarted after a gap. Only the price-only system's
    price outcome and price/rent system's rent outcome enter the final cohorts.
    No retrospective values or scores affect starts, hyperparameters, or ranking.
    """
    forecasts, failures, diagnostics = [], [], []
    started = time.monotonic()
    for number, (gid, panel) in enumerate(panels.items(), 1):
        for cfg in configurations:
            variables = cfg["variables"]
            missing = [v for v in variables if not panel[v].notna().any()]
            firsts = [panel[v].first_valid_index() for v in variables if panel[v].notna().any()]
            start = max([pd.Period("2015-01", "M")] + firsts)
            outcome = "r" if cfg["spec_id"].endswith("price_rent") else "p"
            base = dict(geo_id=gid, postal_zip=gid.removeprefix("ZIP_"), family=cfg["family"],
                spec_id=cfg["spec_id"], variables="|".join(variables), train_start=str(start), outcome=outcome)
            for phase, origins in [("validation", validation), ("retrospective", retrospective)]:
                for text in origins:
                    origin = pd.Period(text, "M")
                    job = base | dict(phase=phase, origin=str(origin))
                    try:
                        if missing:
                            raise ValueError("required_series_absent=" + "|".join(missing))
                        fitted = fit(panel, variables, start, origin)
                        prediction = paths(fitted, 12)
                        j = variables.index(outcome)
                        # AR stability is its own univariate stability, never
                        # inherited from the larger BVAR system.
                        ar_radius = benchmark(panel, outcome, start, origin, "AR3")[1] if cfg["family"] == "M1" else None
                        diagnostics.append(job | dict(response_rows=fitted.n,
                            level_months=len(fitted.raw), regressors=fitted.q,
                            spectral_radius=fitted.radius, stable=bool(fitted.radius < 1)))
                        for estimator, predicted in prediction.items():
                            if estimator != "BVAR" and cfg["family"] != "M1":
                                continue
                            radius = fitted.radius if estimator == "BVAR" else ar_radius if estimator == "AR3" else 0.
                            for horizon in [3, 6, 12]:
                                target = origin + horizon
                                actual = panel.at[target, outcome] if target in panel.index else np.nan
                                forecasts.append(job | dict(estimator=estimator, horizon=horizon,
                                    target_month=str(target), origin_value=float(fitted.base[j]),
                                    predicted=float(predicted[horizon - 1, j]), actual=actual,
                                    stable=bool(radius < 1), response_rows=fitted.n,
                                    information_status="revised-history experiment; historical release vintages not reconstructed"))
                    except (ValueError, np.linalg.LinAlgError, FloatingPointError) as exc:
                        failures.append(job | dict(reason=str(exc)))
        if number % 20 == 0 or number == len(panels):
            print(json.dumps(dict(processed_zips=number, total_zips=len(panels),
                successful_fits=len(diagnostics), failed_jobs=len(failures),
                elapsed_seconds=round(time.monotonic() - started, 1))), flush=True)
    return pd.DataFrame(forecasts), pd.DataFrame(failures), pd.DataFrame(diagnostics)


def run_zip(database: Path, out: Path, *, source: Path|None=None, issue_month='2026-12', as_of='2026-12-10'):
    """Refit directly from the live database; older output folders stay untouched.

    Optional source supplies only a legacy specification definition for parity
    checking. Saved observations and forecasts are never reused.
    """
    out.mkdir(parents=True,exist_ok=True)
    configs=competitive_specifications()
    if source is not None:
        original=json.loads((source/'config.json').read_text())
        old={s['spec_id']:s['variables'] for s in original['specifications'] if s['family'] in ['M1','M2','M3','M4','M8']}
        if old != {s['spec_id']:s['variables'] for s in configs}:
            raise ValueError('Legacy competitive specifications differ from the frozen tracked contract')
    conf={s['spec_id']:s for s in configs}
    dump(out/'config.json', dict(as_of=as_of, issue_month=issue_month,
        fixed_lag=3, prior_lambda=.2, common_holdback=6, training_floor='2015-01',
        training_start_rule='max(floor, first_nonmissing of each required series); fixed across origins; never restart after gaps',
        validation_origins=VALIDATION, retrospective_origins=RETROSPECTIVE,
        horizons=[3,6,12], specifications=configs,
        input_policy='Live DuckDB only; historical fits and current forecasts recomputed; no saved forecast reuse'))
    with duckdb.connect(str(database),read_only=True) as c:
        zips=sorted(set(c.execute("SELECT postal_zip FROM metadata.geography WHERE county_fips='06037' AND postal_zip IS NOT NULL").fetchnumpy()['postal_zip']))
        gids=['ZIP_'+z for z in zips]
        facts=c.execute('''SELECT f.*, fm.relative_path AS archive_path
            FROM analytics.fact_housing_observation f LEFT JOIN raw.file_manifest fm
            ON (f.source_id,f.source_vintage,f.retrieved_at,f.source_filename,f.checksum_sha256)
             =(fm.source_id,fm.data_vintage,fm.retrieved_at,fm.source_filename,fm.checksum_sha256)
            WHERE f.geo_id IN (SELECT unnest(?)) AND f.variable_id IN (SELECT unnest(?))''',
            [gids+['COUNTY_06037','US','METRO_31080'],list(ALIASES.values())]).fetchdf()
    # Exclude irrelevant county ZORI; it is never substituted for ZIP rents.
    facts=facts[~(facts.geo_id.eq('COUNTY_06037') & facts.variable_id.isin(['zhvi','zori_smoothed_sa']))].copy()
    facts['month']=pd.to_datetime(facts.observation_date).dt.to_period('M').astype(str)
    excluded=facts[pd.to_datetime(facts.observation_date).gt(pd.Timestamp(as_of))].copy()
    excluded.to_csv(out/'excluded_not_yet_completed_months.csv',index=False)
    facts=facts[facts.month.le(issue_month) & pd.to_datetime(facts.observation_date).le(pd.Timestamp(as_of))].copy()
    if facts.duplicated(['geo_id','variable_id','month']).any(): raise ValueError('Duplicate source facts/manifest')
    nonmissing=facts[facts.value.notna()]
    if nonmissing.archive_path.isna().any() or nonmissing.checksum_sha256.isna().any(): raise ValueError('Missing provenance')
    if nonmissing.is_imputed.fillna(True).any() or nonmissing.is_interpolated.fillna(True).any(): raise ValueError('Filled source inputs')
    facts.to_csv(out/'input_values_and_provenance.csv',index=False)
    cal=pd.period_range('2015-01',issue_month,freq='M')
    lookup={(g,v):pd.Series(x.value.to_numpy(float),index=pd.PeriodIndex(x.month,freq='M'))
            for (g,v),x in facts.groupby(['geo_id','variable_id'])}
    panels={}
    flat=[]
    freshness=[]
    for gid in gids:
        panel=pd.DataFrame(index=cal)
        for alias,var in ALIASES.items():
            sg=gid if alias in ['p','r'] else 'US' if alias=='m' else 'METRO_31080' if alias=='c' else 'COUNTY_06037'
            panel[alias]=lookup.get((sg,var),pd.Series(dtype=float))
            s=panel[alias].dropna()
            completed=s[s.index<pd.Period(issue_month,'M')]
            freshness.append(dict(geo_id=gid,alias=alias,variable_id=var,source_geo_id=sg,
                first_month=str(s.index.min()) if len(s) else '',latest_month=str(s.index.max()) if len(s) else '',
                latest_complete_month=str(completed.index.max()) if len(completed) else '',
                latest_month_status='partial_current_month_not_completed' if len(s) and s.index.max()==pd.Period(issue_month,'M') else 'completed_observation_month',
                nonmissing=len(s)))
        panels[gid]=panel
        q=panel.copy();q.insert(0,'month',q.index.astype(str));q.insert(0,'geo_id',gid);q.insert(0,'geo_level','zip');flat.append(q.reset_index(drop=True))
    pd.concat(flat,ignore_index=True).to_csv(out/'model_panel.csv',index=False)
    pd.DataFrame(freshness).to_csv(out/'variable_coverage.csv',index=False)
    saved, historical_failures, fit_diagnostics = refit_history(panels, configs)
    if saved.empty:
        raise ValueError('No ZIP historical comparisons could be estimated from current live data')
    historical_failures.to_csv(out/'historical_fit_failures.csv',index=False)
    fit_diagnostics.to_csv(out/'historical_fit_diagnostics.csv',index=False)
    saved.to_csv(out/'comparison_forecasts.csv',index=False)
    dump(out/'historical_refit_manifest.json',{'historical_reused':False,
        'recomputed_from_live_duckdb':True, 'input_rows':len(facts),
        'successful_historical_fits':len(fit_diagnostics), 'failed_historical_jobs':len(historical_failures),
        'input_export_sha256':sha(out/'input_values_and_provenance.csv'),
        'meaning':'All comparison fits reestimated from this current live-DuckDB input export'})
    met=metrics(saved)
    met.to_csv(out/'matched_metrics.csv',index=False)
    selected=choose(met[met.phase.eq('validation')])
    # Freeze before joining any retrospective assessment.
    dump(out/'selection_lock.json',{'rule':'Complete five validation origins, identical training starts, stable own model at every validation origin; minimize RMSE, then MAE and deterministic specification ID.',
        'validation_origins':VALIDATION,'retrospective_used_for_selection':False,'retrospective_is_untouched_test':False,
        'date':as_of,'fixed_lag':3,'prior_lambda':.2,'benchmark_stability_recomputed':True,
        'price_cohort':'price_only','rent_cohort':'price_rent','frozen_choices':selected.to_dict('records')})
    jobs=[];references=[];specrows={};selectedrows=[];current=[];failures=[];matrices=[];job_id=100000
    def spec_for(sid,estimator,outcome):
        cfg=conf[sid]
        result=sid if estimator=='BVAR' else 'ZIP_'+estimator+'_'+outcome
        vs=cfg['variables'] if estimator=='BVAR' else [outcome]
        specrows[result]=dict(spec_id=result,family=cfg['family'] if estimator=='BVAR' else estimator,
             variables='|'.join(vs),lags=3,**{'lambda':.2},window_months=0,model_type='AR' if estimator=='AR3' else estimator)
        return result,vs
    # Export all eligible validation candidates, but only frozen choices on later dates.
    validkeys=set(zip(met.loc[(met.phase=='validation') & (met.n==5),'geo_id'],
                      met.loc[(met.phase=='validation') & (met.n==5),'spec_id'],
                      met.loc[(met.phase=='validation') & (met.n==5),'estimator'],
                      met.loc[(met.phase=='validation') & (met.n==5),'outcome']))
    val=saved[saved.phase.eq('validation')].copy()
    val=val[[tuple(x) in validkeys for x in val[['geo_id','spec_id','estimator','outcome']].to_numpy()]]
    chosenkeys=set(zip(selected.geo_id,selected.spec_id,selected.estimator,selected.outcome,selected.horizon))
    later=saved[saved.phase.eq('retrospective')]
    later=later[[tuple(x) in chosenkeys for x in later[['geo_id','spec_id','estimator','outcome','horizon']].to_numpy()]]
    for row in pd.concat([val,later],ignore_index=True).itertuples():
        sid,vs=spec_for(row.spec_id,row.estimator,row.outcome)
        jobs.append(dict(job_id=job_id,geo_level='zip',geo_id=row.geo_id,spec_id=sid,origin_month=row.origin,
             phase=row.phase,horizon=row.horizon,train_start=row.train_start,outcomes=row.outcome,issue_month=issue_month))
        references.append(dict(job_id=job_id,outcome=row.outcome,forecast=row.predicted))
        job_id+=1
    # M3/M8 missing October 2025 inputs remain failures, never silently restarted.
    for row in selected.itertuples():
        sid,vs=spec_for(row.spec_id,row.estimator,row.outcome)
        panel=panels[row.geo_id]
        complete=panel[vs].notna().all(axis=1)
        origin=complete[complete].index.max() if complete.any() else None
        status='fitted_research_only';reason='';radius=np.nan
        hs=sorted(set([3,6,12,pd.Period('2027-03','M').ordinal-origin.ordinal])) if origin else []
        try:
            if origin is None: raise ValueError('no_common_endpoint')
            if row.estimator=='BVAR':
                f=fit(panel,vs,row.train_start,origin);pred=paths(f,max(hs))['BVAR'][:,vs.index(row.outcome)];radius=f.radius
                if radius>=1: status='unstable_research_only'
            else:
                pred,radius=benchmark(panel,row.outcome,row.train_start,origin,row.estimator,max(hs))
                if radius>=1: status='unstable_research_only'
            for h in hs:
                jid=job_id;job_id+=1
                jobs.append(dict(job_id=jid,geo_level='zip',geo_id=row.geo_id,spec_id=sid,origin_month=str(origin),
                     phase='current',horizon=h,train_start=row.train_start,outcomes=row.outcome,issue_month=issue_month))
                references.append(dict(job_id=jid,outcome=row.outcome,forecast=float(pred[h-1])))
                current.append(dict(geo_id=row.geo_id,outcome=row.outcome,selection_horizon=row.horizon,
                     spec_id=sid,estimator=row.estimator,origin_month=str(origin),horizon=h,target_month=str(origin+h),
                     forecast=float(pred[h-1]),train_start=row.train_start,level_months=origin.ordinal-pd.Period(row.train_start,'M').ordinal+1,
                     response_months=origin.ordinal-pd.Period(row.train_start,'M').ordinal-6,
                     issue_month=issue_month,data_age_months=pd.Period(issue_month,'M').ordinal-origin.ordinal,
                     target_status='future' if origin+h>pd.Period(issue_month,'M') else 'elapsed_or_issue_month',
                     radius=radius,status=status,used_county_controls=bool(row.estimator=='BVAR')))
        except (ValueError,np.linalg.LinAlgError,FloatingPointError) as exc:
            status='blocked_current_fit';reason=str(exc)
            failures.append(dict(geo_id=row.geo_id,outcome=row.outcome,horizon=row.horizon,spec_id=sid,reason=reason))
        selectedrows.append(row._asdict() | dict(geo_level='zip',source_spec_id=row.spec_id,spec_id=sid,
             latest_joint_month=str(origin) if origin else '',current_status=status,current_reason=reason,current_radius=radius,
             untouched_test=False,production_approved=False))
    sel=pd.DataFrame(selectedrows)
    # Duplicated horizon choices may request identical native jobs: keep one and remap reference.
    jobs=pd.DataFrame(jobs);ref=pd.DataFrame(references)
    jobs=jobs.drop_duplicates(['geo_level','geo_id','spec_id','origin_month','phase','horizon','train_start','outcomes'])
    ref=ref[ref.job_id.isin(jobs.job_id)]
    jobs.to_csv(out/'forecast_jobs.csv',index=False);ref.to_csv(out/'python_reference_forecasts.csv',index=False)
    pd.DataFrame(specrows.values()).to_csv(out/'model_specifications.csv',index=False)
    sel.to_csv(out/'selected_models.csv',index=False)
    pd.DataFrame(current).drop_duplicates(['geo_id','outcome','spec_id','horizon','origin_month']).to_csv(out/'current_forecasts.csv',index=False)
    pd.DataFrame(failures,columns=['geo_id','outcome','horizon','spec_id','reason']).to_csv(out/'current_failures.csv',index=False)
    pd.DataFrame([dict(alias=a,variable_id=v,transformation='level' if a in ['m','cu'] else 'logdiff100',
          source_geography='postal ZIP' if a in ['p','r'] else 'US' if a=='m' else 'LA metro' if a=='c' else 'LA County shared') for a,v in ALIASES.items()]).to_csv(out/'variable_contract.csv',index=False)
    exclusions=[]
    for gid in gids:
        for outcome in ['p','r','i','s']:
            count=int(((sel.geo_id==gid)&(sel.outcome==outcome)).sum()) if len(sel) else 0
            exclusions.append(dict(geo_id=gid,outcome=outcome,selected_horizons=count,
                status='selected_research_specification' if count else 'deferred',
                reason='' if count else 'No native calendar-month ZIP inventory/sales; shared county values are controls only' if outcome in ['i','s'] else 'No complete five-origin validation cohort for native ZIP target'))
    pd.DataFrame(exclusions).to_csv(out/'all_zip_outcome_status.csv',index=False)
    summary=dict(universe_zips=len(zips),price_selected_zips=int(sel[sel.outcome.eq('p')].geo_id.nunique()),
        rent_selected_zips=int(sel[sel.outcome.eq('r')].geo_id.nunique()),selected_cells=len(sel),
        selected_estimator_counts=sel.estimator.value_counts().to_dict(),current_status_counts=sel.current_status.value_counts().to_dict(),
        historical_reused=False,live_inputs_verified=True,historical_refitted_from_live_duckdb=True,as_of=as_of,selection_uses_retrospective=False,production_approved=False,
        native_zip_inventory='unavailable',stata_jobs=len(jobs))
    dump(out/'summary.json',summary)
    dump(out/'transformation_log.json',{'input_source':'live DuckDB','calendar':'explicit monthly calendar, gaps fail',
         'logdiff100':[a for a in ALIASES if a not in ['m','cu']],'level':['m','cu'],
         'county_inputs':'shared controls only, never native ZIP outcomes','forecast':'origin level * exp(cumulative growth/100)',
         'unfinished_months':'month-end observation_date after as_of excluded; current issue-month calendar cells remain null',
         'holdback':6,'level_to_response_rows':'level_months - 1 - 6','selection': 'validation only; fixed lag3/lambda0.20',
         'benchmark_current_endpoint':'own native target endpoint; historical comparisons remain matched to BVAR dates'})
    return summary
