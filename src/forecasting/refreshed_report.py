"""Data-driven beginner report for refreshed, fixed-design forecast runs."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from .final_report import LABELS, number, primary_summary, read_json, render_report


def matched_bvar_comparisons(metrics: pd.DataFrame, geography: str) -> pd.DataFrame:
    """Choose a BVAR on validation only, then compare like-for-like errors.

    This answers whether the best validation-eligible BVAR beats each simpler
    estimator. It does not reselect a family using retrospective performance.
    """
    data = metrics.copy()
    if 'cohort' in data:
        data = data[((data.outcome == 'r') & (data.cohort == 'price_rent')) |
                    ((data.outcome != 'r') & (data.cohort == 'price_only'))]
    else:
        rent = data.spec_id.str.contains('price_rent')
        data = data[((data.outcome == 'r') & rent) | ((data.outcome == 'p') & ~rent)]
    keys = ['geo_id', 'outcome', 'horizon']
    candidate = data[(data.phase == 'validation') & (data.estimator == 'BVAR') &
                     data.stable_all & data.n.eq(5)].copy()
    candidate = candidate[candidate.origins.eq('2020-12|2021-03|2021-06|2021-09|2021-12')]
    candidate = candidate.sort_values(['rmse', 'mae', 'spec_id'], kind='stable').drop_duplicates(keys)
    rows = []
    for chosen in candidate.itertuples():
        same_target = ((data.geo_id == chosen.geo_id) & (data.outcome == chosen.outcome) &
                       (data.horizon == chosen.horizon))
        if geography == 'postal_zip':
            # ZIP output stores the identical univariate benchmarks once under
            # M1; exact start and origin checks below establish comparability.
            cohort = 'price_rent' if chosen.outcome == 'r' else 'price_only'
            benchmark_id = 'M1_shared_county_' + cohort
            spec_filter = ((data.estimator == 'BVAR') & (data.spec_id == chosen.spec_id)) | (
                data.estimator.isin(['AR3','NAIVE']) & (data.spec_id == benchmark_id))
        else:
            spec_filter = data.spec_id == chosen.spec_id
        cell = data[same_target & spec_filter]
        for phase, required in [('validation', 5), ('retrospective', 10)]:
            group = cell[cell.phase == phase].set_index('estimator')
            if not all(e in group.index for e in ['BVAR', 'AR3', 'NAIVE']):
                continue
            if group.index.duplicated().any():
                raise ValueError('Ambiguous matched forecast comparison')
            b, a, n = (group.loc[e] for e in ['BVAR', 'AR3', 'NAIVE'])
            if not (b.n == a.n == n.n == required and b.origins == a.origins == n.origins
                    and b.train_start == a.train_start == n.train_start):
                continue
            rows.append(dict(geography_level=geography, geo_id=chosen.geo_id,
                outcome=chosen.outcome, horizon=chosen.horizon, phase=phase,
                spec_id=chosen.spec_id, n=required, origins=b.origins,
                train_start=b.train_start, bvar_rmse=b.rmse, ar3_rmse=a.rmse,
                naive_rmse=n.rmse, bvar_beats_ar3=bool(b.rmse < a.rmse),
                bvar_beats_naive=bool(b.rmse < n.rmse),
                bvar_beats_both=bool(b.rmse < min(a.rmse, n.rmse)),
                gain_vs_ar3_pct=100*(1-b.rmse/a.rmse) if a.rmse else np.nan,
                gain_vs_naive_pct=100*(1-b.rmse/n.rmse) if n.rmse else np.nan,
                bvar_stable_all=bool(b.stable_all),
                selection_basis='BVAR family selected on validation only; matched baseline origins and start'))
    return pd.DataFrame(rows)


def comparison_summary(rows: pd.DataFrame) -> pd.DataFrame:
    return rows.groupby(['geography_level', 'phase', 'outcome', 'horizon']).agg(
        locations=('geo_id', 'nunique'), beats_ar3=('bvar_beats_ar3', 'sum'),
        beats_naive=('bvar_beats_naive', 'sum'), beats_both=('bvar_beats_both', 'sum'),
        median_gain_ar3_pct=('gain_vs_ar3_pct', 'median'),
        median_gain_naive_pct=('gain_vs_naive_pct', 'median'),
        stable_locations=('bvar_stable_all', 'sum')).reset_index()


def build_report(root: Path, out: Path, *, as_of: str):
    root, out = Path(root), Path(out)
    cfg = read_json(out/'resolved_config.json')
    summary = primary_summary(out)
    z = pd.read_csv(out/'zip/selected_models.csv')
    zm = pd.read_csv(out/'zip/matched_metrics.csv')
    cm = pd.read_csv(out/'county/metrics.csv')
    cop = pd.read_csv(out/'county/selected_operational_status.csv')
    counties = pd.read_csv(out/'county/county_universe_and_exclusions.csv', dtype={'county_fips':str})
    names = counties.set_index('geo_id').county_name.to_dict()
    op = pd.read_csv(out/'operational/operational_selected_models.csv')
    zp = pd.read_csv(out/'operational/current_forecasts.csv')
    cp = pd.read_csv(out/'county/current_forecasts.csv')
    m5 = pd.read_csv(out/'m5/retained_metrics.csv')
    m5f = pd.read_csv(out/'m5/current_forecasts.csv')
    m7 = pd.read_csv(out/'m7/matched_comparison.csv')
    m7s = read_json(out/'m7/run_summary.json')
    zs = read_json(out/'zip/summary.json')
    coverage = pd.read_csv(out/'county/input_coverage.csv')
    pairs = pd.concat([matched_bvar_comparisons(zm, 'postal_zip'),
                       matched_bvar_comparisons(cm, 'county')], ignore_index=True)
    pairs.to_csv(out/'bvar_vs_baselines_by_location.csv', index=False)
    performance = comparison_summary(pairs)
    performance.to_csv(out/'bvar_vs_baselines_summary.csv', index=False)

    previous_path = root/cfg['previous_output_directory']/'final_summary_table.csv'
    keys = ['geography_level', 'geo_id', 'outcome', 'horizon']
    prior = (pd.read_csv(previous_path) if previous_path.exists() else
             pd.DataFrame(columns=summary.columns))
    compare = prior.merge(summary, on=keys, how='outer', suffixes=('_previous', '_updated'), indicator=True)
    compare['selection_changed'] = compare['_merge'].eq('both') & (
        compare.preferred_specification_previous.ne(compare.preferred_specification_updated) |
        compare.estimator_previous.ne(compare.estimator_updated))
    compare['comparison_status'] = compare['_merge'].astype(str) if previous_path.exists() else 'previous_delivery_not_provisioned'
    compare.to_csv(out/'previous_run_comparison.csv', index=False)

    march_zip = zp[zp.target_month.eq('2027-03')].copy()
    march_county = cp[cp.target_month.eq('2027-03')].copy()
    march_county['selection_horizon'] = 12
    march_county['forecast'] = march_county.predicted
    march_county['origin_month'] = march_county.origin
    march_county['geo_level'] = 'county'
    march_county['train_start'] = march_county.train_start
    march_county['target_purpose'] = 'March 2027; county 12-month validation policy'
    march = pd.concat([march_zip, march_county], ignore_index=True)
    march.to_csv(out/'march_2027_selected_forecasts.csv', index=False)

    status_rows = [
        ['ZIP comparison and selection','Completed',f"{zs['universe_zips']} reference ZIPs screened; {zs['price_selected_zips']} price and {zs['rent_selected_zips']} rent ZIPs selected.",'Remaining ZIP targets lack complete five-origin validation histories.'],
        ['County comparison and selection','Completed',f"{int(counties.eligible_core.sum())} live-eligible counties; {len(cop)} target/horizon choices.",'Other registered counties lack core data; missing rent cohorts remain excluded.'],
        ['Existing M5 design','Refitted','Only the retained 20%-down payment and two existing controls.','Research comparison; no new financing specification.'],
        ['M6','Discontinued','No estimation, as previously directed.','Annual repeated HMDA measure and fixed-share proxies remain future extensions.'],
        ['Single M7 debt comparison','Refitted',f"Two fixed origins; {len(m7)} outcome/horizon score cells.",'Only two errors per cell; hindsight-only and excluded from selection.'],
        ['March 2027 forecasts','Generated where feasible',f"{len(march_zip)} ZIP policy rows and {len(march_county)} county rows.",'Blocked winners remain explicit; M5 March estimates are separate research comparisons.'],
        ['Native Stata','Inputs and code updated','Static contract and Python point references supplied.','No installed licensed runtime; execution and numerical reconciliation unverified.'],
        ['Untouched future test','Not completed','Historical assessment was already examined.','March 2027 outcomes have not happened; no current forecast accuracy can be measured yet.'],
    ]
    pd.DataFrame(status_rows,columns=['task','status','completed','remaining_or_limitation']).to_csv(out/'task_status.csv',index=False)
    pages=[]
    def table(headers,rows,widths=None,caption=''):
        return dict(headers=headers,rows=[[str(x) for x in row] for row in rows],widths=widths,caption=caption)
    def page(title,kicker,paragraphs,tables=None,source=''):
        pages.append(dict(title=title,kicker=kicker,paragraphs=paragraphs,tables=tables or [],source=source))
    def short(row):
        return f"BVAR {row.family}" if row.estimator=='BVAR' else row.estimator
    available = int(cop.current_forecast_available.sum())
    blocked = len(cop)-available
    changes = compare.groupby('geography_level').selection_changed.sum().to_dict()
    page('Forecasts rerun with refreshed data',as_of,[
        'The existing forecasting designs have been estimated again using the current live DuckDB. No archived raw file or old forecast was substituted for a new observation. The December 9 delivery is preserved; this is a separately dated update.',
        'The important change is the county activity history. Inventory, sales, new listings and sale prices now extend through November 2026 and use one consistent revised provider history. Zillow price and rent inputs generally end in October 2026, so available joint models start their forward forecasts from October.',
        f"The rerun selects models for {zs['price_selected_zips']} LA postal ZIP price series and {zs['rent_selected_zips']} rent series, plus {int(counties.eligible_core.sum())} eligible California counties. Across comparable assignments, {int(changes.get('postal_zip',0))} ZIP and {int(changes.get('county',0))} county selection identities changed relative to the previous delivery.",
        f"{available} of {len(cop)} county target/horizon choices can currently be estimated; {blocked} remain blocked. A model can perform well in the historical comparison and still fail today because a required month is missing. The separate ZIP operational policy tries the next validation-ranked feasible candidate when needed.",
        'BVAR is not automatically superior because it uses more variables. The report compares it with AR3 (a model using only the target\'s own three lags) and no-change forecasts. Read validation and later assessment separately: validation selects models, while later results show whether the earlier choice held up.'
    ],[table(['Deliverable','Updated result'],[
        ['Current joint origin','October 2026 for available county forecasts'],
        ['March 2027 distance','Five monthly steps from October 2026'],
        ['Historical fitting','Recomputed with revised data; not a real-time vintage backtest'],
        ['Financing scope','M5 retained design rerun; M6 stopped; one M7 comparison'],
        ['Previous delivery','Preserved unchanged']],[155,345])],
        'zip/summary.json; county/selected_operational_status.csv; previous_run_comparison.csv')

    page('What data does each model use?','Freshness and training history',[
        'An observation month tells you when a measurement describes the market. A provider update date tells you when the provider updated its file. A retrieval timestamp tells you when this project downloaded it. These are different dates, and all are retained in the source and coverage exports.',
        'The joint endpoint is the newest month for which all variables in a system are present. A November inventory value cannot give an October-ended price series a November price observation. Inputs are neither interpolated nor silently filled.',
        'A full January 2015-October 2026 training interval has 142 monthly levels. Taking a first log difference removes one month; the common six-month holdback removes another six transformed responses, leaving 135 usable regression responses. Series that begin later have shorter explicitly reported samples.',
        'Three lags and a three-month forecast are different concepts. Three lags describe the preceding monthly values used in each equation. The forecast horizon counts recursive steps after the last observed month. October to March is five steps, even though March is three calendar months after a December issue date.',
        'M3 and M8 still encounter missing October 2025 unemployment; M8 also requires LA CPI, which has a gap that month. A newer endpoint does not repair a missing month inside the fixed training history. These models are marked blocked rather than restarting their training windows.'
    ],[table(['Family','Existing system','Current limitation'],[
        ['M1','Price + inventory; rent cohort also includes rent','Price/rent generally limit joint endpoint to October'],
        ['M2','M1 + national 30-year mortgage rate','Latest complete rate month is November; target still limits joint endpoint'],
        ['M3','M1 + county unemployment','October 2025 labor gap blocks affected current fits'],
        ['M4','Price + inventory + homes sold + new listings','Activity reaches November; price limits joint endpoint'],
        ['M5','Retained LA 20%-down payment scenario + existing controls','October joint origin; separate research comparison'],
        ['M6','No model this iteration','Discontinued'],
        ['M7','One rate-only sales/price system versus raw-debt augmentation','Fixed historical origins; debt construction is not independently observed monthly debt'],
        ['M8','Core + mortgage rate + unemployment + LA metro CPI','Internal gaps; LA CPI is not assigned to other counties']],[40,220,240])],
        'county/input_coverage.csv; zip/variable_coverage.csv; m5/input_coverage.csv; m7/input_coverage.csv')

    page('How models were compared','Same specification rules; updated observations',[
        'The competitive families remain M1, M2, M3, M4 and M8. Lag length remains three and prior lambda remains 0.20. This update does not repeat a search over 3-, 6- and 12-lag models: 3, 6 and 12 here are forecast horizons.',
        'Validation uses five forecast origins: December 2020 and March, June, September and December 2021. A candidate must cover all five origins, use the matched training start and pass the stability rule. Lowest validation RMSE selects the winner, including the simpler models as genuine candidates.',
        'The later assessment uses ten origins from January 2023 to April 2025. Those dates had already been examined, so they cannot be relabeled as an untouched test. The refreshed history may revise both training values and actual outcomes. This report measures revised-history predictive performance, not what a forecaster could have known from the original releases.',
        'RMSE is the square root of the mean squared forecast error; large mistakes receive extra weight. MAE is the average absolute error. Directional accuracy is the fraction of forecasts getting the sign of change correct. Smaller RMSE/MAE is better; neither is a probability that a future forecast will be correct.',
        'Stability is a separate health check: the fitted lag dynamics must not amplify shocks indefinitely. It is not an accuracy guarantee. A model can pass this check at the validation origins and fail it when fitted later; the assessment tables report how many chosen BVARs stayed stable at every later origin.',
        'The comparison tables below first select the best eligible BVAR family using validation only, then compare that fixed family with its matched AR3/no-change forecasts. The later assessment never chooses the BVAR family. Win counts compare locations separately; they do not mix dollar price errors, rent errors and inventory counts into one pooled error.'
    ],source='bvar_vs_baselines_by_location.csv; zip/selection_lock.json; county/selection_lock.json')

    counts=z.groupby(['outcome','horizon','estimator']).size().unstack(fill_value=0)
    page('Which models were selected for LA ZIPs?','One choice per target and horizon',[
        f"The reference universe contains {zs['universe_zips']} LA postal ZIP entries. Only series with a complete, stable five-origin validation candidate receive a selection. All reference entries remain in the exclusion/status export, including those without usable target histories.",
        'ZIP models forecast native ZIP home values and rents. County inventory, sales, new listings and unemployment are explicitly shared controls where used. They are not ZIP measurements. Redfin rolling-three-month ZIP observations are not relabeled as native monthly inventory or sales.',
        'The table counts the original validation winners after refitting. A different operational choice may be used today if that winner has missing inputs or unstable dynamics. The full ZIP-by-ZIP map and the fallback reason are included in the CSV outputs.',
        'A selected BVAR means it won this specific validation contest; it does not mean every ZIP or every horizon favors BVAR. Rent coverage is narrower because the matched price-plus-rent histories must exist at all required validation origins.'
    ],[table(['Target','Horizon','BVAR','AR3','No change'],[[LABELS[o],h,int(row.get('BVAR',0)),int(row.get('AR3',0)),int(row.get('NAIVE',0))] for (o,h),row in counts.iterrows()],[180,65,85,85,85])],
        'zip/selected_models.csv; zip/all_zip_outcome_status.csv; operational/operational_selected_models.csv')
    for level,title in [('postal_zip','Did BVAR beat simpler models for ZIPs?'),('county','Did BVAR beat simpler models for counties?')]:
        for phase in ['validation','retrospective']:
            selected=performance[(performance.geography_level==level)&(performance.phase==phase)]
            headers=['Target','h','Locations','Beats AR3','Beats no change','Beats both']
            data=[[LABELS[r.outcome],r.horizon,r.locations,f'{r.beats_ar3}/{r.locations}',f'{r.beats_naive}/{r.locations}',f'{r.beats_both}/{r.locations}'] for r in selected.itertuples()]
            widths=[130,25,65,90,100,90]
            if phase=='retrospective':
                headers[2]='Places'
                headers.append('Stable at every origin')
                data=[row+[f'{int(n)}/{int(total)}'] for row,n,total in zip(data,selected.stable_locations,selected.locations)]
                widths=[105,30,45,75,85,80,80]
            page(title,'Validation' if phase=='validation' else 'Later revised-history assessment',[
                'Each row reports how many eligible locations had lower BVAR RMSE than the matched simpler forecast. Ties are not counted as wins. The denominator is the number with the full matched origin set, not all registered geographies.',
                'The BVAR family is chosen using validation results only. The later table evaluates that same choice and may show that its advantage did not persist. No significance claim is inferred from these win counts.',
                'The full paired file also preserves individual RMSEs, percentage gains, exact origins, training start and the later stability flag. An unstable later model is not silently removed to improve the reported score.'
            ],[table(headers,data,widths)],
                'bvar_vs_baselines_by_location.csv; bvar_vs_baselines_summary.csv')

    county=summary[summary.geography_level.eq('county')].copy()
    for targets,title in [(['p','r'],'County choices: home values and rents'),(['i','s'],'County choices: inventory and sales')]:
        rows=[]
        for geo in counties.loc[counties.eligible_core,'geo_id']:
            for outcome in targets:
                values=[]
                for h in [3,6,12]:
                    g=county[(county.geo_id==geo)&(county.outcome==outcome)&(county.horizon==h)]
                    if g.empty: values.append('No eligible selection')
                    else:
                        r=g.iloc[0];values.append(short(r)+(' [blocked]' if str(r.current_status).startswith('blocked') else ''))
                rows.append([names[geo],LABELS[outcome],*values])
        page(title,'All eligible California counties',[
            'The displayed choice is the validation winner, not a replacement chosen using later performance. [blocked] means the selected model cannot be run on the current fixed training interval; its historical selection is still retained for transparency.',
            'The county policy keeps benchmarks at their parent comparison system\'s joint endpoint. It does not apply the separate ZIP fallback policy to counties. Alameda and Santa Clara rent histories have internal 2020 gaps, so their rent cohorts remain unavailable under these rules.'
        ],[table(['County','Target','3 months','6 months','12 months'],rows,[100,115,95,95,95])],
            'county/selected_model_assessment.csv; county/selected_operational_status.csv; county/target_selection_status.csv')

    la=county[county.geo_id.eq('COUNTY_06037')]
    page('Los Angeles County: how to read the result','Historical winner versus a forecast available today',[
        'For each target, read the model name together with the current status. A blocked winner is not an issued forecast. The export preserves the exact reason, rather than supplying an unmarked substitute.',
        'The LA price winner remains an M8 system in this run. Its current training interval encounters the unemployment/CPI gaps, so no selected LA price forecast is issued. Other price systems and M5 can still be studied, but their results are not relabeled as the winning forecast.',
        'For available models, the October origin includes all usable observations through that month. It does not use future November values for a target that has not been observed in November. Current projections are research outputs whose actual future accuracy is unknown.'
    ],[table(['Target','h','Selected model','Validation RMSE','Later RMSE','Current status'],[[LABELS[r.outcome],r.horizon,short(r),number(r.validation_rmse),number(r.retrospective_rmse),'Blocked' if str(r.current_status).startswith('blocked') else 'Available'] for r in la.itertuples()],[105,25,85,95,95,95])],
        'final_summary_table.csv; county/current_forecasts.csv; county/failed_jobs.csv')

    examples=[]
    for r in march_county[march_county.geo_id.eq('COUNTY_06037')].itertuples():
        examples.append(['Los Angeles County',LABELS[r.outcome],r.estimator,r.origin_month,r.horizon,number(r.forecast,2)])
    example_zips=list(march_zip.geo_id.drop_duplicates().head(3))
    for r in march_zip[march_zip.geo_id.isin(example_zips)&march_zip.selection_horizon.eq(3)].itertuples():
        examples.append([r.geo_id,LABELS[r.outcome],r.estimator,r.origin_month,r.horizon,number(r.forecast,2)])
    page('March 2027 forecasts have been generated','Actual horizon follows the data origin',[
        f"There are {len(march_zip)} ZIP policy-specific March rows and {len(march_county)} county March rows in the combined selected-forecast file. These are forecasted levels, not observed outcomes. ZHVI is a modeled typical home-value index in dollars; it is not the expected sale price of an individual house.",
        'An October 2026 origin gives a five-step March forecast. The county March illustration uses the model selected by that target\'s 12-month policy. ZIP outputs illustrate March for each 3-, 6- and 12-month selection policy, so more than one model can give a March estimate for the same ZIP. There is no separately tuned universal March winner.',
        'The examples below use the ZIP three-month selection policy for brevity; every policy is retained in the complete CSV. Inspect training start, actual origin, horizon, fallback rank and any rent-vintage review flag before interpreting a number.',
        'The four previously flagged ZIP rent joins remain explicitly flagged when relevant. Forecasting with the accepted observations does not resolve a source-vintage concern, and this rerun does not alter or smooth those observations.'
    ],[table(['Place','Target','Estimator','Origin','Steps','March level'],examples,[110,105,65,65,45,110])],
        'march_2027_selected_forecasts.csv; operational/current_forecasts.csv; m5/march_2027_forecasts.csv')

    m5rows=[]
    for row in m5[(m5.model_id=='M5_payment_20pct')&(m5.estimator=='BVAR')].itertuples():
        m5rows.append([row.phase.replace('previously_examined_',''),LABELS[row.outcome],row.horizon,number(row.rmse),number(row.rmse_improvement_vs_rate_baseline_pct)+'%',number(row.rmse_improvement_vs_AR3_pct)+'%'])
    m5march=m5f[m5f.target_month.eq('2027-03')&m5f.model_id.eq('M5_payment_20pct')&m5f.estimator.eq('BVAR')]
    page('M5: the existing 20%-down model was refitted','No new financing specification',[
        'M5 adds the existing assumed 20%-down monthly mortgage payment to price, inventory and the mortgage rate. Its controls are the existing rate-only system and rate-plus-sale-price system. A payment scenario is a constructed affordability measure, not an observed median borrower payment.',
        'The same specifications were rerun from January 2015 through their actual forecast origins. No 10% or 3.5% model was added in this iteration. The current common origin is October 2026, with 142 monthly levels and 135 regression responses.',
        'A positive gain in the table means lower RMSE for M5; a negative gain means M5 was worse. Good validation results do not establish that the payment input adds dependable later predictive information. The underlying-price control helps distinguish payment construction effects from additional independent information.',
        'The three current BVAR fits are stable. Six historical fits, covering all three specifications at July and October 2023, have unstable dynamics. Their errors remain in the fixed-origin retrospective comparison; they are not dropped to improve the scores.',
        'Current M5 March estimates remain research comparisons: '+ '; '.join(f'{LABELS[r.outcome]} {number(r.predicted,2)}' for r in m5march.itertuples())+'. They do not replace a blocked selected county model without an explicitly adopted selection policy.'
    ],[table(['Period','Target','h','M5 RMSE','Gain vs rate BVAR','Gain vs AR3'],m5rows,[95,105,25,85,95,95])],
        'm5/retained_metrics.csv; m5/current_forecasts.csv; m5/fit_diagnostics.csv')

    page('M6 remains stopped; M7 has one comparison','More observed targets, same exploratory experiment',[
        'M6 is still discontinued. Repeating an annual HMDA down-payment proportion in monthly rows does not create new monthly information. A fixed 20% cash amount is proportional to price and does not solve that measurement problem.',
        'M7 retains one LA price/sales/rate system compared with the same system plus acs_implied_first_mortgage_balance_raw_monthly_rt. The two forecast origins remain July and October 2025, with a January 2022 start. There were four fits, not a new specification search.',
        'The debt measure is an ACS-anchored mortgage-rate scenario. Its reconstructed history is not proof that these inputs were available to a forecaster at a 2025 origin. M7 therefore remains hindsight-only and excluded from model selection.',
        'The updated sales observations now allow the previously missing 12-month sales errors to be scored. Every score cell has only two errors. Even a large percentage improvement at one horizon is weak evidence of general forecasting superiority, particularly when price or other horizons worsen.'
    ],[table(['Target','h','Errors','Rate-only RMSE','Debt RMSE','Debt RMSE gain'],[[LABELS[r.outcome],r.horizon,r.n,number(r.baseline_rmse),number(r.debt_rmse),number(r.rmse_improvement_pct)+'%'] for r in m7.itertuples()],[110,25,45,110,110,100])],
        'm7/matched_comparison.csv; m7/run_summary.json; m7/debt_dependency_lineage.csv')

    page('What is complete, blocked or deferred?','Limitations are part of the result',[
        'The refreshed runs are reproducible research calculations. Data gaps and narrow validation coverage are not replaced by invented observations. A model is not dependable simply because its last input is recent; it also needs sound measurement, adequate history, stable behavior and successful forecasting on genuinely new outcomes.',
        'The fixed training floor, lag, prior, origin schedule, no-gap policy and fallback rule are inherited project choices. They were preserved here to isolate the data update. Shrinkage reduces coefficients toward prior means; it does not guarantee protection of important predictors or automatically delete variables at exactly zero.',
        'Native Stata execution remains unverified because this computer has no licensed Stata installation. Exported monthly levels, specifications, job schedules and Python point forecasts support later reproduction, but a static CSV audit is not a Stata run.'
    ],[table(['Task','Status','Remaining limitation'],[[r[0],r[1],r[3]] for r in status_rows],[140,100,260])],
        'task_status.csv; input coverage and failure exports; stata_static_contract_audit.json')

    audit=read_json(out/'stata_static_contract_audit.json') if (out/'stata_static_contract_audit.json').exists() else {}
    qa=read_json(out/'qa_results.json') if (out/'qa_results.json').exists() else {}
    qa_text = ('Final project QA has not yet been recorded in this report.' if not qa else
        f"The full test suite reports {qa.get('pytest',{}).get('passed','unrecorded')} passing tests. "
        f"Standalone database validation reports {qa.get('pipeline_validate',{}).get('structural_errors','unrecorded')} structural errors "
        f"and {qa.get('pipeline_validate',{}).get('warning_checks','unrecorded')} warning checks. "
        f"The complete forecasting command is recorded as {qa.get('end_to_end',{}).get('status','unrecorded')}.")
    page('Reproduce and inspect the complete results','A separately dated delivery',[
        'Run .venv/Scripts/python.exe run_final_forecasting.py --stage all from the full provisioned project. The fixed configuration selects the December 10 output directory, leaving the December 9 results intact. The command refits ZIP and county comparisons and the retained M5 design, runs the single M7 pair, produces current forecasts, exports native Stata inputs and rebuilds this report.',
        'Start with final_summary_table.csv for every selected geography/target/horizon, previous_run_comparison.csv for changed choices and dates, and march_2027_selected_forecasts.csv for future levels. The ZIP operational map separates original winners from fallbacks; the county status table lists blocked winners.',
        f"The combined native input audit currently records {audit.get('approved_jobs','not yet recorded')} scheduled jobs and status {audit.get('status','not yet recorded')}. Stata itself has not been executed.",
        qa_text+' Detailed logs are retained beside the results. Passing software checks does not establish future forecast accuracy.',
        'Git transfers code and configuration, not ignored databases or raw/source/build files. Collaborators need the full working project and actual writable DuckDB separately provisioned. The delivery includes analysis CSVs and provenance; it does not contain a database snapshot or a Stata license.'
    ],[table(['File','Purpose'],[
        ['final_summary_table.csv','Every selected ZIP/county model, matched error and current status'],
        ['bvar_vs_baselines_by_location.csv','Detailed matched BVAR/AR3/no-change comparisons'],
        ['previous_run_comparison.csv','Old versus updated choices and endpoints'],
        ['march_2027_selected_forecasts.csv','All available selected March illustrations'],
        ['zip/; county/; m5/; m7/; operational/','Full numerical evidence, input coverage and failures'],
        ['stata_input/; delivery ZIP','Native estimation inputs, schedule and Python reference points']],[225,275])],
        'resolved_config.json; qa_results.json; input_database_audit.json; previous_delivery_checksums.json')
    content=dict(title='Housing forecasting: refreshed-data rerun',issue_date=as_of,pages=pages,
        primary_selection_rows=len(summary),no_untouched_test=True,stata_executed=False,
        source_directory=str(out.resolve()),previous_delivery_preserved=True)
    (out/'report_content.json').write_text(json.dumps(content,indent=2,default=str),encoding='utf-8')
    target=root/'output/pdf'/f"BVAR_Finalization_{as_of.replace('-','_')}.pdf"
    target.parent.mkdir(parents=True,exist_ok=True)
    render_report(pages,target,as_of=as_of)
    return target
