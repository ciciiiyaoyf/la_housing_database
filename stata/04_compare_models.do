version 17.0
if "$FINAL_CONTRACT"=="tuned_bvar_v1" {
    do "$FINAL_ROOT/stata/04_compare_tuned_policies.do"
    exit
}
/* Pairwise BVAR/baseline comparisons use the same geography, target, origin,
   horizon, phase and effective raw/response training starts. No winner is tuned. */
use "$FINAL_RESULTS/backtest_forecasts.dta", clear
keep if !missing(actual,forecast)
/* Write a valid zero-row output first. An absent benchmark/matched intersection
   is not evidence of equal performance and must not abort other deliverables. */
preserve
clear
set obs 1
foreach name in geo_level geo_id phase outcome spec_id benchmark_spec_id benchmark_model {
    generate str244 `name'=""
}
foreach name in horizon n_matched n_model_available n_benchmark_available rmse benchmark_rmse mae benchmark_mae directional_accuracy benchmark_directional_accuracy rmse_gain_pct mae_gain_pct identical_origin_sets {
    generate double `name'=.
}
keep if 0
export delimited using "$FINAL_RESULTS/matched_model_comparison.csv", replace
restore
if _N==0 exit
bysort geo_level geo_id spec_id phase model outcome horizon: generate long n_available=_N
tempfile benchmark
preserve
keep if inlist(model,"BVAR","AR","NAIVE")
keep geo_level geo_id phase outcome origin_month horizon actual_train_start response_start ///
    spec_id model squared_error absolute_error correct_direction actual n_available
rename spec_id benchmark_spec_id
rename model benchmark_model
rename squared_error benchmark_squared_error
rename absolute_error benchmark_absolute_error
rename correct_direction benchmark_correct_direction
rename actual benchmark_actual
rename n_available n_benchmark_available
save `benchmark'
local nbench=_N
restore
if `nbench'==0 exit
keep if model=="BVAR"
if _N==0 exit
rename n_available n_model_available
capture noisily joinby geo_level geo_id phase outcome origin_month horizon actual_train_start response_start using `benchmark'
local join_rc=_rc
if `join_rc'==2000 exit
if `join_rc' exit `join_rc'
if _N==0 exit
drop if spec_id==benchmark_spec_id & benchmark_model=="BVAR"
if _N==0 exit
assert abs(actual-benchmark_actual)<=1e-10*max(1,abs(actual))
if _N {
    collapse (count) n_matched=error (first) n_model_available n_benchmark_available ///
        (mean) model_mse=squared_error benchmark_mse=benchmark_squared_error ///
        mae=absolute_error benchmark_mae=benchmark_absolute_error ///
        directional_accuracy=correct_direction benchmark_directional_accuracy=benchmark_correct_direction, ///
        by(geo_level geo_id phase outcome horizon spec_id benchmark_spec_id benchmark_model)
    generate double rmse=sqrt(model_mse)
    generate double benchmark_rmse=sqrt(benchmark_mse)
    generate double rmse_gain_pct=100*(1-rmse/benchmark_rmse) if benchmark_rmse>0
    generate double mae_gain_pct=100*(1-mae/benchmark_mae) if benchmark_mae>0
    generate byte identical_origin_sets=n_matched==n_model_available & n_matched==n_benchmark_available
    drop model_mse benchmark_mse
}
export delimited using "$FINAL_RESULTS/matched_model_comparison.csv", replace
