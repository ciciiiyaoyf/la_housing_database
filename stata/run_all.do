version 17.0
/* Native Stata implementation: execution and reconciliation are separate gates.
   Arguments: repository_root geo_level geo_id draws relative_run_directory. No filters => all jobs.
   draws defaults to 0; explicitly supply 512 for predictive simulations. */
args repository_root requested_level requested_id draws relative_run_directory
if `"`repository_root'"'=="" local repository_root `"`c(pwd)'"'
if "`draws'"=="" local draws 0
if `"`relative_run_directory'"'=="" local relative_run_directory "output/forecasting/finalization_2026_12_10"
if missing(real("`draws'")) | real("`draws'")<0 | real("`draws'")!=floor(real("`draws'")) error 198
clear all
set more off
set varabbrev off
global FINAL_ROOT `"`repository_root'"'
global FINAL_INPUT `"$FINAL_ROOT/`relative_run_directory'/stata_input"'
global FINAL_RESULTS `"$FINAL_ROOT/`relative_run_directory'/stata_results"'
global FINAL_LEVEL `"`requested_level'"'
global FINAL_ID `"`requested_id'"'
global FINAL_DRAWS `draws'
capture mkdir "$FINAL_RESULTS"
capture log close _all
log using "$FINAL_RESULTS/execution.log", text replace
about
clear
set obs 1
generate byte native_commands_finished=0
generate byte script_chain_finished=0
generate byte point_reconciliation_completed=0
generate str80 status="Run started; no completion or reconciliation established"
export delimited using "$FINAL_RESULTS/native_run_status.csv", replace
display as text "Native Stata run started. Historical input vintages are not reconstructed."
do "$FINAL_ROOT/stata/01_prepare_data.do"
do "$FINAL_ROOT/stata/02_estimate_models.do"
do "$FINAL_ROOT/stata/03_backtest_models.do"
do "$FINAL_ROOT/stata/04_compare_models.do"
do "$FINAL_ROOT/stata/05_generate_forecasts.do"
import delimited using "$FINAL_RESULTS/native_run_status.csv", clear varnames(1)
replace script_chain_finished=1
replace status="Native script chain finished; review failures and reconcile separately"
export delimited using "$FINAL_RESULTS/native_run_status.csv", replace
display as text "Scheduled Stata commands completed. Review numerical failures and run the independent point reconciliation before claiming reproduction."
log close
