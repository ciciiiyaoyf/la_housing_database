version 17.0
/* Native scores for frozen policies. Import policy identities only: Python's
   stored error columns are deliberately discarded. Different selected windows
   are compared on identical locations, outcomes, forecast origins and horizons,
   rather than requiring the windows themselves to be equal. No model is tuned. */
tempfile policies benchmark
import delimited using "$FINAL_INPUT/policy_selection.csv", clear stringcols(_all) varnames(1)
keep policy_id policy_role selection_policy original_spec_id geo_level geo_id outcome horizon spec_id
destring horizon, replace
if "$FINAL_LEVEL"!="" keep if geo_level=="$FINAL_LEVEL"
if "$FINAL_ID"!="" keep if geo_id=="$FINAL_ID"
if _N isid policy_id
save `policies'

joinby geo_level geo_id outcome horizon spec_id using "$FINAL_RESULTS/performance.dta", unmatched(master)
generate str64 native_score_status="Native performance calculated; inspect completeness and stability"
replace native_score_status="No successful native historical fits for this policy" if _merge==1
drop _merge
save "$FINAL_RESULTS/policy_performance.dta", replace
export delimited using "$FINAL_RESULTS/policy_performance.csv", replace datafmt

use `policies', clear
joinby geo_level geo_id outcome horizon spec_id using "$FINAL_RESULTS/backtest_forecasts.dta", unmatched(master)
generate byte native_estimate_available=_merge==3
drop _merge
save "$FINAL_RESULTS/policy_backtest_forecasts.dta", replace
export delimited using "$FINAL_RESULTS/policy_backtest_forecasts.csv", replace datafmt

/* Create valid empty tables before a filtered run can exhaust a comparison. */
preserve
clear
set obs 1
foreach name in geo_level geo_id phase outcome policy_id policy_role benchmark_policy_id benchmark_policy_role comparison_group model_train_start_min model_train_start_max benchmark_train_start_min benchmark_train_start_max {
    generate str244 `name'=""
}
foreach name in horizon n_matched n_model_available n_benchmark_available rmse benchmark_rmse mae benchmark_mae rmse_gain_pct mae_gain_pct identical_origin_sets identical_window_share {
    generate double `name'=.
}
keep if 0
export delimited using "$FINAL_RESULTS/matched_policy_comparison.csv", replace
restore

keep if native_estimate_available & !missing(actual,forecast)
keep if inlist(phase,"validation","assessment")
keep if inlist(policy_role,"core_primary","core_fixed_baseline","core_ar3_benchmark","core_no_change_benchmark","m5_primary","m5_fixed_baseline","m5_finite_sensitivity")
if _N {
    isid policy_id phase origin_month
    generate str244 comparison_group="core"
    replace comparison_group="m5:"+original_spec_id if substr(policy_role,1,3)=="m5_"
    bysort policy_id phase: generate long n_available=_N
    generate int train_start_id=monthly(actual_train_start,"YM")
    preserve
    keep if inlist(policy_role,"core_fixed_baseline","core_ar3_benchmark","core_no_change_benchmark","m5_fixed_baseline","m5_finite_sensitivity")
    keep geo_level geo_id phase outcome origin_month horizon comparison_group policy_id policy_role squared_error absolute_error actual n_available train_start_id
    rename policy_id benchmark_policy_id
    rename policy_role benchmark_policy_role
    rename squared_error benchmark_squared_error
    rename absolute_error benchmark_absolute_error
    rename actual benchmark_actual
    rename n_available n_benchmark_available
    rename train_start_id benchmark_train_start_id
    save `benchmark'
    local nbench=_N
    restore
    keep if inlist(policy_role,"core_primary","m5_primary")
    if _N & `nbench'>0 {
        rename n_available n_model_available
        capture noisily joinby geo_level geo_id phase outcome origin_month horizon comparison_group using `benchmark'
        local join_rc=_rc
        if `join_rc'==2000 keep if 0
        else if `join_rc' exit `join_rc'
        if _N {
            assert abs(actual-benchmark_actual)<=1e-10*max(1,abs(actual))
            generate byte same_window=train_start_id==benchmark_train_start_id
            collapse (count) n_matched=error (first) n_model_available n_benchmark_available ///
                (mean) model_mse=squared_error benchmark_mse=benchmark_squared_error ///
                mae=absolute_error benchmark_mae=benchmark_absolute_error identical_window_share=same_window ///
                (min) model_start_min=train_start_id benchmark_start_min=benchmark_train_start_id ///
                (max) model_start_max=train_start_id benchmark_start_max=benchmark_train_start_id, ///
                by(geo_level geo_id phase outcome horizon policy_id policy_role benchmark_policy_id benchmark_policy_role comparison_group)
            generate double rmse=sqrt(model_mse)
            generate double benchmark_rmse=sqrt(benchmark_mse)
            generate double rmse_gain_pct=100*(1-rmse/benchmark_rmse) if benchmark_rmse>0
            generate double mae_gain_pct=100*(1-mae/benchmark_mae) if benchmark_mae>0
            generate byte identical_origin_sets=n_matched==n_model_available & n_matched==n_benchmark_available
            generate str7 model_train_start_min=string(model_start_min,"%tmCCYY-NN")
            generate str7 model_train_start_max=string(model_start_max,"%tmCCYY-NN")
            generate str7 benchmark_train_start_min=string(benchmark_start_min,"%tmCCYY-NN")
            generate str7 benchmark_train_start_max=string(benchmark_start_max,"%tmCCYY-NN")
            drop model_mse benchmark_mse model_start_min model_start_max benchmark_start_min benchmark_start_max
            format rmse benchmark_rmse mae benchmark_mae rmse_gain_pct mae_gain_pct identical_window_share %24.17g
            export delimited using "$FINAL_RESULTS/matched_policy_comparison.csv", replace datafmt
        }
    }
}

/* Matched county/ZIP overview reproduces the Python policy comparison cohort:
   same locations with complete finite tuned/fixed-BVAR/AR3 errors in BOTH
   validation and assessment. It uses medians of local errors, never pooled RMSE.
   Later stability is retained as diagnostic evidence, not a selection filter. */
use "$FINAL_RESULTS/policy_performance.dta", clear
keep if inlist(policy_role,"core_primary","core_fixed_baseline","core_ar3_benchmark")
keep if inlist(phase,"validation","assessment")
keep geo_level geo_id outcome horizon phase policy_role rmse mae complete
if _N isid geo_level geo_id outcome horizon phase policy_role
generate str8 comparison=""
replace comparison="tuned" if policy_role=="core_primary"
replace comparison="original" if policy_role=="core_fixed_baseline"
replace comparison="ar3" if policy_role=="core_ar3_benchmark"
drop policy_role
if _N {
    reshape wide rmse mae complete, i(geo_level geo_id outcome horizon phase) j(comparison) string
    foreach name in tuned original ar3 {
        capture confirm variable rmse`name'
        if _rc generate double rmse`name'=.
        capture confirm variable mae`name'
        if _rc generate double mae`name'=.
        capture confirm variable complete`name'
        if _rc generate byte complete`name'=0
    }
    keep if completetuned==1 & completeoriginal==1 & completear3==1
    keep if !missing(rmsetuned,maetuned,rmseoriginal,maeoriginal,rmsear3,maear3)
    bysort geo_level geo_id outcome horizon: keep if _N==2
}
if _N {
    collapse (count) paired_locations=rmsetuned ///
        (median) tuned_rmse=rmsetuned tuned_mae=maetuned original_bvar_rmse=rmseoriginal ///
        original_bvar_mae=maeoriginal ar3_rmse=rmsear3 ar3_mae=maear3, by(geo_level outcome horizon phase)
    foreach name in tuned_rmse tuned_mae original_bvar_rmse original_bvar_mae ar3_rmse ar3_mae {
        format `name' %24.17g
    }
}
else {
    clear
    set obs 1
    foreach name in geo_level outcome phase {
        generate str16 `name'=""
    }
    foreach name in horizon paired_locations tuned_rmse tuned_mae original_bvar_rmse original_bvar_mae ar3_rmse ar3_mae {
        generate double `name'=.
    }
    keep if 0
}
generate str100 aggregation="Separate medians of per-location errors on a cohort matched across both periods"
export delimited using "$FINAL_RESULTS/paired_performance_overview.csv", replace datafmt
