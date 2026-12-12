version 17.0
/* Every frozen policy receives an explicit current availability row. These
   diagnostic policy projections do not replace the primary selected map. */
tempfile current
use "$FINAL_RESULTS/all_forecasts.dta", clear
keep if phase=="current"
if _N isid geo_level geo_id outcome horizon spec_id
save `current'

import delimited using "$FINAL_INPUT/policy_selection.csv", clear stringcols(_all) varnames(1)
/* Never import Python errors as native performance. Only identity, role and
   previously declared availability/reasons survive this input projection. */
keep policy_id policy_role selection_policy original_spec_id geo_level geo_id outcome horizon spec_id current_available reason
rename current_available python_current_available
rename reason python_unavailability_reason
destring horizon, replace
if "$FINAL_LEVEL"!="" keep if geo_level=="$FINAL_LEVEL"
if "$FINAL_ID"!="" keep if geo_id=="$FINAL_ID"
if _N isid policy_id
joinby geo_level geo_id outcome horizon spec_id using `current', unmatched(master)
generate byte native_fit_available=_merge==3 & !missing(forecast,companion_radius)
generate byte native_stable=native_fit_available & companion_radius<1
generate byte native_primary_usable=native_fit_available & native_stable if inlist(policy_role,"core_primary","m5_primary")
generate str180 native_unavailability_reason=""
replace native_unavailability_reason="No finite native fit for the frozen current policy; inspect run_failures.csv and excluded_jobs.csv." if !native_fit_available
replace native_unavailability_reason=python_unavailability_reason if !native_fit_available & python_unavailability_reason!=""
replace native_unavailability_reason="Current fit is unstable; available as a flagged diagnostic only, not a usable primary forecast." if native_fit_available & !native_stable
generate str100 implementation_status="Frozen policy evaluated natively; independent point reconciliation still required"
drop _merge
export delimited using "$FINAL_RESULTS/policy_current_forecasts.csv", replace datafmt
