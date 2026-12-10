version 17.0
/* Realized targets are read only for scoring after model fitting. These are
   revised-data retrospective results, not a reconstructed real-time vintage test. */
use "$FINAL_RESULTS/all_forecasts.dta", clear
keep if inlist(phase,"validation","retrospective","exploratory")
save "$FINAL_RESULTS/backtest_forecasts.dta", replace
export delimited using "$FINAL_RESULTS/backtest_forecasts.csv", replace
keep if !missing(actual,forecast)
if _N==0 {
    keep geo_level geo_id spec_id family phase model outcome horizon
    generate long n_forecasts=.
    foreach name in rmse mae directional_accuracy coverage80 coverage95 width80 width95 unstable_point_share {
        generate double `name'=.
    }
}
if _N {
    collapse (count) n_forecasts=error (mean) mse=squared_error mae=absolute_error ///
        directional_accuracy=correct_direction coverage80 coverage95 width80 width95 ///
        unstable_point_share=unstable_point, by(geo_level geo_id spec_id family phase model outcome horizon)
    generate double rmse=sqrt(mse)
    drop mse
}
save "$FINAL_RESULTS/performance.dta", replace
export delimited using "$FINAL_RESULTS/performance.csv", replace
