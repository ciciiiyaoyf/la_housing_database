version 17.0
/* Score realized validation/later/exploratory targets after fitting. The tuned
   study freezes Python's validation-selected specifications; these scores do
   not retune or substitute models. Later finite unstable fits remain scored. */
use "$FINAL_RESULTS/all_forecasts.dta", clear
keep if inlist(phase,"validation","assessment","retrospective","exploratory")
generate str20 input_scope=input_variant
replace input_scope="core" if inlist(input_variant,"observed","current_macro")
if _N isid geo_level geo_id input_scope spec_id phase outcome horizon origin_month
save "$FINAL_RESULTS/backtest_forecasts.dta", replace
export delimited using "$FINAL_RESULTS/backtest_forecasts.csv", replace datafmt

local grouping geo_level geo_id input_scope spec_id family phase model outcome horizon study rate_mode rate_prior_mean seasonal lags window_months holdback minimum_responses q
/* A declared origin set is required for the tuning package. Inferring it from
   surviving fits would falsely call an incomplete candidate complete. */
capture confirm file "$FINAL_INPUT/expected_origins.csv"
local expected_file=(_rc==0)
if "$FINAL_CONTRACT"=="tuned_bvar_v1" & !`expected_file' error 601
if `expected_file' {
    tempfile expected
    preserve
    import delimited using "$FINAL_INPUT/expected_origins.csv", clear stringcols(_all) varnames(1)
    confirm variable scope phase origin_month
    rename scope input_scope
    isid input_scope phase origin_month
    bysort input_scope phase: generate long expected_n=_N
    keep input_scope phase origin_month expected_n
    save `expected'
    restore
    merge m:1 input_scope phase origin_month using `expected', keep(master match)
    if _N assert _merge==3
    drop _merge
}
else generate long expected_n=.

generate byte attempted=1
if _N==0 {
    keep `grouping' expected_n
    foreach name in n_forecasts n_attempted unstable_fit_count {
        generate long `name'=.
    }
    foreach name in rmse mae directional_accuracy coverage80 coverage95 width80 width95 unstable_point_share max_radius {
        generate double `name'=.
    }
    generate byte complete=.
    generate byte stable_all=.
}
else {
    collapse (count) n_forecasts=error (sum) n_attempted=attempted unstable_fit_count=unstable_point ///
        (mean) mse=squared_error mae=absolute_error directional_accuracy=correct_direction ///
        coverage80 coverage95 width80 width95 unstable_point_share=unstable_point ///
        (max) max_radius=companion_radius (first) expected_n, by(`grouping')
    generate double rmse=sqrt(mse)
    generate byte complete=n_forecasts==expected_n & n_attempted==expected_n if !missing(expected_n)
    generate byte stable_all=unstable_fit_count==0 & !missing(max_radius)
    drop mse
}
format rmse mae max_radius directional_accuracy coverage80 coverage95 width80 width95 unstable_point_share %24.17g
save "$FINAL_RESULTS/performance.dta", replace
export delimited using "$FINAL_RESULTS/performance.csv", replace datafmt
