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

Use the full provisioned project and its writable live DuckDB. First create
the observed-data baseline with `python run_final_forecasting.py --stage all`;
that full command also invokes this extension. To repeat only this extension
after the baseline exists and matches live inputs:

```powershell
.\.venv\Scripts\python.exe run_interpolated_forecasting.py --stage all
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe run_pipeline.py --stage validate
```

The independent stages are `inputs`, `county`, `zip`, `assemble`, `summarize`, and
`package`. Results go to `output/forecasting/interpolation_2026_12_10/`, separately
from the original December 10 results. The base comparison must match current
live inputs; if a source refresh changes those inputs, rerun the base forecasting
comparison first. The finalization CLI also exposes `--stage interpolation`.
The dated experiment deliberately uses the default base comparison directory.
A custom base `--output` with finalization `--stage all` is rejected before work,
so the interpolation step cannot silently read a different baseline. A custom
destination for the interpolation-only command is supported.
The `summarize` stage exports numeric comparison and forecast tables. Document
generation is not part of the pipeline.

Git does not transfer ignored databases, raw vintages or every generated experiment.
The reviewed current result extract is a deliberate publication exception;
it is not the estimation source or a replacement for the working database.
Collaborators need the full working project and actual writable DuckDB separately
provisioned, using the existing rebuild/refresh workflow. No database snapshot
or legacy release installer is part of this delivery.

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
optional derived table; the `inputs` stage recreates it from validated live facts.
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

All 21 affected county target/horizon choices and 631 affected ZIP choices
now fit stably. The complete current map has 90 county and 1,044 ZIP choices.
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

The package supplies native estimation code, adopted current job schedules,
explicit monthly levels, imputation lineage and Python reference points. It
does not supply fitted Python coefficients as Stata results. Use:

```stata
do "stata/run_all.do" "FULL_PROJECT_ROOT" "" "" "0" "output/forecasting/interpolation_2026_12_10"
```

No local licensed Stata installation is available. Native execution and numerical
reconciliation remain unverified. A static CSV contract check is not a Stata run.
