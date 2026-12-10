version 17.0
/* CSVs must be produced from the live DuckDB by the documented Python export.
   This script never fills observations, changes geography identity, or reads
   archived raw downloads. Structural contract failures abort the run. */
import delimited using "$FINAL_INPUT/data/variable_contract.csv", clear stringcols(_all) varnames(1)
capture confirm variable transform
if _rc rename transformation transform
confirm variable alias transform
isid alias
assert inlist(transform,"logdiff100","level")
local numerical ""
forvalues row=1/`=_N' {
    local alias=alias[`row']
    assert regexm("`alias'","^[a-z][a-z0-9_]*$") & strlen("`alias'")<=20
    local numerical `numerical' `alias'
    local transform_`alias'=transform[`row']
}
import delimited using "$FINAL_INPUT/data/model_panel.csv", clear stringcols(_all) varnames(1)
confirm string variable geo_level geo_id month
assert inlist(geo_level,"zip","county")
assert regexm(geo_id,"^ZIP_[0-9][0-9][0-9][0-9][0-9]$") if geo_level=="zip"
assert regexm(geo_id,"^COUNTY_[0-9][0-9][0-9][0-9][0-9]$") if geo_level=="county"
rename month source_month
assert inlist(strlen(source_month),7,10)
generate str7 month=substr(source_month,1,7)
generate int month_id=monthly(month,"YM")
assert !missing(month_id)
format month_id %tm
isid geo_level geo_id month_id
if "$FINAL_LEVEL"!="" keep if geo_level=="$FINAL_LEVEL"
if "$FINAL_ID"!="" keep if geo_id=="$FINAL_ID"
if _N==0 error 2000
sort geo_level geo_id month_id
by geo_level geo_id: assert month_id==month_id[_n-1]+1 if _n>1
egen long panel_id=group(geo_level geo_id)
xtset panel_id month_id
local nonpositive ""
foreach v of local numerical {
    confirm variable `v'
    destring `v', replace
    recast double `v'
    if "`transform_`v''"=="logdiff100" {
        generate byte nonpositive_`v'=(`v'<=0) if !missing(`v')
        local nonpositive `nonpositive' nonpositive_`v'
        generate double t_`v'=100*(ln(`v')-ln(L.`v')) if `v'>0 & L.`v'>0
    }
    else generate double t_`v'=`v'
}
save "$FINAL_RESULTS/prepared_levels.dta", replace
preserve
collapse (count) `numerical', by(geo_level geo_id)
export delimited using "$FINAL_RESULTS/nonmissing_level_counts.csv", replace
restore
if "`nonpositive'"!="" {
    preserve
    collapse (sum) `nonpositive', by(geo_level geo_id)
    export delimited using "$FINAL_RESULTS/nonpositive_log_input_counts.csv", replace
    restore
}
tempfile specs
import delimited using "$FINAL_INPUT/model_specifications.csv", clear stringcols(_all) varnames(1)
confirm variable spec_id family variables lags lambda window_months model_type
isid spec_id
assert strlen(spec_id)<=244
destring lags lambda window_months, replace
assert inlist(model_type,"BVAR","AR","NAIVE")
assert inlist(lags,1,3,6)
assert inlist(window_months,0,60)
assert lambda>0 & !missing(lambda) if model_type=="BVAR"
save `specs'
import delimited using "$FINAL_INPUT/forecast_jobs.csv", clear stringcols(_all) varnames(1)
confirm variable job_id geo_level geo_id spec_id origin_month phase horizon train_start outcomes
isid job_id
assert regexm(job_id,"^[0-9]+$")
assert real(job_id)>0 & real(job_id)<=2147483647-20261209
destring horizon, replace
assert inrange(horizon,1,60) & horizon==floor(horizon)
assert inlist(phase,"validation","retrospective","current","exploratory")
assert !missing(monthly(substr(origin_month,1,7),"YM"),monthly(substr(train_start,1,7),"YM"))
replace origin_month=substr(origin_month,1,7)
replace train_start=substr(train_start,1,7)
assert monthly(train_start,"YM")<=monthly(origin_month,"YM")
capture confirm variable issue_month
if _rc generate str7 issue_month=""
capture confirm variable reference_target_date
if _rc generate str10 reference_target_date=""
capture confirm variable source_phase
if _rc generate str16 source_phase=""
assert inlist(source_phase,"","operational")
assert phase=="current" if source_phase=="operational"
assert missing(issue_month) | !missing(monthly(substr(issue_month,1,7),"YM"))
replace issue_month=substr(issue_month,1,7)
if "$FINAL_LEVEL"!="" keep if geo_level=="$FINAL_LEVEL"
if "$FINAL_ID"!="" keep if geo_id=="$FINAL_ID"
if _N==0 error 2000
merge m:1 spec_id using `specs', keep(master match) assert(match using) nogenerate
assert !missing(outcomes)
forvalues row=1/`=_N' {
    local names=subinstr(variables[`row'],"|"," ",.)
    local targets=subinstr(outcomes[`row'],"|"," ",.)
    local n_names: word count `names'
    assert `n_names'>0
    foreach v of local names {
        local recognized: list v in numerical
        assert `recognized'
    }
    foreach y of local targets {
        local present: list y in names
        assert `present'
    }
}
sort job_id
save "$FINAL_RESULTS/prepared_jobs.dta", replace
export delimited using "$FINAL_RESULTS/executed_job_schedule.csv", replace
display as text "Prepared levels and frozen job schedule. No tuning or selection performed."
