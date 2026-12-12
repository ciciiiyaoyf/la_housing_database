version 17.0
/* Publish current forecasts only for the frozen map. A failed/unavailable job
   is never replaced silently by a different model, county series, or past date. */
use "$FINAL_RESULTS/all_forecasts.dta", clear
keep if phase=="current"
/* Operational fallbacks have separate policy context and must not overwrite
   original validation choices or duplicate their frozen-map merge keys. */
tempfile operational_candidates
preserve
keep if source_phase=="operational"
if _N isid geo_level geo_id outcome horizon spec_id
save `operational_candidates'
restore
keep if source_phase!="operational"
if _N isid geo_level geo_id outcome horizon spec_id
tempfile candidates
save `candidates'
import delimited using "$FINAL_INPUT/selected_models.csv", clear stringcols(_all) varnames(1)
capture confirm variable reason
if _rc generate str244 reason=""
rename reason selection_unavailability_reason
keep geo_level geo_id outcome horizon spec_id selection_unavailability_reason
destring horizon, replace
if "$FINAL_LEVEL"!="" keep if geo_level=="$FINAL_LEVEL"
if "$FINAL_ID"!="" keep if geo_id=="$FINAL_ID"
if _N isid geo_level geo_id outcome horizon
merge 1:1 geo_level geo_id outcome horizon spec_id using `candidates', keep(master match)
generate byte native_current_usable=_merge==3 & !missing(forecast,companion_radius)
replace native_current_usable=0 if study=="tuning" & companion_radius>=1
preserve
keep if !native_current_usable
generate str180 unavailability_reason="No successful current estimate for the frozen specification. Review run_failures.csv and the input availability/exclusion audit; no model substitution was made."
replace unavailability_reason="Current fit has unstable dynamics (spectral radius at least one); frozen validation choice retained, current projection not promoted." if _merge==3 & study=="tuning" & companion_radius>=1 & !missing(companion_radius)
replace unavailability_reason=selection_unavailability_reason if _merge==1 & selection_unavailability_reason!=""
export delimited using "$FINAL_RESULTS/current_forecast_unavailable.csv", replace datafmt
restore
keep if native_current_usable
drop _merge
generate str80 implementation_status="Stata estimate produced; independent reconciliation still required"
generate byte target_future_at_issue=monthly(target_month,"YM")>monthly(issue_month,"YM") if !missing(issue_month)
generate int origin_age_months=monthly(issue_month,"YM")-monthly(origin_month,"YM") if !missing(issue_month)
export delimited using "$FINAL_RESULTS/current_forecasts.csv", replace datafmt
if "$FINAL_CONTRACT"=="tuned_bvar_v1" do "$FINAL_ROOT/stata/05_publish_tuned_policies.do"
capture confirm file "$FINAL_INPUT/operational_selected_models.csv"
if _rc==0 {
    import delimited using "$FINAL_INPUT/operational_selected_models.csv", clear stringcols(_all) varnames(1)
    keep geo_level geo_id outcome selection_horizon spec_id march_2027_horizon fallback_applied fallback_rank operational_status
    destring selection_horizon march_2027_horizon fallback_rank, replace
    if "$FINAL_LEVEL"!="" keep if geo_level=="$FINAL_LEVEL"
    if "$FINAL_ID"!="" keep if geo_id=="$FINAL_ID"
    if _N==0 {
        generate byte native_forecast_available=.
        export delimited using "$FINAL_RESULTS/operational_current_forecasts.csv", replace
        exit
    }
    if _N isid geo_level geo_id outcome selection_horizon
    joinby geo_level geo_id outcome spec_id using `operational_candidates', unmatched(master)
    /* A single native estimate may legitimately be used by several original
       3/6/12-month selection policies; selection_horizon stays in the table. */
    keep if _merge==1 | horizon==selection_horizon | horizon==march_2027_horizon
    generate byte native_forecast_available=(_merge==3)
    generate str120 implementation_status="Separate operational policy; native point output requires independent reconciliation"
    generate byte target_future_at_issue=monthly(target_month,"YM")>monthly(issue_month,"YM") if !missing(issue_month)
    generate int origin_age_months=monthly(issue_month,"YM")-monthly(origin_month,"YM") if !missing(issue_month)
    drop _merge
    export delimited using "$FINAL_RESULTS/operational_current_forecasts.csv", replace
}
