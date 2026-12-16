# Run and understand the housing forecasts

This guide follows one question through the project. **What home value does the
model predict for LA County ZIP 90001 six months ahead, and how well did it
perform on earlier forecasts?**

You can [follow a reviewed example](#5-read-one-forecast-and-its-errors) directly
on GitHub. To fit the models yourself, use the full working project and the
[C0 forecasting script](../c_modeling/c0_one_click.py).

## 1. Understand what gets forecast

| Where | Forecast targets | Inputs shared across locations |
|---|---|---|
| Eligible California counties | Zillow home values and rents, Redfin active inventory and homes sold | National mortgage rates. LA metro CPI is available only for LA County. |
| LA County postal ZIP codes | Zillow home values and rents | LA County activity and unemployment, national mortgage rates and LA metro CPI where the model uses them. |

The **origin** is the last training month. A **horizon** of 3, 6 or 12 means
that many monthly steps after the origin. A six-month forecast from October 2026
targets April 2027. The run date and the last complete observation can differ.

A **Bayesian vector autoregression (BVAR)** uses recent values of several series
to predict their next values together. For example, M4 uses earlier home values,
inventory, sales and new listings. A Minnesota prior shrinks the influence of
longer lags and other series, which helps limit overfitting on short histories.
The model predicts one month, feeds that prediction into the next step and
repeats to the chosen horizon. Each location gets its own fit.

| Model | Question it tests |
|---|---|
| M1 | How well do home values and inventory forecast the market? The rent version also includes rent. |
| M2 / M3 | Does adding mortgage rates (M2) or unemployment (M3) help? |
| M4 | Do sales and new listings help forecast home values and activity? There is no M4 rent equation. |
| M8 | Does combining mortgage rates, unemployment and LA-area CPI improve LA forecasts? |
| M5 / M6 / M7 | Separate LA finance studies examine hypothetical mortgage payments, down payments and modeled debt. M6 lacks sufficient variation for estimation. M7 is an exploratory comparison. These studies do not choose the core forecast. |
| AR(3) / no change | How does the BVAR compare with three lags of the target alone, or simply carrying the last level forward? |

The models read accepted observations and source lineage from DuckDB. They
screen actual monthly coverage for each fit. Only smoothed, seasonally adjusted
Zillow ZORI supplies rents. Postal ZIPs remain distinct from Census ZCTAs.
A missing ZIP housing value stays missing. The separate [macro layer](forecasting_interpolation.md)
estimates only nine October 2025 unemployment and CPI values from adjacent
months. It cannot supply a forecast made before the November anchor.

For exact variables, see the [family definitions](forecasting_assumptions_and_failures.md#1-what-a-model-family-means)
and [tuning dictionary](../metadata/tuned_forecast_dictionary.csv).

## 2. Prepare the project once

1. [Clone the repository](../README.md#1-install-the-tools-and-clone-the-project)
   or open your existing checkout. Run commands from the folder containing
   `c_modeling/` and `requirements.txt`.
2. Use Python 3.11+ and the project's `.venv`. Create the environment if missing
   and install [requirements.txt](../requirements.txt) using the appropriate
   block below. Reuse your environment if it already exists.
3. [Provision the working data](../README.md#3-get-a-local-database). Git carries
   code and reviewed results. It omits the writable `database/housing.duckdb`,
   most build products, provider archives, restricted inputs and local manifests.
   The complete run also needs the finance tables and lineage. Follow the
   [build and refresh guide](database_build_and_refresh.md) to rebuild or
   refresh locally from permitted inputs. The launcher performs no downloads.
4. Close the Data Browser, DuckDB CLI, notebooks and other database sessions.
   Do not run a refresh or a second forecast process during estimation.

**Windows PowerShell**

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

**macOS or Linux Terminal**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

When you open another terminal, repeat the activation line for your platform.

## 3. Run all forecasts

From the project root in the activated environment, run this one command.

```bash
python c_modeling/c0_one_click.py
```

[C0](../c_modeling/c0_one_click.py) prints the active stage and stops if a
required check fails. The [numbered files](../c_modeling/README.md) are
internal steps. Keep the terminal open through the ZIP search. The reviewed
study evaluated over a million fits.

1. **[C1 checks the inputs](../c_modeling/c1_prepare_inputs.py).** Read the
   nonmissing county and postal ZIP counts printed in the terminal. C1 also
   checks the October macro estimates' source months, finance inputs and
   lineage, runs structural validation and compares the live data with the
   reviewed study. Check warnings in `output/qa/qa_summary.csv`.
2. **[C2 fits and backtests the models](../c_modeling/c2_model_train.py).**
   It runs the historical exercises, fixed models, approved macro estimates,
   recent training windows and [tuning grid](../c_modeling/tuning.py). The
   historical exercises are separate comparisons. Their predictions never
   become inputs to other studies.
3. **[C3 builds the summaries](../c_modeling/c3_model_summaries.py).** It
   scores this run's choices, audits source dates and compares training
   windows on matched locations. C0 rechecks the canonical observations and
   writes `completed.json` only after all three stages succeed.

Save the printed path. A run started at 6:49 p.m. local time on December 15,
2026 gets the folder `output/forecasting/Forecast 2026-12-15 18-49/`.
When the name is taken, C0 appends ` (2)`, ` (3)`, and so on. The exact UTC
start time stays in `request.json`. Git ignores these local run folders.
Leave older folders in place because saved manifests refer to their paths.
Look for the following files **inside that folder**.

| Question | File |
|---|---|
| What settings won for each location and horizon? | `tuned/summary/best_bvar_by_location.csv` |
| How do the tuned BVARs compare with benchmarks? | `tuned/summary/performance_overview.csv` |
| What did the historical exercises show? | `historical/week1/selections.csv` and `historical/payment/metrics.csv` |
| What did the fixed models predict before and after macro estimates? | `fixed/final_summary_table.csv` and `interpolation/current_forecasts.csv` |
| How accurate and up to date are the fixed choices? | `scorecard/selected_model_accuracy.csv` and `scorecard/selected_model_data_periods.csv` |
| Which model and window worked best together? | `recent/joint_review/joint_model_window_winners.csv` |

The default fixed and recent comparisons use December 10, 2026 settings.
Tuning uses the reviewed December 11 cutoff. [C0 settings](../c_modeling/README.md#run-settings)
control the parallel workers, tuning cutoff and destination. Every launch
runs all three stages. A different cutoff cannot supply a missing release
or reconstruct a historical data vintage.

Validation updates the QA reports and database quality tables. The models
rebuild the separate macro table. Each run preserves earlier folders and
the reviewed GitHub results. See the [output guide](../output/README.md)
for the full directory layout.

## 4. Follow model selection from observations to forecasts

1. **Assemble a monthly history.** [County](../src/forecasting/final_county.py)
   and [ZIP](../src/forecasting/recent_run.py) loaders match the geography, source,
   vintage, retrieval time, filename and checksum. A window starts no earlier
   than January 2015 and may start later if an input begins later. Internal
   gaps block a fit. The ZIP count for home values can exceed the rent count.
2. **Fit candidate systems.** [The estimation code](../src/forecasting/tuning_core.py)
   models positive housing levels as monthly log changes and converts forecasts
   back to their original units. Unemployment stays in levels. The
   [tuning grid](../config/forecasting_tuning.json) compares 1, 3 and 6 lags,
   prior scales 0.05, 0.2 and 0.5, three training windows, optional monthly
   indicators and alternative mortgage-rate specifications.
3. **Backtest and choose.** At each historical origin, training stops at that
   month. For each location, target and horizon, [selection](../src/forecasting/tuning_selection.py)
   requires complete, finite validation forecasts and stable dynamics at every
   validation origin. It ranks BVARs by RMSE, then MAE and deterministic
   tie-breakers. AR(3) and no-change get their own window choices.
4. **Assess later dates.** Keep the selected settings fixed and compare errors
   at the same locations and forecast dates. RMSE gives larger misses extra
   weight. MAE is the average absolute miss. Both use the target's units and
   lower is better. The history has been revised and these later dates have
   already been examined. Treat the results as retrospective backtests.
5. **Check current usability.** Refit the selected system at its available
   endpoint. A gap or unstable fit can block the current prediction even if
   historical scores exist. Inspect `current_usable` before using a tuned result.

| Study | Validation origins | Later assessment | What varies |
|---|---|---|---|
| [Fixed](forecasting_finalization.md) | 5 quarterly origins, Dec 2020–Dec 2021 | 10 quarterly origins, Jan 2023–Apr 2025 | Family and estimator with fixed lag 3 and prior scale 0.2. Current execution can use a documented fallback. |
| [Recent windows](forecasting_recent_windows.md) | 8 quarterly origins, Jan 2022–Oct 2023 | Dec 2024 and Mar, Jun, Sep 2025 | Family, estimator and training history. |
| [Tuned](../config/forecasting_tuning.json) | Same 8 origins | Same 4 later origins | BVAR family, window and model settings. Later errors and current usability never change the historical winner. |

## 5. Read one forecast and its errors

Open the [reviewed location table](../output/forecasting/tuned_review/best_bvar_by_location.csv).
Filter `geo_id` to `ZIP_90001`, `target_name` to `Home value` and `horizon` to `6`.

- The December 11 run selected **M4**, a five-year window, three lags, prior
  scale 0.5 and monthly indicators. Its current training period ran from
  November 2021 through October 2026. `current_usable` was true.
- Across four later backtests, RMSE was about **$15,418** and MAE about
  **$11,913**. These measure past errors. The six-month forecast itself is a
  separate value for April 2027.
- The [performance overview](../output/forecasting/tuned_review/performance_overview.csv)
  reports medians across matched locations. For six-month home values in 274
  ZIPs the median RMSE was about $16,417 for tuned BVARs and $30,251 for
  AR(3). This is a group comparison. It does not describe every ZIP.

**Retrieve the point forecast from your local run.** After the launcher
finishes, start the DuckDB CLI in the project root using
`.\.venv\Scripts\duckdb.exe` or `.venv/bin/duckdb`. In the SQL below replace
both `run_EXAMPLE` entries with your printed directory name. The Parquet
file contains multiple policies. Joining the exact selected candidate avoids
mistaking a benchmark or sensitivity result for the primary prediction.

```sql
SELECT b.geo_id, b.target_name, b.family, f.origin, f.horizon,
       f.target_month, round(f.predicted, 2) AS forecast_usd
FROM read_csv_auto('output/forecasting/run_EXAMPLE/tuned/summary/local_best_bvar.csv') b
JOIN read_parquet('output/forecasting/run_EXAMPLE/tuned/zip/selected_later_current_forecasts.parquet') f
  USING (geo_level, geo_id, spec_id, candidate_id, outcome, horizon)
WHERE b.geo_id = 'ZIP_90001' AND b.outcome = 'p' AND b.horizon = 6
  AND b.current_usable AND f.phase = 'current' AND f.stable
  AND f.origin = b.current_origin;
```

With the full December 11 study this returns **$587,327.04**. A new run can
produce another value or no usable forecast. Check `tuned/summary/local_best_bvar.csv`
for `current_status` and `tuned/zip/selected_later_current_failures.csv` for reasons.
For a county query use the `tuned/county/` Parquet file and a county ID such as
`COUNTY_06037`. Type `.quit` to close DuckDB.

## 6. Recover from an interruption or check Stata

- **Database lock or missing local files.** Close all database sessions.
  Follow [workspace recovery](../scripts/README.md#repair-and-update-the-working-project).
  If C1 reports missing finance inputs or lineage, provision and validate
  the required data in DuckDB before running again.
- **Structural error.** Review the terminal message and
  `output/qa/qa_failures.csv`. Payment data extending past the fixed study
  month or a new official October 2025 macro observation require a review of
  those dated study settings. Keep the source observations intact.
- **Interrupted run.** Treat any folder without `completed.json` as incomplete.
  Fix the cause and repeat [the C0 command](#3-run-all-forecasts) with a
  fresh destination. C0 always starts at C1. It never resumes a partial fit.
- **Stata reproduction.** Use the [Stata and Python file map](../stata/README.md#stata-and-python-file-map)
  and [instructions for a completed run](../stata/README.md#using-a-new-python-rerun).
  Stata independently refits the frozen Python choices from exported levels.
  Native execution and point reconciliation require licensed Stata 17+.
