# Current forecasting design

The current framework reads validated observations from the live DuckDB,
compares each eligible geography and outcome on common historical origins,
and retains a separate selected specification for each 3-, 6-, and 12-month
horizon. It is a research framework with explicit data coverage and evaluation
limits. No county or ZIP is assumed eligible merely because it is registered.

Use [current results](forecasting_results.md) for the selected models and scores,
[the assumption and failure register](forecasting_assumptions_and_failures.md)
for the complete modeling contract, [finalization](forecasting_finalization.md)
for reproduction, and [Stata](../stata/README.md) for the separate native handoff.

The competitive families are M1, M2, M3, M4 and M8 where their inputs exist.
Lag 3 and prior tightness 0.20 are fixed for this iteration; they were not chosen
by searching the post-gap comparison. Validation chooses among eligible stable
BVAR, AR(3), and no-change models. Previously examined retrospective results are
reported separately and do not establish an untouched future test.

M5 retains the existing 20%-down payment/control comparison. The separate
10%-down specification remains reproducible in the focused payment experiment;
it is not a newly selected final model. M6 is discontinued, and M7 has one
hindsight-only LA raw-mortgage-debt comparison, excluded from the selection race.

Only nine missing October 2025 unemployment/CPI cells use the explicitly
approved midpoint construction. They live in a separate flagged modeling table;
original missing observations remain missing. The [interpolation guide](forecasting_interpolation.md)
explains both why it restores model fitting and why it does not demonstrate
better forecast accuracy. Housing observations are never silently filled.

This design replaces the earlier planning note. Superseded narrative and dated
results remain in Git history; current choices and limitations take precedence.
