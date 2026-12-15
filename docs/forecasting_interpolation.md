# October 2025 macro interpolation - December 10, 2026

The user authorized linear interpolation of the missing October 2025 county
unemployment and LA metro CPI values, preserving original observations. This
method is confined to those nine cells. It never fills housing prices, rents,
inventory, sales, other months or other geographies.

The [current results](forecasting_results.md) distinguish stable fitting from
forecast accuracy. The [assumptions and failure register](forecasting_assumptions_and_failures.md)
documents the full modeling contract and unresolved issues. Reviewed values and
lineage are published in the [nine-cell ledger](../output/forecasting/current/imputed_inputs.csv).

## Why interpolation was used

The original provider files and canonical DuckDB rows do not contain the
October values. The BLS shutdown explanations below describe missing October
survey inputs that were not collected retroactively. A refresh therefore did
not recover the missing observations. Other employment concepts or statewide
annual inflation cannot be substituted without changing the model's meaning.

An internal gap stops the existing complete-month VAR design even if the latest
observations extend far beyond the gap. Interpolation was authorized to restore
that design while testing the consequences against models that avoid the missing
variables. It is a constructed assumption about an unknown value, not a claim to
have recovered an official observation.

## Reproduce

Run the [full workflow](forecasting_walkthrough.md) from the project root in
the activated environment with the writable DuckDB provisioned separately.
Close other DuckDB connections first.

```text
python c_modeling/c0_one_click.py
```

The [fixed-model workflow](../c_modeling/c2_model_train.py) builds the
observed-data comparison in `output/forecasting/run_EXAMPLE/fixed/` before
[interpolation_run.py](../src/forecasting/interpolation_run.py) checks that
comparison against the live database. Replace `run_EXAMPLE` with the actual
run folder. The same run's `interpolation/` holds projections, sensitivity
comparisons and the native input schedule. A data change requires a new
complete run. The older `output/forecasting/interpolation_2026_12_10/` is an
archived example only.

Git does not transfer ignored databases, raw vintages or intermediate builds.
Follow the [build and refresh guide](database_build_and_refresh.md) to
provision the working project. The published result extract is dated evidence.

## Exact construction and provenance

For the same variable and geography, use

`October 2025 estimate = (September 2025 observed level + November 2025 observed level) / 2`.

Unemployment is interpolated in percentage-point levels. CPI is interpolated in
index levels, before the forecasting model calculates log differences. The
eight counties are Alameda, Los Angeles, Orange, Riverside, Sacramento,
San Bernardino, San Diego and Santa Clara. CPI applies to LA County and the
explicitly shared control in LA postal-ZIP models. ZIP targets remain native
ZIP observations.

The constructed unemployment percentages are Alameda 4.8, Los Angeles 5.7,
Orange 4.35, Riverside 5.85, Sacramento 5.25, San Bernardino 5.6,
San Diego 4.85 and Santa Clara 4.4. The constructed LA CPI index is 345.7575.
Exact anchors, method flags and provenance are in the published ledger; no
rounding of these stored estimates is introduced for fitting.

The new `analytics.forecast_input_imputations` table contains estimated values,
explicit imputation/interpolation flags, method version, both anchors and their
source provenance. Canonical facts, clean tables, source files and historical
deliveries remain unchanged. A dictionary and transformation log accompany the
layer. No original missing value is overwritten.

The layer rejects duplicates, invalid anchors, changes to its whitelist, modified
values or stale provenance. If an official October value becomes available,
this fixed layer refuses to run and must be retired or explicitly revised; it
never overwrites that observation. A full database rebuild can remove this
optional derived table. The forecasting workflow recreates it from validated facts.
Project validation checks the layer whenever it is present.

## What the assumption means

Interpolation assumes a smooth change between the neighboring monthly levels.
It does not model seasonality or reconstruct the actual effect of the federal
shutdown. BLS published unavailable-value markers for the October observations:
see [LAUS explanation](https://www.bls.gov/news.release/archives/laus_01072026.htm)
and [LA CPI explanation](https://www.bls.gov/regions/west/news-release/2025/consumerpriceindex_losangeles_20251218.htm).

Both anchors must be inside a model's training origin. The November value cannot
be used for an October 2025 forecast. The retrospective comparisons use today's
revised history; original publication-time vintages are not reconstructed.
These comparisons therefore do not establish what was forecastable in real time.

## Reruns, comparison and adoption

Lag 3, prior lambda 0.20, the January 2015 floor, six-month common holdback and
original five-origin validation rankings remain fixed. The original validation
and earlier retrospective origins precede the missing month, so their rankings
cannot measure the effect of imputing October 2025.

Current M3/M8 fits are reestimated with the approved layer. A currently stable,
finite original validation winner is retained; failed or unstable choices use
the next eligible model in the same frozen ranking. The comparison also retains
the complete-data fallback, so readers can assess the consequences of using
the estimated inputs. No post-gap score or future forecast value is used to
choose the ranking or the imputed value.

Paired post-gap comparisons use monthly origins beginning November 2025, and
only realized target values currently in DuckDB. With targets through October
2026 for prices/rents, three-month errors can cover November 2025-July 2026
origins; six-month errors can cover November 2025-April 2026. Those targets have
no twelve-month post-gap outcome yet. County inventory reaches November 2026,
allowing one twelve-month error from a November 2025 origin where selected.
One error is especially weak evidence. Missing pairs, unstable fits and failures
are reported explicitly. Overlapping monthly forecast errors are not independent
evidence of statistical significance.

Left-anchor and right-anchor constant fills are separate diagnostic scenarios.
Their forecast ranges measure sensitivity to the replacement assumption; they
are not confidence intervals. Point forecasts condition on the interpolated
values. Existing posterior uncertainty calculations do not automatically include
imputation uncertainty. There is no claim of proven future superiority.

## Outcome and remaining failures

In the December 10 review, all 21 affected county choices and 631 affected
ZIP choices fit stably. The full map had 90 county and 1,044 ZIP choices.
The original validation ranking is retained; no new ranking is chosen from
the interpolation comparison. The [choice table](../output/forecasting/current/current_model_choices.csv)
keeps the original model, no-fill status, interpolation flags and current outcome.

For LA County price, the restored M8 has 9.34% higher three-month RMSE and
9.77% higher six-month RMSE than its M2 fallback on the post-gap comparison.
Most affected ZIP price comparisons also favor the fallback, while the affected
rent comparisons are more favorable to the restored models. Therefore adoption
means this is the documented permitted input treatment under the existing
selection policy; it does not certify better forecasting accuracy.

The layer does not fix Alameda's June 2020 rent gap, Santa Clara's June-August
2020 rent gaps, missing non-LA CPI, missing ZIP targets, incomplete historical
validation cohorts, or the four ZIP rent-vintage warnings. Native Stata execution,
real-time vintage reconstruction, future outcome assessment and imputation-aware
forecast uncertainty remain unverified or unfinished. The
[failure register](forecasting_assumptions_and_failures.md#7-failure-register-observed-failures-exclusions-and-remaining-limits)
links exact failures instead of treating these issues as completed.

## Native Stata

The workflow provides the current job schedule, monthly levels, imputation
lineage and Python reference points in the run's `interpolation/stata_input/`.
Follow the [Stata instructions](../stata/README.md#fixed-and-interpolation-schedules)
for that schedule. Native execution and numerical reconciliation require a
licensed Stata installation and remain unverified.
