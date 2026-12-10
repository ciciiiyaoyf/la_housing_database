version 17.0
/* Estimate each scheduled job once, natively. The following numbered scripts
   only score/summarize these estimates; they never refit or change selections. */
do "$FINAL_ROOT/stata/job_runner.do"
