# Run and understand the housing forecasts

This guide follows one question through the project. **What home value does the
model predict for LA County ZIP 90001 six months ahead, and how well did it
perform on earlier forecasts?**

You can [follow a reviewed example](#5-read-one-forecast-and-its-errors) directly
on GitHub. To fit the models yourself, use the full working project and the
[one-click launcher](../one_click_forecasting.py).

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
   `one_click_forecasting.py`.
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
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**macOS or Linux Terminal**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

## 3. Check the inputs and run everything

**Windows** users can double-click [one_click_forecasting.cmd](../one_click_forecasting.cmd).
**Mac** users can open [one_click_forecasting.command](../one_click_forecasting.command)
from their checkout. Both use the project's local Python. The equivalent terminal
commands below also work when the operating system restricts double-click launchers.

| Action | Windows PowerShell | macOS or Linux Terminal |
|---|---|---|
| Preview the exact commands without opening DuckDB | `.\.venv\Scripts\python.exe one_click_forecasting.py --dry-run` | `.venv/bin/python one_click_forecasting.py --dry-run` |
| Check live inputs without fitting or writing | `.\.venv\Scripts\python.exe one_click_forecasting.py --check` | `.venv/bin/python one_click_forecasting.py --check` |
| **Run all Python forecasting** | `.\.venv\Scripts\python.exe one_click_forecasting.py` | `.venv/bin/python one_click_forecasting.py` |

Only the last row is required after setup. The input check runs automatically.
It inspects nonmissing housing coverage, macro anchors, finance inputs and
lineage. It compares the current facts with the reviewed tuning run. A different
fingerprint means the results may change, even under the same cutoff.

The full run prints each step and stops on the first failure. Allow time for
the ZIP search. The reviewed run involved over a million model fits. Keep the
terminal open. Use `--workers 2` to reduce parallel tuning work on a smaller
computer. The default is four workers.

The fixed and window comparisons use December 10, 2026 settings. Tuning defaults
to the reviewed December 11 cutoff. For example, adding `--tuned-as-of 2026-12-15`
changes only the tuning cutoff. It cannot acquire missing releases or reconstruct
what a forecaster knew on a historical date.

**Local files that change.** Validation updates the QA reports and DuckDB
quality tables. The models rebuild the separate macro table. Repeated runs
regenerate the local historical, fixed, interpolation, scorecard and window
outputs and two local Stata handoff ZIPs. Preserve earlier local results you need
before running. Tuning creates a fresh `output/forecasting/rerun_<timestamp>/`
directory. Save that path from the terminal. The launcher leaves the Git-tracked
`current/`, `recent_window_review/` and `tuned_review/` results alone.

### What each step produces

All paths in the last column are relative to `output/forecasting/` except the
QA report. Use `--dry-run` for the exact individual commands in execution order.

| Step | Python entry point | Where to look first |
|---|---|---|
| 1 | [Validate the working project](../run_pipeline.py) | `output/qa/qa_summary.csv`. Structural errors stop the run. Review warnings. |
| 2 | [Historical single-series exercises](../run_forecasting.py) | `historical/week1/selections.csv` and `accuracy.csv` |
| 3 | [Earlier LA payment comparison](../run_payment_forecasting.py) | `historical/payment/metrics.csv` compares 10% and 20% down. |
| 4 | [Fixed models and interpolation](../run_final_forecasting.py) | `finalization_2026_12_10/final_summary_table.csv` and `interpolation_2026_12_10/current_forecasts.csv`. This includes the retained 20% M5, M7, operational selection and [interpolation](../run_interpolated_forecasting.py) once. |
| 5 | [Accuracy and freshness scorecard](../run_model_scorecard.py) | `model_scorecard_2026_12_10/selected_model_accuracy.csv` scores the regenerated fixed results. The freshness audit compares the **published** choices with live inputs using the saved release calendar. |
| 6 | [Training-window comparison](../run_recent_forecasting.py) | `live_refresh_2026_12_10/summary/target_overview.csv` compares full, 60-month and 48-month windows. |
| 7 | [Matched model and window comparison](../src/forecasting/recent_evidence.py) | `live_refresh_2026_12_10/joint_review/joint_model_window_winners.csv` compares the same locations across windows. |
| 8 | [Tuning runner](../scripts/rerun_tuned.py) → [five tuning stages](../run_tuned_forecasting.py) | Open `summary/best_bvar_by_location.csv` and `summary/performance_overview.csv` in the printed `rerun_...` folder. |

The two historical exercises are separate comparisons. Their predictions never
become inputs to the fixed, recent or tuned models. To run just the tuning
study, use `python scripts/rerun_tuned.py` in the activated environment.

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
both `rerun_EXAMPLE` entries with your printed directory name. The Parquet
file contains multiple policies. Joining the exact selected candidate avoids
mistaking a benchmark or sensitivity result for the primary prediction.

```sql
SELECT b.geo_id, b.target_name, b.family, f.origin, f.horizon,
       f.target_month, round(f.predicted, 2) AS forecast_usd
FROM read_csv_auto('output/forecasting/rerun_EXAMPLE/summary/local_best_bvar.csv') b
JOIN read_parquet('output/forecasting/rerun_EXAMPLE/zip/selected_later_current_forecasts.parquet') f
  USING (geo_level, geo_id, spec_id, candidate_id, outcome, horizon)
WHERE b.geo_id = 'ZIP_90001' AND b.outcome = 'p' AND b.horizon = 6
  AND b.current_usable AND f.phase = 'current' AND f.stable
  AND f.origin = b.current_origin;
```

With the full December 11 study this returns **$587,327.04**. A new run can
produce another value or no usable forecast. Check `summary/local_best_bvar.csv`
for `current_status` and `zip/selected_later_current_failures.csv` for reasons.
For a county query use the `county/` Parquet file and a county ID such as
`COUNTY_06037`. Type `.quit` to close DuckDB.

## 6. Recover from an interruption or check Stata

- **Missing project files or database lock.** Close other clients and follow
  [workspace recovery](../scripts/README.md#repair-and-update-the-working-project).
  If the database exists but Parquet products are missing, run
  `python scripts/repair_workspace.py --apply --validate` in the activated
  environment. Review failures before retrying.
- **A full step fails.** The launcher prints the step and returns its nonzero
  exit status. Check `output/qa/qa_failures.csv` for structural QA errors.
  Partial directories can contain earlier files. Resolve the issue before
  rerunning. Do not substitute raw files or edit score CSVs.
- **Missing finance inputs.** The full launcher stops at the input check
  with exit 2. The separate `python scripts/rerun_tuned.py` can run the core
  county and ZIP study and report partial completion with exit 2. A partial
  run cannot supply the full Stata export.
- **Interrupted tuning.** If step 8 already printed a directory, run
  `python scripts/rerun_tuned.py --resume output/forecasting/rerun_EXAMPLE --workers 4`
  in the activated environment. Replace the folder name. Only verified work
  with matching code, inputs and settings is reused.
- **New observations beyond the dated studies.** Fixed M5 rejects months
  after its configured month. A new official October 2025 macro value also
  requires review of the interpolation rule. Keep those checks intact. For
  newer data compatible with the macro rule, use the separate tuned runner
  with `--as-of YYYY-MM-DD`.
- **Stata reproduction.** Use the [Stata and Python file map](../stata/README.md#stata-and-python-file-map)
  and [instructions for the new run directory](../stata/README.md#using-a-new-python-rerun).
  Stata refits Python's selected specifications from exported levels. The
  launcher does not open Stata. Native execution and point reconciliation
  still require licensed Stata 17+.
