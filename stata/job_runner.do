version 17.0
/* Frozen schedule only. Numerical estimation failures are recorded; structural
   invalid inputs stop. Each scheduled model_type is honored, not expanded. */
do "$FINAL_ROOT/stata/bvar_engine.do"
import delimited using "$FINAL_INPUT/data/variable_contract.csv", clear stringcols(_all) varnames(1)
capture confirm variable transform
if _rc rename transformation transform
forvalues row=1/`=_N' {
    local alias=alias[`row']
    local growth_`alias'=(transform[`row']=="logdiff100")
}
use "$FINAL_RESULTS/prepared_jobs.dta", clear
/* Keep the schedule in a native frame. Sort by panel variant so the complete
   levels file is read once per geography/variant, not once per forecast job.
   A small in-memory preserved panel is reused within each block. Seeds still
   depend only on immutable job_id, so execution order cannot change draws. */
sort geo_level geo_id input_variant job_id
local njobs=_N
local working_frame "`c(frame)'"
tempname jobframe
frame copy `working_frame' `jobframe'
local cached_geolevel ""
local cached_geo ""
local cached_variant ""
tempfile results coefs covariance failures
tempname out coef cov fail
postfile `out' str24 job_id str8 geo_level str16 geo_id str244 spec_id str32 family str16 phase str16 source_phase str8 model ///
    str20 input_variant str32 job_role str12 study str12 rate_mode ///
    str20 outcome str7 requested_train_start str7 actual_train_start str7 response_start ///
    str7 origin_month str7 target_month str7 issue_month str10 reference_target_date int horizon ///
    int lags int window_months int holdback int minimum_responses int q byte seasonal ///
    double rate_prior_mean prior_lambda origin_level actual forecast lower80 upper80 lower95 upper95 ///
    long n_raw n_train double companion_radius using `results', replace
postfile `coef' str24 job_id str8 geo_level str16 geo_id str244 spec_id str8 model ///
    str20 outcome str20 predictor int lag double coefficient using `coefs', replace
postfile `cov' str24 job_id str244 spec_id str8 model str20 equation str20 other_equation ///
    double covariance using `covariance', replace
postfile `fail' str24 job_id str8 geo_level str16 geo_id str244 spec_id str16 phase str7 origin_month ///
    str20 input_variant str32 job_role str8 model int return_code str24 failure_class str180 reason using `failures', replace
local numerical_failures=0
forvalues row=1/`njobs' {
    frame change `jobframe'
    local job=job_id[`row']
    local geolevel=geo_level[`row']
    local geo=geo_id[`row']
    local specification=spec_id[`row']
    local family=family[`row']
    local phase=phase[`row']
    local source_phase=source_phase[`row']
    local variant=input_variant[`row']
    local role=job_role[`row']
    local study=study[`row']
    local rate_mode=rate_mode[`row']
    local rate_mean=rate_prior_mean[`row']
    local seasonal=seasonal[`row']
    local holdback=holdback[`row']
    local minimum_responses=minimum_responses[`row']
    local tuned=("`study'"=="tuning")
    local origin=origin_month[`row']
    local start=train_start[`row']
    local issue=issue_month[`row']
    local reference=reference_target_date[`row']
    local origin_id=monthly("`origin'","YM")
    local start_id=monthly("`start'","YM")
    local h=horizon[`row']
    local p=lags[`row']
    local lambda=lambda[`row']
    local window=window_months[`row']
    local kind=model_type[`row']
    local names=subinstr(variables[`row'],"|"," ",.)
    local targets=subinstr(outcomes[`row'],"|"," ",.)
    local growthflags ""
    foreach v of local names {
        if "`growth_`v''"=="" {
            display as error "Structural failure: missing transformation contract for `v'."
            exit 459
        }
        local growthflags `growthflags' `growth_`v''
    }
    local target=string(`origin_id'+`h',"%tmCCYY-NN")
    frame change `working_frame'
    if "`cached_geolevel'"!="`geolevel'" | "`cached_geo'"!="`geo'" | "`cached_variant'"!="`variant'" {
        use "$FINAL_RESULTS/prepared_levels.dta", clear
        keep if geo_level=="`geolevel'" & geo_id=="`geo'" & input_variant=="`variant'"
        sort month_id
        local cached_geolevel "`geolevel'"
        local cached_geo "`geo'"
        local cached_variant "`variant'"
    }
    preserve
    foreach v of local targets {
        quietly summarize `v' if month_id==`origin_id', meanonly
        local base_`v'=r(mean)
        quietly summarize `v' if month_id==`origin_id'+`h', meanonly
        local actual_`v'=r(mean)
    }
    keep if inrange(month_id,`start_id',`origin_id')
    if `window'>0 & _N>`window' keep in `=_N-`window'+1'/l
    /* All input checks are outside capture: malformed data stop estimation.
       Missing realized future targets do not block an otherwise valid forecast. */
    if _N==0 error 2000
    local expected_start=`start_id'
    if `window'>0 local expected_start=max(`start_id',`origin_id'-`window'+1)
    assert month_id[1]==`expected_start'
    assert month_id[_N]==`origin_id'
    assert month_id==month_id[_n-1]+1 if _n>1
    foreach v of local names {
        assert !missing(`v')
        if `growth_`v'' assert `v'>0
    }
    local actual_start=string(month_id[1],"%tmCCYY-NN")
    local response_start=string(month_id[1]+1+`holdback',"%tmCCYY-NN")
    local nraw=_N
    local jobdraws=0
    if "`kind'"=="BVAR" local jobdraws=$FINAL_DRAWS
    local jobseed=20261209+real("`job'")
    set seed `jobseed'
    capture noisily mata: final_native("`names'","`growthflags'",`p',`lambda',0,`holdback',`h',"`kind'",`jobdraws',"`rate_mode'",`rate_mean',`seasonal',`minimum_responses',`tuned')
    local fit_rc=_rc
    if `fit_rc' {
        local reason "Native estimation failure; see execution.log for the Mata diagnostic. No successful result was recorded."
        local failure_class "numerical_fit_failure"
        if `fit_rc'==2001 local reason "Insufficient effective observations for the documented parameter-count/minimum-response rule."
        if `fit_rc'==506 local reason "Constant input, rank deficient design, nonpositive covariance/scale, or failed positive-definite posterior solve."
        if `fit_rc'==3300 local reason "Nonfinite forecast or posterior predictive draw. Inputs passed explicit structural checks."
        post `fail' ("`job'") ("`geolevel'") ("`geo'") ("`specification'") ("`phase'") ///
            ("`origin'") ("`variant'") ("`role'") ("`kind'") (`fit_rc') ("`failure_class'") ("`reason'")
        restore
        /* Unknown errors include syntax/program errors: do not silently continue. */
        if !inlist(`fit_rc',2001,506,3300) {
            postclose `out'
            postclose `coef'
            postclose `cov'
            postclose `fail'
            use `failures', clear
            replace failure_class="unexpected_error" if job_id=="`job'"
            export delimited using "$FINAL_RESULTS/run_failures.csv", replace
            display as error "Unrecognized error in job `job'; run stopped."
            exit `fit_rc'
        }
        local numerical_failures=`numerical_failures'+1
        continue
    }
    local k: word count `names'
    local q=cond("`kind'"=="NAIVE",0,1+`p'*`k'+11*`seasonal')
    forvalues equation=1/`k' {
        local y: word `equation' of `names'
        local requested: list y in targets
        if `requested' {
            post `out' ("`job'") ("`geolevel'") ("`geo'") ("`specification'") ("`family'") ("`phase'") ("`source_phase'") ("`kind'") ///
                ("`variant'") ("`role'") ("`study'") ("`rate_mode'") ///
                ("`y'") ("`start'") ("`actual_start'") ("`response_start'") ("`origin'") ("`target'") ("`issue'") ("`reference'") ///
                (`h') (`p') (`window') (`holdback') (`minimum_responses') (`q') (`seasonal') (`rate_mean') (`lambda') (`base_`y'') (`actual_`y'') ///
                (FINAL_result[`equation',2]) (FINAL_result[`equation',3]) (FINAL_result[`equation',4]) ///
                (FINAL_result[`equation',5]) (FINAL_result[`equation',6]) (`nraw') (FINAL_result[`equation',7]) ///
                (FINAL_result[`equation',8])
        }
        post `coef' ("`job'") ("`geolevel'") ("`geo'") ("`specification'") ("`kind'") ("`y'") ("intercept") (0) (FINAL_beta[1,`equation'])
        forvalues predictor=1/`k' {
            local x: word `predictor' of `names'
            post `cov' ("`job'") ("`specification'") ("`kind'") ("`y'") ("`x'") (FINAL_sigma[`equation',`predictor'])
        }
        if "`kind'"!="NAIVE" {
            forvalues lag=1/`p' {
                forvalues predictor=1/`k' {
                    local x: word `predictor' of `names'
                    local b_row=1+(`lag'-1)*`k'+`predictor'
                    post `coef' ("`job'") ("`geolevel'") ("`geo'") ("`specification'") ("`kind'") ///
                        ("`y'") ("`x'") (`lag') (FINAL_beta[`b_row',`equation'])
                }
            }
            if `seasonal' {
                forvalues calendar_month=2/12 {
                    local b_row=1+`p'*`k'+`calendar_month'-1
                    local month_label=string(`calendar_month',"%02.0f")
                    post `coef' ("`job'") ("`geolevel'") ("`geo'") ("`specification'") ("`kind'") ///
                        ("`y'") ("month_`month_label'") (0) (FINAL_beta[`b_row',`equation'])
                }
            }
        }
    }
    restore
}
frame drop `jobframe'
postclose `out'
postclose `coef'
postclose `cov'
postclose `fail'
use `failures', clear
export delimited using "$FINAL_RESULTS/run_failures.csv", replace
use `coefs', clear
format coefficient %24.17g
export delimited using "$FINAL_RESULTS/coefficients.csv", replace datafmt
use `covariance', clear
format covariance %24.17g
export delimited using "$FINAL_RESULTS/residual_covariance.csv", replace datafmt
use `results', clear
if _N isid job_id outcome
generate double error=forecast-actual
generate double squared_error=error^2
generate double absolute_error=abs(error)
generate byte correct_direction=sign(forecast-origin_level)==sign(actual-origin_level) if !missing(actual,forecast,origin_level)
generate byte coverage80=inrange(actual,lower80,upper80) if !missing(actual,lower80,upper80)
generate byte coverage95=inrange(actual,lower95,upper95) if !missing(actual,lower95,upper95)
generate double width80=upper80-lower80
generate double width95=upper95-lower95
generate byte unstable_point=companion_radius>=1 if !missing(companion_radius)
format origin_level actual forecast lower80 upper80 lower95 upper95 companion_radius %24.17g
save "$FINAL_RESULTS/all_forecasts.dta", replace
export delimited using "$FINAL_RESULTS/all_forecasts.csv", replace datafmt
clear
set obs 1
generate long scheduled_jobs=`njobs'
generate long numerical_failures=`numerical_failures'
generate long fitted_jobs=scheduled_jobs-numerical_failures
generate byte native_commands_finished=1
generate byte script_chain_finished=0
generate byte point_reconciliation_completed=0
generate str20 contract_version="$FINAL_CONTRACT"
generate str64 input_bundle_sha256="$FINAL_BUNDLE"
generate str80 status="Native commands finished; inspect failures and independent reconciliation"
export delimited using "$FINAL_RESULTS/native_run_status.csv", replace
