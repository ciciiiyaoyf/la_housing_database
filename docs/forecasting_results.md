# Current forecasting results — December 10, 2026

For both error measures and exact input dates, use the new
[model choices, RMSE/MAE, and freshness guide](model_selection_accuracy_and_freshness.md).
It links the full selected/candidate scorecards and distinguishes saved training
periods, live completed observations, retrieval timestamps, and next releases.

The current research forecasts use the refreshed live DuckDB and the separately
flagged October 2025 unemployment/CPI interpolation. All 90 eligible county
target/horizon choices and all 1,044 eligible LA ZIP choices now produce stable
current forecasts. **This operational success does not mean BVAR outperforms
simpler models everywhere.** Performance depends on location, target, horizon
and assessment period; recent price comparisons are particularly mixed.

Read the [complete assumptions and failure register](forecasting_assumptions_and_failures.md)
before interpreting the numbers. The
[nine-page interpolation report](../output/pdf/BVAR_Interpolation_2026_12_10.pdf)
explains the gap treatment and its consequences. Reproduction commands are in
the [forecasting guide](forecasting_finalization.md); native code has its own
[`stata/` guide](../stata/README.md).

## What is current and where to find it

| Product | Scope and interpretation | Evidence |
|---|---|---|
| Current model choices | 90 county choices plus 1,044 ZIP choices; one row per geography/target/selection horizon. | [All choices](../output/forecasting/current/current_model_choices.csv) |
| Current future projections | 2,208 policy-specific rows, including standard 3/6/12-month projections and March illustrations. | [All forecasts](../output/forecasting/current/current_forecasts.csv) |
| March 2027 projections | 1,074 rows: 30 county target choices using their 12-month selection policy, plus 1,044 ZIP choices retaining each selection policy. | [March forecasts](../output/forecasting/current/march_2027_forecasts.csv) |
| Model comparison | Revised-history validation and assessment scores for the validation-selected best BVAR versus AR3/no-change. | [Every location](../output/forecasting/current/bvar_vs_baselines_by_location.csv), [summary](../output/forecasting/current/bvar_vs_baselines_summary.csv) |
| Interpolation comparison | Restored original M3/M8 versus the fixed no-imputation fallback after the gap. Includes pending comparisons. | [Every affected location](../output/forecasting/current/postgap_comparison_by_location.csv) |
| Input treatment | Exactly nine constructed October levels with original NULL status and source provenance. | [Imputed inputs](../output/forecasting/current/imputed_inputs.csv) |
| Financing comparisons | Retained M5 and the single exploratory M7; neither changes the competitive winner map. | [M5](../output/forecasting/current/m5_comparison.csv), [M7](../output/forecasting/current/m7_comparison.csv) |

These are dated reviewed results, not automatically updating GitHub forecasts.
The base observed-data run and its failures remain necessary comparison evidence;
the interpolated current choices supersede its blocked execution map. Prior
reports with May 2026 origins or archive-expanded county eligibility should not
be used as the current forecast status.

## Understanding a “selected model”

The model family defines the variables. The estimator is BVAR, AR3 or NAIVE.
AR3 uses the target's own three lagged monthly movements; NAIVE holds the latest
observed level constant. BVAR estimates a system of variables with coefficient
shrinkage. For exact family definitions, see the
[model register](forecasting_assumptions_and_failures.md#1-what-a-model-family-means).

Selection uses five fixed validation origins: December 2020 and March, June,
September and December 2021. A candidate must have all five comparable forecasts
and stable own-model dynamics. The lowest validation RMSE wins, subject to the
documented tie rules. The January 2023-April 2025 assessment and the later
post-gap comparison do not re-rank those models. A current winner must also be
estimable, finite and stable; otherwise the existing ranking supplies a fallback.

Thus “selected” means selected by that declared rule. It does not mean the
model has the smallest error in every later period. The limited validation
sample and changes in housing conditions are material limitations.

## County selections

Eight counties have accepted live core inputs. Price, inventory and homes-sold
models are selected for all eight; rent is selected for six. Alameda rent lacks
June 2020, and Santa Clara rent lacks June-August 2020. Those housing gaps were
not interpolated. The other 50 registered California counties remain excluded
for insufficient accepted core coverage.

| County | Target | 3-month policy | 6-month policy | 12-month policy |
|---|---|---|---|---|
| Alameda | Home value | M2 BVAR | M2 BVAR | M3 BVAR |
| Alameda | Inventory | M2 BVAR | NAIVE | M3 BVAR |
| Alameda | Homes sold | NAIVE | NAIVE | NAIVE |
| Los Angeles | Home value | M8 BVAR | M8 BVAR | M8 BVAR |
| Los Angeles | Rent | AR3 | AR3 | AR3 |
| Los Angeles | Inventory | NAIVE | NAIVE | NAIVE |
| Los Angeles | Homes sold | NAIVE | NAIVE | M4 BVAR |
| Orange | Home value | M2 BVAR | M2 BVAR | M2 BVAR |
| Orange | Rent | AR3 | M2 BVAR | M2 BVAR |
| Orange | Inventory | NAIVE | NAIVE | M3 BVAR |
| Orange | Homes sold | NAIVE | AR3 | M4 BVAR |
| Riverside | Home value | M4 BVAR | M4 BVAR | M3 BVAR |
| Riverside | Rent | M3 BVAR | M3 BVAR | M3 BVAR |
| Riverside | Inventory | NAIVE | NAIVE | NAIVE |
| Riverside | Homes sold | NAIVE | AR3 | M4 BVAR |
| Sacramento | Home value | M2 BVAR | M2 BVAR | M3 BVAR |
| Sacramento | Rent | M3 BVAR | M3 BVAR | M3 BVAR |
| Sacramento | Inventory | M2 BVAR | NAIVE | M3 BVAR |
| Sacramento | Homes sold | NAIVE | NAIVE | AR3 |
| San Bernardino | Home value | M2 BVAR | M2 BVAR | M2 BVAR |
| San Bernardino | Rent | M3 BVAR | M2 BVAR | M3 BVAR |
| San Bernardino | Inventory | NAIVE | NAIVE | NAIVE |
| San Bernardino | Homes sold | NAIVE | NAIVE | M4 BVAR |
| San Diego | Home value | M2 BVAR | M2 BVAR | M2 BVAR |
| San Diego | Rent | M1 BVAR | M3 BVAR | M3 BVAR |
| San Diego | Inventory | NAIVE | NAIVE | NAIVE |
| San Diego | Homes sold | NAIVE | NAIVE | AR3 |
| Santa Clara | Home value | AR3 | M2 BVAR | M3 BVAR |
| Santa Clara | Inventory | NAIVE | NAIVE | M3 BVAR |
| Santa Clara | Homes sold | NAIVE | NAIVE | M4 BVAR |

That is **48 BVAR, 33 NAIVE and nine AR3 selections**, not 90 separate counties.
Interpolation restores 21 previously blocked target/horizon choices. The other
69 choices did not require it. All current adopted choices pass the stability
rule, including restored LA M8 price. No additional M6 or M7 candidate was
introduced to achieve these counts.

## LA ZIP selections

The scope is all 477 entries in the LA-associated postal-ZIP reference. Among
them, 274 have eligible price models and 74 have eligible rent models. Each
eligible ZIP/target has three horizon-specific choices: `(274 + 74) * 3 = 1,044`.
There are no selected native calendar-month ZIP inventory or sales forecasts.
The shared county activity series are predictors only.

| Target | M1 BVAR | M2 BVAR | M3 BVAR | M4 BVAR | M8 BVAR | AR3 | NAIVE | Total choices |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Home value | 1 | 49 | 123 | 1 | 469 | 168 | 11 | 822 |
| Rent | 126 | 2 | 9 | 0 | 30 | 55 | 0 | 222 |

There are 810 BVAR, 223 AR3 and 11 NAIVE selections. The 631 affected original
M3/M8 choices are restored by the approved macro layer. The
[complete choices file](../output/forecasting/current/current_model_choices.csv)
identifies the family for each ZIP and horizon; filter a `geo_id` such as
`ZIP_90001` rather than treating the aggregate table as one statewide model.

## Did BVAR beat the simpler models at 3, 6 and 12 months?

The table counts locations where the **validation-selected best BVAR family**
has lower RMSE than **both** AR3 and NAIVE on matched forecasts. It compares a
BVAR candidate even where a simpler estimator ultimately wins. The later
assessment is revised-history evidence, not an untouched or real-time test.

| Geography and target | Validation: 3 months | Validation: 6 months | Validation: 12 months | Later assessment: 3 months | Later assessment: 6 months | Later assessment: 12 months |
|---|---:|---:|---:|---:|---:|---:|
| County home value | 7/8 | 8/8 | 8/8 | 1/8 | 1/8 | 1/8 |
| County rent | 4/6 | 5/6 | 5/6 | 4/6 | 4/6 | 1/6 |
| County inventory | 2/8 | 0/8 | 4/8 | 0/8 | 0/8 | 1/8 |
| County homes sold | 0/8 | 0/8 | 5/8 | 8/8 | 7/8 | 0/8 |
| ZIP home value | 204/274 | 216/274 | 223/274 | 71/274 | 79/274 | 10/274 |
| ZIP rent | 54/74 | 59/74 | 54/74 | 20/74 | 26/74 | 18/74 |

These results explain why a blanket statement that BVAR is better would be
misleading. It looks strong for price in the validation period, yet that
advantage does not persist against both simpler benchmarks in the later period.
Some fitted BVARs are also unstable at later assessment origins. Their finite
errors remain in the diagnostic scores, with stability counts separately
reported in the [summary evidence](../output/forecasting/current/bvar_vs_baselines_summary.csv).
They are not silently relabeled as acceptable current forecasts.

The comparison is also target-specific. County sales at three and six months
show the reverse pattern: BVAR did not beat both simpler models during validation
but often did during the later assessment. The declared framework preserves its
validation selections instead of choosing whichever historical period produces
the most favorable story.

## What changed after October 2025 interpolation?

Only eight county unemployment levels and one LA metro CPI level were filled
in a separate modeling table. Canonical gaps and raw files are unchanged. Models
were refitted with fixed lags, prior, training-start rule and validation ranking.
For a beginner, two separate questions matter:

1. **Can the intended model now be estimated?** Yes: all 21 affected county
   choices and 631 affected ZIP choices now fit stably.
2. **Does it forecast more accurately than a model that avoids the missing
   variables?** Sometimes. The post-gap evidence below often favors the
   no-imputation fallback for price.

For LA County price, the original selected M8 includes price, inventory, mortgage
rate, unemployment and LA CPI. Its no-imputation fallback M2 contains price,
inventory and mortgage rate. In the recent matched assessment:

| Horizon | Paired errors | M8 RMSE | M2 RMSE | M8 error relative to M2 |
|---|---:|---:|---:|---:|
| 3 months | 9 | $5,066.44 | $4,633.75 | 9.34% higher |
| 6 months | 6 | $14,352.08 | $13,074.82 | 9.77% higher |
| 12 months | 0 | Pending | Pending | No realized post-gap price target yet |

M8 remains active under the unchanged validation/current-stability policy. It
was **not** selected because it won this recent comparison. The M2 alternative
is kept visible for that reason. Across affected county choices, the restored
original model has lower RMSE in four of 12 scored cells; four inventory cells
have only one realized 12-month error each.

| ZIP target | Horizon | ZIP comparisons | Restored original beats fallback | Median RMSE gain |
|---|---:|---:|---:|---:|
| Home value | 3 months | 202 | 50/202 | -4.46% |
| Home value | 6 months | 169 | 45/169 | -6.98% |
| Rent | 3 months | 13 | 9/13 | +3.04% |
| Rent | 6 months | 15 | 11/15 | +1.92% |

Positive gain means lower error than the fallback; negative gain means higher
error. These counts cover affected original M3/M8 choices with paired evidence,
not every ZIP or every model. The 232 affected 12-month ZIP choices are still
waiting for realized targets. The post-gap comparator is today's feasible
unimputed model held fixed across past origins, not an origin-by-origin historical
fallback selection. See the [comparison ledger](../output/forecasting/current/postgap_comparison_by_location.csv).

The sensitivity check substitutes September alone or November alone for the
missing month as diagnostics. LA's March price forecast varies by only $13.58
across those alternatives and the adopted midpoint. Small sensitivity to a
replacement value is compatible with poor overall forecast accuracy; this
range is not a confidence interval. Full county and ZIP ranges are in the
[county](../output/forecasting/current/county_anchor_sensitivity.csv) and
[ZIP](../output/forecasting/current/zip_anchor_sensitivity.csv) sensitivity files.

## Data dates and March 2027 forecasts

The issue date is December 10, 2026. Current selected county/ZIP projections
start from **October 2026**, the latest usable joint endpoint of these systems.
A complete current sample starts January 2015, providing 142 monthly levels
and 135 regression responses. The exact dates are recorded per forecast rather
than inferred from the issue date. The standard forecast targets are January
2027 (three steps), April 2027 (six) and October 2027 (twelve).

March 2027 is **five monthly steps after October 2026**, even though it is
three calendar months after December. For LA County home value, the March
illustration using the 12-month selection policy is approximately **$881,134
from M8**, versus **$879,228 from M2**. These are projections of the ZHVI dollar
level, not an individual property's appraised value or an observed outcome.

County March rows use each target's 12-month selected model. ZIP March rows
retain the models selected under each 3/6/12-month policy, so one ZIP can have
several March estimates. The `selection_horizon` describes how the model was
selected; `horizon=5` describes the actual March forecast distance. This is
documented to prevent counting those rows as independent observations.

## Financing results and unfinished work

M5's current retained 20%-down payment specification is stable and uses the
January 2015-October 2026 sample. It improves price RMSE over its rate-only
control in validation by about 9.43%, 11.49% and 3.91% at 3/6/12 months. In the
later assessment its price RMSE is instead about 3.74%, 5.24% and 6.72% higher.
It remains a documented comparison rather than a winner-map addition. Its
10%-down predecessor was estimated separately; the current retained rerun does
not claim a fresh 10% fit. Both scenarios have identical log growth under the
fixed-term/no-PMI assumptions explained in the
[finance register](forecasting_assumptions_and_failures.md#6-financing-variables-what-did-not-work-and-what-was-retained).

M6 remains discontinued. M7 completed one fixed raw-debt comparison with only
two origins per scored cell. The debt alternative has higher price RMSE at all
three horizons (about 3.99%, 12.45% and 7.24% higher). Sales results are mixed.
The scenario's later construction cutoff and modeled nature preclude treating
these as real-time evidence of a useful independent debt predictor. M7 is
excluded from the selected map; equity remains deferred.

Unresolved work includes the documented geography/source gaps, four ZIP
rent-vintage warnings, an untouched future evaluation, origin-specific release
vintages, imputation-aware forecast uncertainty, and native Stata execution.
The [failure register](forecasting_assumptions_and_failures.md#7-failure-register-observed-failures-exclusions-and-remaining-limits)
links every recorded failed attempt and successful-but-unstable diagnostic,
and distinguishes these from deferred work. Software validation and input
preservation checks are reported in [QA evidence](../output/forecasting/current/qa_results.json);
passing them does not establish future forecast reliability.

The [publication verification](../output/forecasting/current/publication_validation.json)
records the later complete test suite, database validation, and repaired native
selection-map audit performed before this GitHub update. It is separate from
the original calculation-delivery QA and does not claim native Stata execution.
