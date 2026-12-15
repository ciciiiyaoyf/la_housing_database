# Stata reproduction of the current tuned BVARs

Use this folder to check a completed Python forecasting run in **Stata 17+ and Mata**. Start with the [forecasting walkthrough](../docs/forecasting_walkthrough.md) for the Python workflow. The default paths here point to the December 11, 2026 tuning study in `output/forecasting/bvar_tuning_2026_12_11/`. For a new run, follow [the rerun instructions](#using-a-new-python-rerun) so both programs use the same study.

**Native Stata execution is not yet verified.** No licensed Stata executable was available on the development computer. A static audit checks the input files. Establishing point agreement requires a licensed run and [reconciliation](#4-reconcile-the-actual-native-output).

## Stata and Python file map

Python selects a specification for each location, outcome and horizon using validation data. Stata reads that schedule, refits each job from monthly levels and computes its own forecasts and errors. It imports no fitted coefficients and calls no Python or R bridge. Run [run_all.do](run_all.do) once per requested scope. It calls the numbered files and their helpers in the order below.

| Stata file | Closest Python code | What Stata does |
|---|---|---|
| [run_all.do](run_all.do) | [run_tuned_forecasting.py](../run_tuned_forecasting.py) → [tuning_run.py](../src/forecasting/tuning_run.py) | Sets paths, filters and simulation draws, starts the log and records completion. The Python runner also searches the tuning grid. |
| [01_prepare_data.do](01_prepare_data.do) | [export_tuned.py](export_tuned.py) and [audit_contract.py](audit_contract.py) | Checks the exported monthly panel, geography IDs, input variants, specifications and job dates. Writes `prepared_levels.dta` and `prepared_jobs.dta`. |
| [02_estimate_models.do](02_estimate_models.do) → [job_runner.do](job_runner.do) | `evaluate_geography` and `evaluate_choices` in [tuning_run.py](../src/forecasting/tuning_run.py), `evaluate` in [tuning_finance.py](../src/forecasting/tuning_finance.py) | Applies the scheduled training windows and calls Mata. Writes `all_forecasts.csv`, `coefficients.csv`, `residual_covariance.csv` and `run_failures.csv`. |
| [bvar_engine.do](bvar_engine.do) | `prepare_design`, `fit_prepared` and `predict` in [tuning_core.py](../src/forecasting/tuning_core.py), `benchmark` in [final_core.py](../src/forecasting/final_core.py) | Mata's `final_native()` transforms levels, estimates the BVAR or benchmark and checks stability. `final_path()` recurses forward. Python's `AR3` is labeled `AR` with three lags in Stata. |
| [03_backtest_models.do](03_backtest_models.do) | `score_forecasts` in [tuning_selection.py](../src/forecasting/tuning_selection.py) and [tuning_finance.py](../src/forecasting/tuning_finance.py) | Checks scheduled historical origins and computes RMSE, MAE, completeness and stability by phase in `performance.csv`. |
| [04_compare_models.do](04_compare_models.do) → [04_compare_tuned_policies.do](04_compare_tuned_policies.do) | `summarize_policy_comparison` in [tuning_evidence.py](../src/forecasting/tuning_evidence.py) and `improvement_comparison` in [tuning_finance.py](../src/forecasting/tuning_finance.py) | Compares selected models on matched origins in `matched_policy_comparison.csv`. For the same cohort, compare `paired_performance_overview.csv` with Python's `summary/performance_overview.csv` by geography level, target, horizon and phase. Stata puts phases in rows, Python in columns. |
| [05_generate_forecasts.do](05_generate_forecasts.do) → [05_publish_tuned_policies.do](05_publish_tuned_policies.do) | `annotate_local_choices` in [tuning_evidence.py](../src/forecasting/tuning_evidence.py) and the schedule in [export_tuned.py](export_tuned.py) | Separates usable core results in `current_forecasts.csv` from `current_forecast_unavailable.csv`. `policy_current_forecasts.csv` includes comparison and M5 policies with availability flags. |

### Which steps stay in Python?

- [final_county.py](../src/forecasting/final_county.py), [final_zip.py](../src/forecasting/final_zip.py) and [recent_run.py](../src/forecasting/recent_run.py) supply the core inputs and model definitions. [recent_windows.py](../src/forecasting/recent_windows.py) sets training starts. [interpolation.py](../src/forecasting/interpolation.py) prepares the separate macro layer.
- [payment_bvar.py](../src/forecasting/payment_bvar.py), [final_m7.py](../src/forecasting/final_m7.py) and [recent_finance.py](../src/forecasting/recent_finance.py) supply finance inputs and checks. Python runs the grid and `select_validation` in the core and finance paths. Stata receives the selected core policies and benchmarks, M5 comparisons and unranked M7 jobs. It does not repeat the search or rank alternatives.
- The [Week 1](../run_forecasting.py), [standalone payment](../run_payment_forecasting.py), [recent-window](../run_recent_forecasting.py), [joint model and window review](../src/forecasting/recent_evidence.py) and [scorecard](../run_model_scorecard.py) workflows have no direct Stata script. The [December 10 workflows](#earlier-december-10-schedules) use separate schedules.

## Scope and current specifications

The [tuning configuration](../config/forecasting_tuning.json) defines the grid and dates. Python freezes the choices before assessing later forecasts or checking current availability.

| Component | Current specification |
|---|---|
| Core families | M1/M2/M3/M4/M8 forecast county home value, rent, inventory and sales, and postal ZIP home value and rent, at 3, 6 and 12 months. County M8 is LA-only. Shared controls retain their source geography. |
| Windows | Full history, rolling 60 monthly levels, or rolling 48 monthly levels. |
| Dynamics | 1, 3 or 6 lags with Minnesota prior scale 0.05, 0.20 or 0.50. |
| Mortgage rate | Levels with first own-lag prior mean 1.00 or 0.95, or monthly percentage-point changes with prior mean zero. |
| Seasonality | Optional February–December indicators with January omitted. |
| Primary selection | BVARs with complete finite validation errors and strict stability at every validation origin. Lowest RMSE wins, with MAE and deterministic rules breaking ties. |
| Benchmarks | Separately window-selected AR(3), no-change and the fixed-lag/prior BVAR comparator. |
| M5 | Separate LA County 20%-down payment system and rate-only/underlying-price controls. Primary and finite-only sensitivity policies remain distinct. |
| M6 | Python records insufficient, constant down-payment inputs. No estimation jobs or scores. |
| M7 | Short-history modeled-debt sensitivity outside the core ranking. |

Validation origins are January/April/July/October in 2022 and 2023. Assessment origins are December 2024 and March/June/September 2025. Current jobs use their actual source endpoint. The [reviewed numerical evidence](../output/forecasting/tuned_review/) uses revised historical data and a previously examined assessment period. Treat these comparisons as retrospective.

## 1. Prepare the working project and tuning run

Use the repository root, its existing virtual environment and Python 3.11+. Close the data browser and other DuckDB connections before running model or pipeline commands. Steps 1–4 below use the default December 11 paths. For a completed `rerun_*` directory, use [the matching paths below](#using-a-new-python-rerun) instead.

Git transfers source and selected numerical evidence. Provision the working inputs separately and follow the [database build/refresh guide](../docs/database_build_and_refresh.md) to rebuild or refresh the writable `database/housing.duckdb`. The live database, source archives, generated panels and full tuning run are ignored by Git.

The [exporter](export_tuned.py) reads observations and lineage from the **live DuckDB**. It checks the study's database identity, configuration, code and artifact hashes before using the frozen choices and comparison forecasts. If the database has changed, start a new [Python rerun](#using-a-new-python-rerun). Editing CSVs would break the recorded checksums.

To build the default study in an empty output directory with matching inputs, run each command in **macOS/Linux Terminal** in order.

```bash
.venv/bin/python run_tuned_forecasting.py --stage inputs
.venv/bin/python run_tuned_forecasting.py --stage county --workers 4
.venv/bin/python run_tuned_forecasting.py --stage zip --workers 4
.venv/bin/python run_tuned_forecasting.py --stage finance
.venv/bin/python run_tuned_forecasting.py --stage summarize
```

On Windows PowerShell substitute `.\.venv\Scripts\python.exe` for `.venv/bin/python`. Continue only after each command succeeds. These commands do not refresh provider downloads. Reuse a completed run when it matches the live project. County/ZIP `--resume` verifies identities before reusing work.

The exporter needs **all five stage receipts**, including finance, even for a geographic subset. It also needs per-geography manifests, selections, validation and later/current forecasts, the summary manifest and finance evidence. A clone containing only `tuned_review/` or a partial Python run cannot supply this handoff.

## 2. Export and audit

**macOS/Linux Terminal**

```bash
.venv/bin/python stata/export_tuned.py
.venv/bin/python stata/audit_contract.py
```

**Windows PowerShell**

```powershell
.\.venv\Scripts\python.exe stata/export_tuned.py
.\.venv\Scripts\python.exe stata/audit_contract.py
```

The exporter creates `stata_input/` under the study directory. The [auditor](audit_contract.py) checks its files, hashes, keys and training coverage and writes `stata_static_contract_audit.json`. Continue only after a successful audit. For an existing matching handoff, skip the export and audit it directly. To intentionally rebuild a generated handoff, `--replace` preserves the previous one under a dated name. Never export while native estimation is using the same directory.

For a first county check, use the **Stata filters in step 3** on a full handoff. Export filters (`--geo-level` and `--geo-id`) require a separate `--output-dir` under `output/`. End that path in `/stata_input` so argument 5 of `run_all.do` can point to its parent.

Observed historical inputs, the approved current macro layer and the finance panels have explicit `input_variant` identities. The nine authorized October 2025 macro estimates are validated against live DuckDB and remain separate from observed data. Historical jobs cannot use future macro anchors. No housing observations are filled. Exclusions and current unavailability remain visible.

## 3. Run native Stata

Open a licensed **Stata 17+ application** and save any work in memory. The runner uses `clear all`. In the Stata Command window, replace `YOUR_NAME` with the actual Mac account name and run the LA County check.

```stata
cd "/Users/YOUR_NAME/Downloads/la_housing_database"
do "stata/run_all.do" "`c(pwd)'" "county" "COUNTY_06037" 0
```

Reconcile the LA County results in step 4 before running every scheduled county and ZIP.

```stata
do "stata/run_all.do" "`c(pwd)'" "" "" 0
```

On Windows, set `cd` to the Windows project folder and use the same `do` commands.

| Argument | Meaning |
|---|---|
| 1 | Absolute repository root. |
| 2 | `county`, `zip`, or empty for both. |
| 3 | Exact ID such as `COUNTY_06037` or `ZIP_90001`. Empty selects all within argument 2. |
| 4 | Predictive draws. Use `0` for deterministic point reproduction. Positive values request separate BVAR simulations. |
| 5 | Project-relative study directory. Defaults to `output/forecasting/bvar_tuning_2026_12_11`. |

All generated native files go in the study's `stata_results/`. Filtered and full runs replace the same result files. Execute them sequentially. After a structural failure, inspect `execution.log` and rerun the complete requested chain before using any result.

## 4. Reconcile the actual native output

After the LA County native run, return to **macOS/Linux Terminal** and check that county.

```bash
.venv/bin/python stata/reconcile_points.py --geo-level county --geo-id COUNTY_06037
```

After an unfiltered native run, check the whole schedule.

```bash
.venv/bin/python stata/reconcile_points.py
```

On Windows substitute `.\.venv\Scripts\python.exe`. Match reconciliation filters to the native run. [reconcile_points.py](reconcile_points.py) compares `stata_results/all_forecasts.csv` with `stata_input/python_reference_forecasts.csv` and writes `stata_point_reconciliation.json`. Only the requested scope is checked. The native estimator never reads the reference forecasts.

| Exit code | Meaning |
|---|---|
| **0** | The nonempty point comparison passed. Job/outcome keys, sample counts and required metadata agree. The default numeric tolerance is `abs(native - python) <= 1e-7 * max(1, abs(python))`. Both companion radii must also give the same stability classification. |
| **1** | A mismatch or invalid input prevented reconciliation. Check the JSON report, `run_failures.csv` and `execution.log`. |
| **2** | `pending_native_stata_execution`. The point output or required tuned completion receipt is missing. |

The tuned handoff also requires `native_run_status.csv` from the completed Stata
script chain, bound to the input bundle fingerprint. A point CSV alone, including
a copy of the Python reference, does not establish native execution. Point agreement covers deterministic forecasts and shared metadata only. Review the scores separately. Coefficients, covariance matrices, simulated bands, selection decisions, publication vintages and causal claims lie outside this check.

## Using a new Python rerun

After [one_click_forecasting.py](../one_click_forecasting.py) or [scripts/rerun_tuned.py](../scripts/rerun_tuned.py) completes all five tuning stages, use the printed `output/forecasting/rerun_...` directory. The Python launchers leave the tuned export and native execution as separate steps.

Replace `rerun_EXAMPLE` everywhere with the printed folder name. Activate the project's virtual environment with `source .venv/bin/activate` on macOS/Linux or `.\.venv\Scripts\Activate.ps1` in Windows PowerShell. From the repository root, export and audit that run.

```text
python stata/export_tuned.py --config output/forecasting/rerun_EXAMPLE/config.json --run-dir output/forecasting/rerun_EXAMPLE
python stata/audit_contract.py --input-dir output/forecasting/rerun_EXAMPLE/stata_input --output output/forecasting/rerun_EXAMPLE/stata_static_contract_audit.json
```

Save any open work, then set Stata's working directory to the repository root as in step 3. Pass the **project-relative study directory** as argument 5.

```stata
do "stata/run_all.do" "`c(pwd)'" "" "" 0 "output/forecasting/rerun_EXAMPLE"
```

Back in the same terminal, reconcile the matching full run. For a county check, apply the same geography filters in both commands as in steps 3 and 4.

```text
python stata/reconcile_points.py --reference output/forecasting/rerun_EXAMPLE/stata_input/python_reference_forecasts.csv --native output/forecasting/rerun_EXAMPLE/stata_results/all_forecasts.csv --jobs output/forecasting/rerun_EXAMPLE/stata_input/forecast_jobs.csv --output output/forecasting/rerun_EXAMPLE/stata_point_reconciliation.json
```

## Contract and calculations

The [contract dictionary](tuning_contract_dictionary.csv) records handoff fields and transformations. Each input manifest binds file checksums, source identity, policies and coverage. Postal ZIPs remain strings and are not Census ZCTAs. Source vintage, retrieval timestamp, source filename, checksum and source geography remain in the exported provenance.

| Handoff file | Purpose |
|---|---|
| `data/model_panel.csv` | Raw monthly levels keyed by geography, input variant and month. |
| `data/variable_contract.csv` | Aliases and base transformations. |
| `model_specifications.csv` | Variables, lag, prior scale, window, rate representation/prior and seasonal choice. |
| `forecast_jobs.csv` | Origin, training start, phase, horizon, input variant and requested outcomes. |
| `expected_origins.csv` | Required dates by phase for checking historical completeness. |
| `selected_models.csv` | Primary core BVAR map, including currently unavailable choices. |
| `policy_selection.csv` | Separately identified comparison and finance policies. |
| `policy_job_map.csv` | Links each frozen policy to its shared native jobs without duplicating estimates. |
| `excluded_jobs.csv`, `current_unavailable.csv` | Reasons for absent fits and unavailable current policies. |
| `python_reference_forecasts.csv`, `python_reference_performance.csv` | Python point references for reconciliation and historical scores for separate review. |
| `finance_reference_verification.json` | Fresh live-input finance refits checked against the saved numerical references. |
| `run_contract.csv` | Contract version and input-bundle fingerprint copied into the native run receipt. |
| `input_manifest.json` | Coverage, scope, hashes, live-source binding and limitations. |

Housing, CPI, payment and debt use `100*diff(log(level))`. Unemployment remains in levels. Mortgage rates use levels or `m[t]-m[t-1]` in percentage points. Removing one initial month and holding back six transformed rows gives `N-7` responses for `N` raw months at every lag. Training ends at the job's origin.

The analytic posterior uses an independent-normal Minnesota coefficient prior conditional on the **full OLS residual covariance**. Dynamic prior standard deviations are `lambda/lag` for own lags and `lambda*0.5*(sigma_i/sigma_j)/lag` for cross lags. Intercept and monthly-indicator prior standard deviations are `10*sigma_i`, independent of lambda. Unemployment's first own-lag mean is one. Mortgage levels use the selected mean and mortgage changes use zero. Other means are zero. Coefficients are column-stacked in the posterior solve.

Seasonal indicators use the **response month** during training and **forecast month** during recursion. They are excluded from the dynamic companion matrix. With `K` variables and `p` lags, BVAR needs at least `max(36,1+K*p+11*seasonal+12)` responses. Constant series, training gaps, nonpositive log inputs, rank defects and invalid covariance prevent fitting. Tuned AR(3)/no-change retain the Python benchmark's minimum-response and constant-input checks.

Recursive forecasts use posterior mean coefficients. Log changes reconstruct as `origin_level*exp(cumulative_growth/100)`, without a Jensen correction. Mortgage differences reconstruct as `origin_rate+cumulative_changes`. These deterministic paths are not generally posterior means of nonlinear level distributions. Optional predictive simulations use Stata's own random-number generator and are not claimed to match NumPy draws.

## Performance and current availability

Validation, assessment and exploratory errors remain separate. Current jobs never enter historical scoring. Finite later forecasts remain in assessment even when later dynamics are unstable. Primary validation eligibility and current usability each require strict stability. A failed current fit leaves the original choice and origin in place.

The December 11 **Python** study selected **1,194 core policies** and found **1,190 usable current fits**. ZIP 91301 rent has a November 2023 gap at all three horizons, and ZIP 91767's 12-month home-value choice has unstable current dynamics. Check each new run's own counts and exclusions.

The tuned overview reports separate medians of local RMSE and MAE. It requires complete errors for the tuned BVAR, fixed BVAR and AR(3) at the same locations in both periods. Selected windows can differ. No-change and finance comparisons sit outside this overview.

## Verification tests

[test_export_tuned.py](tests/test_export_tuned.py) checks live-data binding and schedule construction. [test_tuned_contract.py](tests/test_tuned_contract.py) checks the tuned inputs, native receipt and point comparisons. [test_final_stata_contract.py](tests/test_final_stata_contract.py) covers the earlier schedules and reconciliation rules. Run the checks from the repository root.

```bash
.venv/bin/python -m pytest tests stata/tests
.venv/bin/python run_pipeline.py --stage validate
```

Windows uses `.\.venv\Scripts\python.exe`. These checks are separate from licensed native execution. Generated datasets, logs, QA and numerical reports belong under `output/`. No document-generation or rendering code belongs in tracked source.

## Earlier December 10 schedules

These Python workflows assemble their own `stata_input/`. Skip `export_tuned.py` and use the matching directory as argument 5 of `run_all.do`. Point the auditor's `--input-dir` and `--output` and the checker's `--reference`, `--native`, `--jobs` and `--output` there as in [the rerun example](#using-a-new-python-rerun).

| Study directory | Python source and scope |
|---|---|
| `output/forecasting/finalization_2026_12_10` | [run_final_forecasting.py](../run_final_forecasting.py) and [finalization.py](../src/forecasting/finalization.py) assemble fixed specifications. Legacy [04_compare_models.do](04_compare_models.do) also requires matching training starts. [05_generate_forecasts.do](05_generate_forecasts.do) keeps [operational ZIP choices](../src/forecasting/final_operational.py) separate. |
| `output/forecasting/interpolation_2026_12_10` | [run_interpolated_forecasting.py](../run_interpolated_forecasting.py) and [interpolation_run.py](../src/forecasting/interpolation_run.py) assemble current jobs from [county](../src/forecasting/interpolation_county.py) and [ZIP](../src/forecasting/interpolation_zip.py) schedules. Empty historical tables are expected. |

Stata documents [Mata QR solve](https://www.stata.com/manuals/m-5qrsolve.pdf), [Cholesky decomposition](https://www.stata.com/manuals/m-5cholesky.pdf) and [modulus/calendar arithmetic](https://www.stata.com/manuals/m-5mod.pdf).
