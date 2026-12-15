# Fixed county and ZIP forecasts

The fixed-model comparison uses the December 10, 2026 specification. The
[forecasting walkthrough](forecasting_walkthrough.md) explains how it fits
into a full run. The [reviewed results](forecasting_results.md),
[assumptions and failures](forecasting_assumptions_and_failures.md) and
[interpolation guide](forecasting_interpolation.md) describe the original
comparison and the nine authorized October 2025 macro estimates.

## Required working environment

Use Python 3.11+ and the project requirements in a complete working checkout.
The live writable database is `database/housing.duckdb`. Git supplies code,
configuration, tests and reviewed evidence; it does not supply DuckDB, raw
archives, restricted sources or every generated intermediate. Provision those
working inputs separately and use the normal [build/refresh workflow](database_build_and_refresh.md).
Do not use a legacy release installer or distribute a database snapshot.

New model inputs must be accepted in DuckDB before forecasting. The pipeline
never expands current coverage directly from a national raw file. Read actual
nonmissing coverage rather than assuming a registered county or ZIP is usable.

## Complete reproduction

From the project root with the project environment activated, close other
DuckDB connections and run the forecasting workflow.

```text
python c_modeling/c0_one_click.py
```

The command reads accepted inputs without downloading provider releases.
Use the printed `output/forecasting/run_<timestamp>/` directory for every
step. The [fixed-model code](../c_modeling/c2_model_train.py) applies
[forecasting_finalization.json](../config/forecasting_finalization.json)
and [forecasting_interpolation.json](../config/forecasting_interpolation.json)
in that same run.

1. Refit the ZIP and county comparisons, retained M5 specifications and
   exploratory M7 pair. Freeze choices from validation.
2. Assemble the observed-data forecasts, fallback comparisons, failure
   records and Stata inputs under `fixed/`.
3. Calculate the nine macro estimates from the live September and November
   anchors. Keep them in the separate DuckDB table
   `analytics.forecast_input_imputations` with provenance.
4. Reconcile the same run's base panels with live inputs. Refit affected
   M3/M8 systems, compare fallbacks and sensitivity assumptions and write
   `interpolation/`. The original missing values stay unchanged.
5. Build the accuracy and freshness tables under `scorecard/`. Review
   coverage, stability and excluded forecasts alongside the scores.

A full database rebuild may remove the optional derived table. The workflow
recreates it from validated live facts. A changed official October value,
invalid anchors or inconsistent provenance require review. Rerun the full
workflow after a data change so the base and interpolation results agree.

## What is estimated

Competitive families are M1, M2, M3, M4 and M8 plus AR3/no-change benchmarks.
The December 10 analysis covered eight eligible California counties and LA
postal ZIPs with actual target coverage. Each new run checks live coverage.
M3 uses unemployment. M8 uses LA metro CPI only where geographically allowed.
ZIP housing targets remain native ZIP values. Activity and unemployment controls
are explicitly shared county measurements. The exact family-variable map is in the
[assumption register](forecasting_assumptions_and_failures.md#1-what-a-model-family-means).

Lag 3, lambda 0.20, January 2015 training floor, six-month common holdback and the
five validation origins remain fixed. The three/six/twelve-month labels are
forecast horizons, not lag searches. Positive levels use monthly log changes;
rates/unemployment retain percentage-point levels. Internal gaps fail except
for the authorized nine macro cells. No ZIP target is replaced by county data.

M5 is a separate LA County comparison. The fixed design refits
`M5_payment_20pct`, a rate-only control and a rate-plus-sale-price control
from live inputs. The historical payment experiment separately evaluates
10% and 20% down in `historical/payment/`.
The two fixed-share payments have the same log growth under the common-term,
common-rate, no-PMI construction. M5 is not added to the competitive winner map.

M6 is discontinued. M7 repeats one fixed LA raw-debt-versus-core comparison at
July and October 2025 origins. Its modeled debt history uses a later construction
cutoff, so it is explicitly hindsight-only and excluded from selection. Equity
and additional financing specifications remain deferred.

## Selection, fallback and data dates

The winner map uses the five December 2020-December 2021 validation origins,
matched samples and stable own-model dynamics. Rank by RMSE with deterministic
ties. The January 2023-April 2025 assessment and post-gap comparisons do not rank
models. They remain visible even when they favor simpler alternatives.

Current execution tries the frozen ranking in order, requiring complete inputs,
finite forecasts and stability. In the December 10 review, the authorized layer
restored 21 county and 631 ZIP choices. All 90 county and 1,044 ZIP current
choices were available in that run. Its observed-data failures, exclusions,
rent gaps and source-vintage warnings remain visible.

The reviewed joint origins were October 2026. A full January 2015–October 2026
sample has 142 monthly levels and 135 regression responses. March 2027 was five
steps from October. County March rows used each target's 12-month policy.
ZIP March rows retained each three/six/twelve-month policy, producing potentially
multiple estimates for one ZIP. Check each new run's actual origins and leads.
M5 March illustrations remain research comparisons outside the winner map.

The reviewed map followed the prior validation rule. LA M8 price had higher
post-gap RMSE than its M2 fallback at both observable horizons.
Computational stability is not proof that interpolation or BVAR improves accuracy.
Read the [results comparison](forecasting_results.md) before using the projections.

## Native Stata reproduction

After the Python run, follow the [fixed and interpolation instructions](../stata/README.md#fixed-and-interpolation-schedules)
in licensed Stata 17+. Use the same run's `fixed/` or `interpolation/` folder.
Stata refits from exported monthly levels. Reconcile deterministic points
against the corresponding Python references. Native execution and interval
agreement remain unverified.

## Output locations and publication

| Relative to `output/forecasting/run_EXAMPLE/` | Role |
|---|---|
| `fixed/` | Observed-data scores, frozen rankings, failures, M5, M7, native inputs and comparison evidence. |
| `payment20/` | Inputs and results for the retained M5 comparison. |
| `interpolation/` | Macro estimates, county/ZIP projections, fallback comparisons, sensitivities and current native inputs. |
| `scorecard/` | Saved accuracy and live input coverage for the fixed study. |

The [reviewed evidence](../output/forecasting/current/) and
[December 10 report](../output/pdf/BVAR_Interpolation_2026_12_10.pdf) describe
the original research. Archived examples under `output/forecasting/` include
`finalization_2026_12_10/`, `m5_payment_revision_2026_12_10/` and
`interpolation_2026_12_10/`. New runs preserve the reviewed publication.
The workflow writes numerical evidence locally. Review provenance, failures,
QA and results before publishing any update. Keep historical presentation
artifacts in the ignored `output/archive/` tree.

Unfinished verification includes native Stata execution, a genuinely untouched
future evaluation, historical release-vintage reconstruction and forecast
uncertainty that accounts for missing-input estimation. The detailed
[assumptions/failures register](forecasting_assumptions_and_failures.md) records
all observed exclusion/error categories and links their row-level evidence.
