# Live-data and recent-training comparison

This comparison tests whether shorter training histories help the fixed
model families. It preserves the December 10, 2026 reviewed choices and
reports the model and window together for each target and horizon.

## Run from the provisioned working project

From the project root in the activated environment, run the
[forecasting workflow](forecasting_walkthrough.md).

```text
python c_modeling/c0_one_click.py
```

Read `recent/` inside the printed `output/forecasting/run_<timestamp>/`.
The workflow uses [forecasting_recent_windows.json](../config/forecasting_recent_windows.json)
to define the study and [recent_run.py](../src/forecasting/recent_run.py)
to fit and summarize the county, ZIP and finance models. It checks the
database identity before and after fitting. Each run has its own directory.
The archived example `output/forecasting/live_refresh_2026_12_10/` supplied
the published comparison. A fresh run uses its own inputs and outputs.

The actual writable `database/housing.duckdb` is the input source. The run checks
nonmissing facts, exact source lineage and constructed-input reconciliation.
Geography registration alone does not establish coverage. Saved forecasts,
old exports and raw archives are not substituted for live model inputs. Git
does not provision the ignored database, archives or build inputs; collaborators
need the full working project and the separate [build/refresh workflow](database_build_and_refresh.md).

## What changes and what stays fixed

Three training policies are declared before comparing their errors:

| Policy | First monthly level used at each forecast origin |
|---|---|
| `full` | Latest of January 2015 and the first nonmissing month of every required series. |
| `rolling60` | Latest of those dates and origin minus 59 months. |
| `rolling48` | Latest of those dates and origin minus 47 months. |

The rolling policies are **caps**, not promises of exactly 60 or 48 available
months. Every fit records its actual start, end, level count and response count.
The lag remains 3, Minnesota prior lambda 0.20, common holdback 6, and minimum
response count 36. These settings require at least 43 complete monthly levels.
Internal gaps are not dropped, bridged or used to restart a training window.
Positive levels use `100*diff(log(value))`; mortgage and unemployment rates stay
in percentage-point levels. Variables, transformations and source frequency
rules are unchanged by the window comparison.

| Phase | Forecast origins | Role |
|---|---|---|
| Validation | January, April, July, October 2022 and 2023: eight origins. | Choose family and training window jointly. |
| Later assessment | December 2024; March, June, September 2025: four origins. | Compare the locked choices without reranking them. |
| Current | Latest completed month jointly nonmissing for home value and the target. | Attempt the ranked policies using current inputs; report blocked fits explicitly. |

All candidates for a location, target and horizon use the same scored origin and
target dates. Horizons remain 3, 6 and 12 months. The last validation origin's
12-month target is October 2024, before the first assessment origin in December
2024; this separation prevents validation targets extending into assessment
origins. Historical training stops at its own origin. These are already-examined
revised-history comparisons, **not an untouched final test or a reconstruction
of data releases available at each historical date**.

Only complete, finite, stable validation histories in the primary target cohort
can be ranked. The exact order is RMSE, then MAE, then estimator simplicity
(`NAIVE`, `AR3`, `BVAR`), then window order (`full`, `rolling60`, `rolling48`),
then deterministic specification/estimator identifiers. Later errors never
enter that ranking. Current execution takes the first ranked candidate with an
available stable current fit; every failed attempt remains visible. A best
family can differ from the best overall estimator because benchmarks compete.

## Family and geography scope

M1 is the housing core; M2 adds mortgage rates; M3 adds unemployment; M8 adds
mortgage rates, unemployment and CPI. Rent systems include native rent in the
core. M4 contains value, inventory, sales and new listings; it has no rent
equation. M4 is the sole competitive family with a county sales equation.
M1/M2/M3/M4/M8 compete with target-only AR(3) and no-change benchmarks.

County eligibility comes from actual live data across the California reference;
M8's county CPI scope remains LA only. LA postal ZIP models predict native ZIP
value/rent with explicitly shared county controls. ZIPs remain distinct from
ZCTAs. No county housing outcome is silently substituted for a ZIP target.

M5 separately reruns the retained LA payment-20%, rate-only and transaction-price
control systems on the declared windows and dates. Its matched errors are
descriptive and do not enter core selection. M6 is reaudited but cannot be fit
while its input has only 20 repeated annual-benchmark entries, all 0.20; reducing
the window cannot create variation or satisfy the minimum sample. M7 freshly
refits the fixed LA debt/baseline pair at July/October 2025 and the latest joint
origin. Its short modeled debt history and later construction cutoff keep it a
hindsight sensitivity outside core selection.

The already-authorized nine October 2025 unemployment/CPI midpoints are rebuilt
from current DuckDB anchors, persisted separately, and checked against live
lineage. They apply only to current fits whose origin is at least November 2025.
All historical origins above precede the missing month. Housing is never filled;
original canonical observations and archived vintages remain unchanged.

## Evidence and review

Per-run outputs retain source provenance, coverage, exact fit periods, forecasts,
RMSE/MAE, stability diagnostics, failures, validation ranks and transformation
logs. Canonical fact identities are checked before and after execution.
[`recent_forecast_dictionary.csv`](../metadata/recent_forecast_dictionary.csv)
defines the fields. Compare shorter and full windows on identical locations,
targets, horizons and scored dates; report both metrics and the number of errors.
Small four-origin assessment differences are descriptive, not significance tests.
The final concise Word overview is
[`output/docx/LA_Housing_Training_Window_Comparison_2026_12_10.docx`](../output/docx/LA_Housing_Training_Window_Comparison_2026_12_10.docx). The original supporting
`summary/` tables keep available geography populations identical across the two
error periods. Later best-family and best-overall rankings are explicitly
hindsight diagnostics; they never replace validation selections. The overall
diagnostic also includes AR(3) and no change. A delayed M7 input can leave an
outcome already realized at its latest joint origin; that evidence is reported
separately rather than treated as another independent selection period.
Check `completed.json` in the run directory and review failures, validation
evidence and the comparison tables before publishing any update.

## Joint model and window report

The final report evaluates one fixed model/window pair across each common
location cohort. This differs from the earlier window-only comparison, which
could select different families for different locations within each window.
Do not attach the old blended policy errors to a single family.

The December 10 comparison matched eight counties (six for rent), 274 home-value
ZIPs and 90 rent ZIPs across the three windows, with complete validation and
later origins. Candidate pairs must have
complete finite errors across that same cohort and stable validation fits.
Rank by median validation RMSE, median MAE, estimator simplicity and window
order. Later errors do not determine this selection. Separately rank eligible,
later-stable pairs by later RMSE/MAE and label them retrospective. Both error
columns describe the exact displayed pair; a median RMSE winner need not
minimize MAE. Current fit coverage is diagnostic rather than a historical
ranking gate. No-change forecasts tie across windows, so display the window
as not applicable. The existing location-specific deployment choices are unchanged.

The [summary code](../c_modeling/c3_model_summaries.py) automatically reads
the same run's verified historical scores and writes `recent/joint_review/`.
Open `joint_model_window_winners.csv` for the ranked choices,
`joint_model_window_candidates.csv` for alternatives and
`joint_model_window_cohorts.csv` for membership. The transformation log and
manifest record the calculation and input hashes.

The [reviewed evidence](../output/forecasting/recent_window_review/) and
[publication configuration](../config/forecasting_recent_publication.json)
describe the original report. A new run writes numerical results locally.
The ignored full forecasts, native input panels, raw archives and writable
DuckDB require separate provisioning or local generation.
