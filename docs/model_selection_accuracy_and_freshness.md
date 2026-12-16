# Model choices, forecast accuracy, and data dates

This is the reading guide for the December 10, 2026 forecasting delivery.
It brings model choices, **both RMSE and MAE**, actual training periods, and
source publication schedules together. The score tables describe saved forecast
calculations; the freshness audit separately reads the live DuckDB. A later
download or audit does not change the inputs used in an earlier forecast.

## 1. Which model is best for which variable?

Here, the variable being predicted is the **forecast target**: home values,
rent, active inventory, or homes sold. A **predictor** is an input used to predict
that target, such as unemployment or mortgage rates. Model comparisons identify
the best-performing candidate under the declared evaluation rule; they do not
establish an individual predictor's causal importance.

There is no single winning family for the entire project. Look up a location,
target, and horizon together. A family defines the BVAR inputs; the estimator
defines how forecasts are calculated. The best overall estimator can be AR(3)
or the no-change benchmark even when one family is best among the BVARs.

| Where to look | What it contains |
|---|---|
| [Selected-model scorecard](../output/forecasting/current/selected_model_accuracy.csv) | All **1,134** adopted location/target/horizon choices, selected estimator and family, validation and later assessment RMSE/MAE, matched AR(3)/no-change scores, best BVAR, and actual training dates. |
| [Every candidate's scores](../output/forecasting/current/model_candidate_accuracy.csv) | **17,772** saved score rows, including alternative families, estimators, assessment phases, stability, matching groups, and eligibility flags. These are score rows, not 17,772 independent models. |
| [County selections and ZIP summary](forecasting_results.md#county-selections) | A readable county-by-target table and ZIP selection counts. Use the scorecard for an individual ZIP. |
| [Recent interpolation comparison](../output/forecasting/current/postgap_paired_accuracy.csv) | **652** affected choices: restored original model versus its complete-data fallback, with paired RMSE and MAE, sample sizes, and unavailable comparisons. |
| [Financing comparisons](../output/forecasting/current/financing_model_accuracy.csv) | **156** saved M5/M7 score rows, explicitly separated from competitive model selection. M6 was not estimated. |

In a spreadsheet, import geography identifiers as text. Filter `geo_level`,
`geography_name` or `geo_id`, `target`, and `horizon`. For example, LA County
has `geo_id=COUNTY_06037`; a postal ZIP has its own `ZIP_` identifier. Preserve
the leading zero in county FIPS and postal codes.

Use `selected_model_label` for the adopted model. `selected_model_family`
identifies a BVAR family; a benchmark has no substantive M-family of its own.
`comparison_system_family` and `comparison_parent_spec_id` show the system whose
sample supplied a matched benchmark. They do not mean AR(3) uses all that
system's predictors. `actual_variables` identifies what the estimator uses;
`cohort_variables` explains its comparison sample.

## 2. How to read RMSE and MAE

For each historical forecast, the error is the predicted level minus the
observed level. **MAE** is the mean absolute error. **RMSE** is the square root
of the mean squared error; it penalizes occasional large misses more strongly.
Lower is better for both, when the target, unit, geography, and evaluation
sample are the same.

Both measures have the target's original units: dollars of the home-value index,
dollars per month of the rent index, or numbers of homes. A home-value MAE of
$8,848 means an average absolute error of $8,848 across the evaluated historical
forecasts. It is not an 8,848% error, a prediction interval, or a promise about
the next forecast. Do not compare dollar RMSE directly with an inventory RMSE.

The frozen selection rule minimizes **validation RMSE**, subject to complete
comparable forecasts and stable own-model dynamics. Validation uses five
origins: December 2020 and March, June, September, and December 2021. MAE is
reported alongside RMSE; adding MAE does not silently change the selection rule.
The scorecard also identifies the minimum-MAE candidate so any disagreement is
visible. With only five validation origins, the ranking has substantial sampling
uncertainty.

The later assessment uses origins from January 2023 through April 2025 at
three-month intervals. Its scores describe performance after the selection
period. They do not retune the winner. These are revised-history research
backtests, not a reconstruction of every historical release vintage and not an
untouched future test.

For alternative-family comparisons, use the same `comparison_group`, phase,
target, horizon, and origins. Check `primary_outcome_cohort`,
`complete_fixed_origins`, `eligible_for_validation_selection`, and stability.
Rows with different start windows or missing forecasts are not interchangeable.
The candidate file retains finite scores from unstable fits and incomplete or
ineligible cohorts. Consult the existing diagnostics for jobs with no usable score.

### LA County example: home values

M8 BVAR is the adopted LA County home-value model at all three selection
horizons. These are the five-origin **validation** errors, rounded to dollars:

| Horizon | M8 BVAR RMSE / MAE | AR(3) RMSE / MAE | No-change RMSE / MAE |
|---|---:|---:|---:|
| 3 months | $10,794 / $8,848 | $13,323 / $9,968 | $25,483 / $24,817 |
| 6 months | $16,610 / $13,140 | $29,869 / $28,090 | $51,799 / $51,520 |
| 12 months | $29,892 / $23,172 | $43,070 / $39,939 | $88,689 / $85,257 |

M8 beats both simple benchmarks on both measures in this selection period.
That finding does not apply automatically to other targets or later periods.
LA rent selects AR(3) at all three horizons; inventory selects no change;
homes sold selects no change at 3/6 months and M4 BVAR at 12 months.

For the later January 2023–April 2025 assessment origins, LA M8 price RMSE/MAE
is $10,655/$9,157 at 3 months, $27,209/$22,846 at 6 months, and
$49,148/$41,104 at 12 months. The still more recent post-gap comparison is
separate: the M2 fallback has lower LA price RMSE than restored M8 at 3 and
6 months. Thus the adopted M8 is the frozen-validation winner, not a claim that
it wins every subsequent comparison. The paired table contains both metrics,
the evaluated origins, and pending outcomes; a missing score is not zero error.

## 3. Which dates need to accompany a forecast?

Five different dates answer different questions:

| Date or period | Meaning |
|---|---|
| Training start through forecast origin | The actual historical observations used to fit this saved forecast. |
| Latest nonmissing complete observation | The newest completed reference period available for a particular input in the audited DuckDB. This may be newer than the saved model used. |
| Source vintage and retrieval timestamp | Which source file/version was accepted and when it was retrieved. A file retrieved in December can contain October observations. A vintage label is not automatically a verified provider publication date. |
| Forecast issue date and target month | When the forecast was prepared and the month being predicted. Forecast steps are counted from the observation endpoint. |
| Next scheduled provider release | When the provider expects another publication. This is not a guarantee of successful ingestion or a commitment that the fitted model will update that day. |

The [model data-period table](../output/forecasting/current/selected_model_data_periods.csv)
provides one row per current location/target/horizon choice. The
[input-level audit](../output/forecasting/current/model_input_freshness.csv)
shows each actual input's geography, coverage, source provenance, completed
endpoint, and interpolation information. The
[source table](../output/forecasting/current/source_freshness.csv) adds release
schedules and verified provider information. Read their audit timestamp together
with the [freshness manifest](../output/forecasting/current/model_freshness_manifest.json).

All saved current forecasts end in **October 2026**. The 90 county choices
start in January 2015, giving 142 monthly level observations. For the 1,044 ZIP
choices, 867 start in January 2015 and 177 start later; the latest start is
June 2017. Their level histories range from 113 to 142 months. Three lags does
not mean only three months of history: the parameters use the full expanding
training window, with differencing and the common holdback reducing the number
of estimation-response rows.

Consequently, a saved March 2027 forecast is **five** monthly steps beyond
October 2026: November, December, January, February, and March. Its calendar
distance from the December issue date does not turn it into a three-step
forecast. Readers can assess both the data's age at issue and the forecast's
distance from the latest observation.

### The relevant input endpoints

The latest live audit reflects the source refresh completed later on December
10. Selected housing inputs and county unemployment end in October 2026; LA CPI,
Redfin county inventory/sales/new listings, and the completed PMMS monthly
mortgage-rate average reach November. Weekly PMMS now includes December 10.
The December monthly aggregate remains incomplete. Saved forecasts retain their
original October endpoints; the live canonical-data identity now differs from
the saved forecast-run audit.

Current availability for these LA families is as follows; saved fits retain
the training periods actually used before this later refresh:

| Family | Inputs and limiting period | Status |
|---|---|---|
| M1 | Price plus inventory; rent variants also need rent. Zillow price/rent ends October. | Competitive BVAR family; joint endpoint October. |
| M2 | M1 plus monthly mortgage rate; price/rent still limits the endpoint to October. | Competitive. |
| M3 | M1 plus county unemployment; price/rent and unemployment end October. | Competitive; authorized October 2025 macro gap treatment is flagged separately. |
| M4 | Price, inventory, sales, and new listings; price ends October although the three Redfin series reach November. | Competitive. |
| M5 | Core housing inputs plus payment scenario and matched controls; payment fields reach November, but price limits the joint system to October. | Retained financing experiment, outside the competitive winner map. |
| M6 | Annual HMDA down-payment measure repeated in monthly rows; underlying 2025 activity does not become new monthly information. | Discontinued, not fitted. |
| M7 | Raw ACS-implied mortgage debt has January 2022–August 2026 rows, using an older finance build. The exploratory jobs use July/October 2025 origins. | One exploratory comparison, no current production selection or forecast. |
| M8 | M1 plus rate, unemployment, and LA CPI; housing and unemployment still limit the joint system to October even though refreshed CPI reaches November. | Competitive only where the CPI geography is appropriate. |

For ZIP systems, inventory and labor inputs marked `ci`/`cu` are shared LA
County controls; they are not ZIP-level observations. M4 likewise shares county
sales/new listings. CPI remains an LA-area control. A ZIP's own housing coverage
must pass independently.

A benchmark actually uses only its target. For example, November inventory
exists, but the saved county benchmark remains on October to preserve the
parent system's comparison endpoint. The new tables distinguish this parent
constraint from the benchmark's own available data. An endpoint intersection
alone does not establish an uninterrupted training history or authorize a model
rerun.

For M5–M7, consult the separate
[financing freshness table](../output/forecasting/current/financing_data_freshness.csv).
The M7 monthly label must not conceal its annual survey basis, older mortgage
rate vintage, or limited fitted sample. Calibrated debt/equity candidates have
no nonmissing values in the relevant 56-month panel. The
[integrated refresh](housing_finance_versions.md#routine-refresh) now rebuilds
B and adds or validates a C cutoff. Refreshing data leaves the reported model
fits unchanged until a new forecasting run.

## 4. Will newer data be available soon?

The following provider schedules were checked as of **December 10, 2026**.
They are maintained in [source_release_calendar.json](../config/source_release_calendar.json),
including evidence links, uncertainty, reference periods, and eligibility rules.

| Source | Verified next release or current update | Implication |
|---|---|---|
| Zillow ZHVI/ZORI | **December 16, 2026**, for November monthly downloads. [Official calendar](https://www.zillow.com/research/calendar/) | M1/M2/M4 and housing-only benchmarks may advance after the actual files are ingested, validated, and models rerun; per-geography coverage must still be checked. |
| County unemployment (LAUS) | **December 30, 2026**, for November. County database dissemination follows the metro release. [Calendar](https://www.bls.gov/schedule/news_release/metro.htm), [FAQ](https://www.bls.gov/lau/laufaq.htm) | M3/M8 also need this update before their complete joint month can advance to November. |
| LA CPI | **November CPI was published December 10**; next scheduled publication is **January 13, 2027**, for December. [Official release](https://www.bls.gov/regions/west/news-release/consumerpriceindex_losangeles.htm) | The later completed refresh accepted November CPI. Saved forecasts retain their earlier data snapshot; this audit update does not refit them. |
| Freddie Mac PMMS | Weekly December 10 release exists; next scheduled release **December 17**. [Publication calendar](https://www.freddiemac.com/pmms/docs/PMMS_Publication_Calendar.pdf) | A weekly update can improve current-month coverage; the December monthly average remains incomplete until the month is closed. |
| Redfin county monthly metrics | Next calendar publication **January 5, 2027**. The calendar does not explicitly name its reference month. [Official methodology/calendar](https://www.redfin.com/news/data-center/methodology/) | Confirm the file's actual periods and revisions; do not infer them from the publication date. |
| ACS five-year tables | Intended **January 2027** release window for 2021–2025 estimates; exact day unannounced. [Census notice](https://www.census.gov/newsroom/press-releases/2026/statement-on-2021-2025-acs-5-year.html) | Annual update, not new monthly county measurements. |
| ACS five-year PUMS | Next exact date **TBD**, separate from the table release. [Census schedule](https://www.census.gov/programs-surveys/acs/news/data-releases/2025/release-schedule.html) | Do not apply the table release date to microdata-dependent debt constructions. |
| HMDA | Next annual release date unverified; 2025 lending activity was initially published March 31, 2026. [CFPB announcement](https://www.consumerfinance.gov/about-us/newsroom/2025-hmda-data-on-mortgage-lending-now-available/) | No monthly refresh assumption; M6 remains discontinued. |

These schedules suggest when new information may become usable; they do not
promise an endpoint. The slowest required input, incomplete months, geography
gaps, revisions, validation failures, or an unrecomputed derived variable can
prevent advancement.

## 5. How to keep this documentation current

Use the [database refresh guide](database_build_and_refresh.md) if newer
provider inputs are needed. After validation, run the
[forecasting workflow](forecasting_walkthrough.md) from the project root
in the activated environment.

```text
python c_modeling/c0_one_click.py
```

The command fits the models and builds the scorecard in the same run.
[c3_model_summaries.py](../c_modeling/c3_model_summaries.py) reconciles the
run's fixed and interpolation results with their saved scores and checks
live DuckDB coverage in a read-only transaction. Review the manifests under
`output/forecasting/run_EXAMPLE/scorecard/`, replacing `run_EXAMPLE` with
the printed run folder. The [field dictionary](../metadata/model_scorecard_dictionary.csv)
explains the columns. Review the provider calendar against official sources
when updating its issue date.

The archived example `output/forecasting/model_scorecard_2026_12_10/`
supplied the historical scorecard. The [publication configuration](../config/forecasting_publication.json)
identifies the reviewed evidence and its original paths. A new calculation
leaves that publication untouched. Review the files and checksums before
publishing any change. Git does not transfer ignored DuckDB files or source
archives.

Native Stata execution remains unverified. These reporting additions neither
resolve that limitation nor supply a new untouched future accuracy test.

### Historical verification of the initial scorecard delivery

**Resolved in the subsequent audit repair:** the completed source refresh
restored the two method rows, and the [new audit design](transformation_audit.md)
preserves history and publishes the audit with the database. The
[migration receipt](../metadata/transformation_audit_migration.json) confirms
unchanged canonical observations during that repair.

The initial scorecard checks passed 46 focused tests and database validation
with zero errors/seven warning checks. Its full local suite had 1,692 passes
and one failure because the then-in-progress source refresh had temporarily
removed the two construction-method log entries. The original
[verification record](../output/forecasting/current/scorecard_validation.json)
preserves that result and the exact failing test. It is historical evidence,
not the final verification status of the later repair.

The source-wide cleaner replacement removed the downstream
`bps_5_plus_distributed_completion_lag_v1` and
`bps_5_plus_stock_flow_pipeline_v1` entries. Harmonization subsequently restored
them before the refresh completed at 18:40:33 UTC. The four constructed proxy
series remained in DuckDB throughout the observed gap; none is an actual input
to the selected forecasting models. See the audit guide for the replacement
design and recovery workflow.
