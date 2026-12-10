"""Beginner-readable report built from the authorized interpolation rerun."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from .final_report import number, render_report

NAMES = {'COUNTY_06001':'Alameda', 'COUNTY_06037':'Los Angeles', 'COUNTY_06059':'Orange',
         'COUNTY_06065':'Riverside', 'COUNTY_06067':'Sacramento', 'COUNTY_06071':'San Bernardino',
         'COUNTY_06073':'San Diego', 'COUNTY_06085':'Santa Clara', 'METRO_31080':'LA metro'}
TARGETS = {'p':'Home value', 'r':'Rent', 'i':'Inventory', 's':'Homes sold'}


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def build_report(root, out):
    root, out = Path(root), Path(out)
    cs, zs = read(out/'county/summary.json'), read(out/'zip/summary.json')
    layer = pd.read_csv(out/'inputs/interpolated_input_values.csv')
    county = pd.read_csv(out/'county/operational_selected_models.csv')
    zips = pd.read_csv(out/'zip/operational_selected_models.csv')
    cp = pd.read_csv(out/'county/current_forecasts.csv')
    zp = pd.read_csv(out/'zip/current_forecasts.csv')
    cm = pd.read_csv(out/'county/postgap_matched_metrics.csv')
    zm = pd.read_csv(out/'zip/postgap_matched_metrics.csv')
    zsummary = pd.read_csv(out/'zip/postgap_summary.csv')
    cc = pd.read_csv(out/'county/current_comparison_forecasts.csv')
    csen = pd.read_csv(out/'county/anchor_sensitivity_summary.csv')
    zsen = pd.read_csv(out/'zip/anchor_sensitivity_summary.csv')
    zsen['range_pct_of_midpoint'] = 100*(zsen.max_forecast-zsen.min_forecast)/((zsen.max_forecast+zsen.min_forecast)/2).abs()
    choices = pd.concat([county, zips.rename(columns={'original_source_spec_id':'original_spec_id'})], ignore_index=True)
    choices.to_csv(out/'current_model_choices.csv', index=False)
    forecasts = pd.concat([cp, zp], ignore_index=True)
    forecasts.to_csv(out/'current_forecasts.csv', index=False)
    march = forecasts[forecasts.target_month.eq('2027-03')]
    march.to_csv(out/'march_2027_forecasts.csv', index=False)
    paired = pd.concat([
        cm.assign(geography_level='county').rename(columns={'n':'paired_origins', 'original_rmse':'imputed_rmse',
            'original_gain_vs_fallback_pct':'rmse_gain_pct'}),
        zm.assign(geography_level='postal_zip')], ignore_index=True)
    paired.to_csv(out/'postgap_comparison_by_location.csv', index=False)
    pages=[]
    def table(headers, rows, widths=None):
        return dict(headers=headers,rows=[[str(x) for x in row] for row in rows],widths=widths)
    def page(title,kicker,paragraphs,tables=None,source=''):
        pages.append(dict(title=title,kicker=kicker,paragraphs=paragraphs,tables=tables or [],source=source))
    page('October gaps filled for modeling','Documented interpolation rerun | December 10, 2026',[
        'Nine missing October 2025 macro observations were estimated in a separate DuckDB modeling table. Original BLS values remain missing in canonical facts and clean tables; raw source files and the preceding forecasting delivery are unchanged.',
        f"All {cs['original_restored']} previously blocked county selections and {zs['original_m3_m8_restored']} ZIP selections now fit and pass the current stability check. The approved layer is used in the active research forecasts, with the existing validation ranking and model parameters preserved.",
        'Operational success does not establish an accuracy improvement. In the recent paired assessment, LA M8 price forecasts were worse than the M2 fallback at three and six months. Most affected ZIP price models also had higher RMSE than their fallbacks; the affected rent comparisons were more favorable.',
        'The method is adopted as a documented input treatment for the original model-selection policy. It is not a claim that every restored M3/M8 model is now the best choice for future forecasting. The complete-data fallback remains an explicit comparison, and these are research forecasts.',
        'M3 adds unemployment to the price/inventory system; the rent system also includes rent. M8 adds the mortgage rate, unemployment and LA-area CPI to the core system. ZIP outcomes remain ZIP measurements, with explicitly shared county/metro controls.'
    ],[table(['Result','County','LA postal ZIP'],[
        ['Available target/horizon choices',f"{cs['available_cells']}/{cs['selected_cells']}",f"{zs['available_cells']}/{zs['selected_cells']}"],
        ['Original M3/M8 choices restored',cs['original_restored'],zs['original_m3_m8_restored']],
        ['Choices using interpolated inputs',cs['interpolation_used_cells'],zs['adopted_interpolation_cells']],
        ['Current forecast origin','October 2026','October 2026'],
        ['March 2027 forecast distance','Five monthly steps','Five monthly steps']],[240,130,130])],
        'inputs/interpolation_layer_manifest.json; county/summary.json; zip/summary.json')

    page('Exactly which values were estimated?','Same variable, same geography, two neighboring months',[
        'For each approved series, October = 0.5 x September + 0.5 x November. Interpolation happens on the original levels: unemployment is in percentage points and CPI is an index. The model transforms CPI into monthly log changes only after the level is filled.',
        'The entries below are constructed estimates, not official October observations. The original provider files contain unavailable-value markers. No housing prices, rents, inventory, sales, other months or other geographies are interpolated.',
        'Every estimate records both anchor dates/values, source ID, source vintage, retrieval timestamp, source filename, checksum, method and flags. A fingerprint check rejects stale or changed estimates. An official October value would require retiring or explicitly revising this fixed layer; it would never be overwritten.'
    ],[table(['Place','Variable','September','November','Estimated October'],[
        [NAMES[r.geo_id], 'CPI index' if r.variable_id.startswith('cpi') else 'Unemployment %',
         number(r.left_value,4),number(r.right_value,4),number(r.imputed_value,4)] for r in layer.itertuples()
    ],[100,115,90,90,105])], 'inputs/interpolated_input_values.csv; inputs/interpolation_transformation_log.csv')

    page('What was rerun and how was it judged?','Data timing, model rules and comparison limits',[
        'The original five validation origins (December 2020 and March/June/September/December 2021) and January 2023-April 2025 assessment origins precede the missing month. Filling October 2025 cannot demonstrate an improvement at those earlier training origins. Their established rankings remain unchanged.',
        'Current fits use lag 3, Minnesota prior lambda 0.20, the January 2015 training floor and six-month common holdback. A complete January 2015-October 2026 sample contains 142 monthly levels and 135 regression responses. Exact start/end and response counts are retained for every current forecast.',
        'The execution rule retains the original validation winner when its current inputs are complete, its forecast finite and its lag dynamics stable (spectral radius below one). If a model fails, the next stable candidate in the same validation ranking is used. New post-gap errors do not reorder that ranking.',
        'The comparator is the best feasible no-imputation model from the fixed present-day validation ranking, held constant across the assessment origins. This is not a simulation of choosing a new fallback at each past date. County benchmark samples retain their parent system endpoint; ZIP benchmarks retain their native target endpoint.',
        'All post-gap assessments use revised histories. Both anchor observation months must be on or before the modeled origin, but original publication-time vintages are not reconstructed. November 2025 month labeling does not mean all November data were published during November. No real-time availability or untouched-test claim is made.'
    ],[table(['Target and lead','Possible post-gap origins','Evidence available now'],[
        ['Price/rent, 3 months','Nov 2025-Jul 2026','Up to nine paired errors'],
        ['Price/rent, 6 months','Nov 2025-Apr 2026','Up to six paired errors'],
        ['Price/rent, 12 months','None realized','Future accuracy not yet measurable'],
        ['Selected inventory, 12 months','Nov 2025 only','One error per eligible county']],[165,160,175])],
        'county/postgap_coverage.csv; zip/postgap_matched_metrics.csv; operational policy files')

    affected = county[county.interpolation_used]
    page('County choices restored by interpolation','All 21 originally blocked selections',[
        'Each row is one county/target/forecast-horizon choice, not a different county. These choices now use the original selected M3/M8 model with the explicitly estimated macro input. The other county choices do not require interpolation.',
        'Passing the current stability check means fitted shocks do not grow without bound under the model dynamics. It does not guarantee accurate predictions. The following pages compare realized errors and keep the fallback alternative visible.'
    ],[table(['County','Target','h','Restored model','Stable now','Input origin'],[
        [NAMES[r.geo_id],TARGETS[r.outcome],r.selection_horizon,r.family+' BVAR',
         'Yes' if r.current_radius<1 else 'No',r.current_origin]
        for r in affected.sort_values(['geo_id','outcome','selection_horizon']).itertuples()
    ],[110,95,30,95,70,100])], 'county/operational_selected_models.csv; county/candidate_attempts.csv')

    la = cm[(cm.geo_id=='COUNTY_06037') & (cm.outcome=='p')]
    lapoints = cc[(cc.geo_id=='COUNTY_06037') & (cc.outcome=='p') & cc.selection_horizon.eq(12)]
    pointrows=[]
    for (target,h),g in lapoints.groupby(['target_month','horizon']):
        a=g[g.role=='original_interpolated'].iloc[0];b=g[g.role=='unimputed_fallback'].iloc[0]
        pointrows.append([target,h,number(a.forecast,2),number(b.forecast,2),number(a.forecast-b.forecast,2)])
    page('LA County price: M8 is usable, but M2 still matters','Actual error comparison versus future projections',[
        'The restored LA price model is M8: price, inventory, mortgage rate, unemployment and LA CPI. Its complete-data fallback is M2: price, inventory and mortgage rate. Both now use the January 2015-October 2026 history for current projections.',
        'In the post-gap comparison, M8 has higher RMSE than M2 at both observable price horizons. Lower RMSE is better. These short overlapping samples do not establish a universal winner, and no twelve-month post-gap price error is yet observable.',
        'The active research map follows the unchanged validation selection and current-stability rule, so it restores M8. This choice should not be described as selecting M8 because it beat M2 in the recent comparison. Both sets of projections are retained for review.',
        'The second table contains future home-value index levels in dollars. They are model projections, not observed outcomes or predictions for an individual property. March is five steps from October, even though it is three calendar months after a December issue date.'
    ],[table(['Lead','Errors','M8 RMSE','M2 RMSE','M8 error change'],[
        [r.horizon,r.n,number(r.original_rmse,2),number(r.fallback_rmse,2),number(-r.original_gain_vs_fallback_pct,2)+'% higher']
        for r in la.itertuples()],[50,50,130,130,140]),
       table(['Target month','Steps','M8 projection','M2 projection','M8 minus M2'],pointrows,[100,40,120,120,120])],
       'county/postgap_matched_metrics.csv; county/current_comparison_forecasts.csv')

    page('County accuracy after the missing month','All matched affected comparisons',[
        'Positive gain means the interpolated original model has lower RMSE than the complete-data fallback; negative gain means it has higher RMSE. Only common origins, actual outcomes and training starts are paired. Failed fits and missing targets are retained in separate failure/coverage exports.',
        f"The original model has lower RMSE in {int((cm.original_rmse<cm.fallback_rmse).sum())} of {len(cm)} scored county target/horizon cells. Four inventory comparisons have only one twelve-month error each. An unusually large gain or loss from one error cannot establish dependable superiority.",
        'These are forecast errors after the gap was filled, not errors against a known true October macro value. The missing October unemployment/CPI observations remain unknown. Monthly multi-step errors overlap, so they are not independent observations.'
    ],[table(['County','Target','h','Errors','Original RMSE','Fallback RMSE','Gain'],[
        [NAMES[r.geo_id],TARGETS[r.outcome],r.horizon,r.n,number(r.original_rmse,2),number(r.fallback_rmse,2),number(r.original_gain_vs_fallback_pct,1)+'%']
        for r in cm.sort_values(['geo_id','outcome','horizon']).itertuples()
    ],[95,70,30,40,95,95,75])], 'county/postgap_forecasts.csv; county/postgap_matched_metrics.csv; county/postgap_coverage.csv')

    page('LA ZIP comparisons','Shared controls restored; ZIP targets remain observed',[
        f"All {zs['affected_original_m3_m8_choices']} affected original M3/M8 choices now fit stably. The full current map covers {zs['selected_cells']} target/horizon choices across 274 price ZIPs and 74 rent ZIPs. It retains 810 BVAR, 223 AR3 and 11 no-change selections under the existing validation ranking.",
        'The recent price results are generally less favorable for the restored models than for the fixed fallbacks. The affected rent results are more favorable. These denominators refer only to original M3/M8 choices with paired post-gap evidence, not all eligible ZIPs.',
        f"There are {zs['postgap_h12_cells_pending']} affected twelve-month ZIP choices without realized post-gap targets. Their future projections exist, but their twelve-month accuracy is not yet observable. All currently adopted choices pass their own stability check.",
        'The four existing ZIP rent-vintage review flags remain in the output when relevant. Interpolating macro inputs does not resolve those source-vintage issues or create more native ZIP rent observations.'
    ],[table(['Target','h','ZIP comparisons','Original beats fallback','Median RMSE gain','Stable at every origin'],[
        [TARGETS[r.outcome],r.horizon,r.comparison_cells,f'{r.imputed_beats_fallback}/{r.comparison_cells}',
         number(r.median_rmse_gain_pct,2)+'%',f'{r.stable_at_all_origins}/{r.comparison_cells}']
        for r in zsummary.itertuples()
    ],[70,30,85,115,95,105])], 'zip/postgap_summary.csv; zip/postgap_matched_metrics.csv; zip/operational_selected_models.csv')

    lasen = csen[(csen.geo_id=='COUNTY_06037') & csen.outcome.eq('p') & csen.selection_horizon.eq(12) & csen.target_month.eq('2027-03')].iloc[0]
    page('How sensitive are forecasts to the estimated value?','Three assumptions, one adopted input layer',[
        'The adopted scenario is the linear midpoint. Two additional diagnostics use September alone or November alone for the missing October level. They change only the approved macro cells and are never written as official observations or used to select the preferred scenario.',
        f"For LA's March price projection, these assumptions produce a range of ${number(lasen.maximum_forecast-lasen.minimum_forecast,2)}, about {number(lasen.range_pct_of_linear,5)}% of the linear forecast. The maximum county range across the compared targets/horizons is {number(csen.range_pct_of_linear.max(),5)}%. The maximum ZIP range relative to its endpoint-forecast midpoint is {number(zsen.range_pct_of_midpoint.max(),5)}%.",
        'Small sensitivity to these particular replacement values means the current fitted predictions barely change across these scenarios. It does not establish high accuracy: a forecast can be insensitive to the interpolation assumption and still have larger errors than a fallback model.',
        'The smooth-level assumption may miss seasonal variation or a shutdown-related shock. Interpolation can smooth a series artificially and affect lag relationships. These diagnostics examine two nearby alternatives; they do not cover every plausible missing value.',
        'The scenario range is not a confidence interval. Current point forecasts condition on the selected imputed values. Any conditional posterior bands would still need additional work to incorporate uncertainty about the missing observations themselves.'
    ],[table(['LA March price sensitivity','Value'],[
        ['Minimum across three assumptions',number(lasen.minimum_forecast,2)],
        ['Adopted linear-midpoint forecast',number(lasen.linear_forecast,2)],
        ['Maximum across three assumptions',number(lasen.maximum_forecast,2)],
        ['Stable scenarios',f'{int(lasen.stable_scenarios)}/{int(lasen.scenarios)}']],[310,190])],
        'county/anchor_sensitivity_summary.csv; zip/anchor_sensitivity_summary.csv')

    qa=read(out/'qa_results.json') if (out/'qa_results.json').exists() else {}
    qa_text = ('Full-project checks are pending in this draft.' if not qa else
        f"Full pytest: {qa['pytest']['passed']} passed. Focused follow-up after the final configuration guards: {qa.get('focused_followup', {}).get('passed', 'not recorded')} passed. Database validation: {qa['pipeline_validate']['structural_errors']} structural errors, {qa['pipeline_validate']['warning_checks']} warning checks. The complete interpolation command passed.")
    audit=read(out/'stata_static_contract_audit.json') if (out/'stata_static_contract_audit.json').exists() else {}
    page('What is active, preserved and still unverified?','Reproduction and final checks',[
        'Use python run_interpolated_forecasting.py --stage all to rebuild the isolated layer, rerun county/ZIP comparisons, export current forecasts and native inputs, and recreate this delivery. The standard finalization command also invokes this documented stage when enabled in its configuration.',
        'The active research policy uses the approved layer while preserving the original validation rankings. It retains stable original winners and keeps the complete-data fallback comparison. It does not claim a blanket improvement in recent price accuracy. M5, M6 and M7 are outside this narrow rerun; their prior treatment remains documented in the base delivery.',
        f"The combined current forecast file contains {len(forecasts)} policy-specific rows, including {len(march)} March rows. County March rows use the twelve-month selection policy; ZIP March rows retain each three/six/twelve-month selection policy, so a ZIP may have multiple March estimates.",
        qa_text+' Original canonical fact counts/content hashes and protected prior-delivery file hashes are checked separately. The new derived table is also subject to structural project QA.',
        f"The native input audit schedules {audit.get('approved_jobs','pending')} current jobs. Native Stata has not been executed because no licensed runtime is installed. Inputs and Python point references are provided; static checks do not prove Stata syntax or numerical equivalence.",
        'Future realized outcomes, a genuine real-time vintage evaluation and imputation-aware forecast uncertainty remain unfinished. Git does not contain ignored databases or source archives; provision the full working project and writable DuckDB separately.'
    ],[table(['Output','Purpose'],[
        ['current_model_choices.csv','All county/ZIP policies and their interpolation flags'],
        ['march_2027_forecasts.csv','Current March levels with origin, horizon and sample'],
        ['postgap_comparison_by_location.csv','Paired errors, sample counts and pending comparisons'],
        ['inputs/; county/; zip/','Exact construction, lineage, diagnostics and sensitivities'],
        ['stata_input/; delivery ZIP','Native code, current job schedule and reference points']],[240,260])],
        'qa_results.json; canonical_preservation.json; prior_delivery_checksums.json; stata_static_contract_audit.json')
    content=dict(title='October 2025 macro interpolation and forecasting',as_of='2026-12-10',pages=pages,
                 county=cs,zip=zs,interpolation_adopted=True,accuracy_improvement_not_established=True,native_stata_executed=False)
    (out/'report_content.json').write_text(json.dumps(content,indent=2,default=str),encoding='utf-8')
    path=root/'output/pdf/BVAR_Interpolation_2026_12_10.pdf'
    path.parent.mkdir(parents=True,exist_ok=True)
    render_report(pages,path,as_of='2026-12-10')
    return path
