# Stata reproduction of the current tuned BVARs

Use this folder to check a completed Python run in **Stata 17+ and Mata**.
Start with the [forecasting walkthrough](../docs/forecasting_walkthrough.md).
The [file map](#stata-and-python-file-map) explains the code. The
[reproduction steps](#using-a-new-python-rerun) use one run directory throughout.

**Native Stata execution is not yet verified.** No licensed Stata executable was available on the development computer. A static audit checks the input files. Establishing point agreement requires a licensed run and [reconciliation](#4-reconcile-the-actual-native-output).

## Stata and Python file map

Python selects a specification for each location, outcome and horizon using validation data. Stata reads that schedule, refits each job from monthly levels and computes its own forecasts and errors. It imports no fitted coefficients and calls no Python or R bridge. Run [run_all.do](run_all.do) once per requested scope. It calls the numbered files and their helpers in the order below.

| Stata file | Closest Python code | What Stata does |
|---|---|---|
| [run_all.do](run_all.do) | [c0_one_click.py](../c_modeling/c0_one_click.py) → [tuning.py](../c_modeling/tuning.py) → [tuning_run.py](../src/forecasting/tuning_run.py) | Sets paths, filters and simulation draws, starts the log and records completion. Python also searches the tuning grid. |
| [01_prepare_data.do](01_prepare_data.do) | [export_tuned.py](export_tuned.py) and [audit_contract.py](audit_contract.py) | Checks the exported monthly panel, geography IDs, input variants, specifications and job dates. Writes `prepared_levels.dta` and `prepared_jobs.dta`. |
| [02_estimate_models.do](02_estimate_models.do) → [job_runner.do](job_runner.do) | `evaluate_geography` and `evaluate_choices` in [tuning_run.py](../src/forecasting/tuning_run.py), `evaluate` in [tuning_finance.py](../src/forecasting/tuning_finance.py) | Applies the scheduled training windows and calls Mata. Writes `all_forecasts.csv`, `coefficients.csv`, `residual_covariance.csv` and `run_failures.csv`. |
| [bvar_engine.do](bvar_engine.do) | `prepare_design`, `fit_prepared` and `predict` in [tuning_core.py](../src/forecasting/tuning_core.py), `benchmark` in [final_core.py](../src/forecasting/final_core.py) | Mata's `final_native()` transforms levels, estimates the BVAR or benchmark and checks stability. `final_path()` recurses forward. Python's `AR3` is labeled `AR` with three lags in Stata. |
| [03_backtest_models.do](03_backtest_models.do) | `score_forecasts` in [tuning_selection.py](../src/forecasting/tuning_selection.py) and [tuning_finance.py](../src/forecasting/tuning_finance.py) | Checks scheduled historical origins and computes RMSE, MAE, completeness and stability by phase in `performance.csv`. |
| [04_compare_models.do](04_compare_models.do) → [04_compare_tuned_policies.do](04_compare_tuned_policies.do) | `summarize_policy_comparison` in [tuning_evidence.py](../src/forecasting/tuning_evidence.py) and `improvement_comparison` in [tuning_finance.py](../src/forecasting/tuning_finance.py) | Compares selected models on matched origins in `matched_policy_comparison.csv`. For the same cohort, compare `paired_performance_overview.csv` with Python's `summary/performance_overview.csv` by geography level, target, horizon and phase. Stata puts phases in rows, Python in columns. |
| [05_generate_forecasts.do](05_generate_forecasts.do) → [05_publish_tuned_policies.do](05_publish_tuned_policies.do) | `annotate_local_choices` in [tuning_evidence.py](../src/forecasting/tuning_evidence.py) and the schedule in [export_tuned.py](export_tuned.py) | Separates usable core results in `current_forecasts.csv` from `current_forecast_unavailable.csv`. `policy_current_forecasts.csv` includes comparison and M5 policies with availability flags. |

### Which steps stay in Python?

- [c1_prepare_inputs.py](../c_modeling/c1_prepare_inputs.py) checks the working inputs. [final_county.py](../src/forecasting/final_county.py), [final_zip.py](../src/forecasting/final_zip.py) and [recent_run.py](../src/forecasting/recent_run.py) supply the core inputs and model definitions. [recent_windows.py](../src/forecasting/recent_windows.py) sets training starts. [interpolation.py](../src/forecasting/interpolation.py) prepares the separate macro layer.
- [payment_bvar.py](../src/forecasting/payment_bvar.py), [final_m7.py](../src/forecasting/final_m7.py) and [recent_finance.py](../src/forecasting/recent_finance.py) supply finance inputs and checks. Python runs the grid and `select_validation` in the core and finance paths. Stata receives the selected core policies and benchmarks, M5 comparisons and unranked M7 jobs. It does not repeat the search or rank alternatives.
- The [Week 1](../src/forecasting/week1.py) exercises, historical payment experiment, [recent-window comparison](../docs/forecasting_recent_windows.md) and [scorecard and window summaries](../c_modeling/c3_model_summaries.py) have no direct Stata script. [c2_model_train.py](../c_modeling/c2_model_train.py) also prepares [fixed and interpolation schedules](#fixed-and-interpolation-schedules) separately from tuning.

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

## Using a new Python rerun

### 1. Identify the study

From the repository root in the activated Python 3.11+ project environment,
close other DuckDB connections and run the forecast workflow once. If it
already finished, use the run directory it printed.

```text
python c_modeling/c0_one_click.py
```

Check `completed.json` in the printed folder. Replace `run_EXAMPLE` throughout
with the printed name, such as `Forecast 2026-12-15 18-49`. Keep the quotes
around paths that contain spaces.
For the tuned study, every path below uses **the same run's `tuned/` directory**.
The [exporter](export_tuned.py) checks all five tuning receipts, including
finance, the saved selections, per-geography manifests, comparison forecasts
and summary hashes. It reads monthly levels and provenance from the live
`database/housing.duckdb`. The live facts and forecasting source fingerprint
must match the completed study. Use a fresh C0 run if either changed.
Older study receipts remain evidence for their original code version.

Git supplies code and selected evidence. Provision the [working database and
required inputs](../docs/database_build_and_refresh.md) separately. The
reviewed CSVs alone cannot supply a complete Stata handoff.

### 2. Export and audit the tuned inputs

The following utilities prepare and check the Stata files after the Python
forecasts finish. Run them from the repository root.

```text
python stata/export_tuned.py --config "output/forecasting/run_EXAMPLE/tuned/config.json" --run-dir "output/forecasting/run_EXAMPLE/tuned"
python stata/audit_contract.py --input-dir "output/forecasting/run_EXAMPLE/tuned/stata_input" --output "output/forecasting/run_EXAMPLE/tuned/stata_static_contract_audit.json"
```

The [auditor](audit_contract.py) checks file hashes, keys and training coverage.
Continue only after a successful audit. For an existing matching handoff,
skip export and audit it directly. An intentional export with `--replace`
preserves the previous handoff under a dated name. Never export while Stata
uses the directory.

The `input_variant` column distinguishes observed history, the current macro
layer and the finance panels. Only the current macro variant may use the nine
approved October 2025 estimates. Housing observations remain unchanged.

### 3. Run native Stata

Save any open work because [run_all.do](run_all.do) uses `clear all`.
In the licensed Stata Command window, set `cd` to your absolute project path.
For a first check, select LA County. Pass the study path as argument 5
because omitting it selects the archived December 11 study.

```stata
cd "FULL_PROJECT_ROOT"
do "stata/run_all.do" "`c(pwd)'" "county" "COUNTY_06037" 0 "output/forecasting/run_EXAMPLE/tuned"
```

Reconcile the county results in step 4 before running the complete schedule.

```stata
do "stata/run_all.do" "`c(pwd)'" "" "" 0 "output/forecasting/run_EXAMPLE/tuned"
```

| Argument | Meaning |
|---|---|
| 1 | Absolute project root, here taken from Stata's working directory. |
| 2 | `county`, `zip`, or empty for both. |
| 3 | Exact ID such as `COUNTY_06037` or `ZIP_90001`. Empty selects every location within argument 2. |
| 4 | Use `0` for deterministic points. Positive draw counts request separate BVAR simulations. |
| 5 | Project-relative directory containing `stata_input/`. |

Filtered and full runs replace the same `stata_results/` files. Run them
sequentially. After a structural failure, inspect `execution.log` and rerun
the complete requested chain before using any result.

### 4. Reconcile the actual native output

Back in the activated project environment, run this check for LA County.

```text
python stata/reconcile_points.py --reference "output/forecasting/run_EXAMPLE/tuned/stata_input/python_reference_forecasts.csv" --native "output/forecasting/run_EXAMPLE/tuned/stata_results/all_forecasts.csv" --jobs "output/forecasting/run_EXAMPLE/tuned/stata_input/forecast_jobs.csv" --output "output/forecasting/run_EXAMPLE/tuned/stata_point_reconciliation.json" --geo-level county --geo-id COUNTY_06037
```

After the unfiltered Stata run, check the full schedule.

```text
python stata/reconcile_points.py --reference "output/forecasting/run_EXAMPLE/tuned/stata_input/python_reference_forecasts.csv" --native "output/forecasting/run_EXAMPLE/tuned/stata_results/all_forecasts.csv" --jobs "output/forecasting/run_EXAMPLE/tuned/stata_input/forecast_jobs.csv" --output "output/forecasting/run_EXAMPLE/tuned/stata_point_reconciliation.json"
```

[reconcile_points.py](reconcile_points.py) checks only the requested scope.
The native estimator never reads the Python reference forecasts.

| Exit code | Meaning |
|---|---|
| **0** | The nonempty point comparison passed. Job/outcome keys, sample counts and required metadata agree. The default numeric tolerance is `abs(native - python) <= 1e-7 * max(1, abs(python))`. Both companion radii must also give the same stability classification. |
| **1** | A mismatch or invalid input prevented reconciliation. Check the JSON report, `run_failures.csv` and `execution.log`. |
| **2** | `pending_native_stata_execution`. The point output or required tuned completion receipt is missing. |

The tuned handoff also requires `native_run_status.csv` from the completed Stata
script chain, bound to the input bundle fingerprint. A point CSV alone, including
a copy of the Python reference, does not establish native execution. Point agreement covers deterministic forecasts and shared metadata only. Review the scores separately. Coefficients, covariance matrices, simulated bands, selection decisions, publication vintages and causal claims lie outside this check.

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

[test_export_tuned.py](tests/test_export_tuned.py) checks live-data binding and schedule construction. [test_tuned_contract.py](tests/test_tuned_contract.py) checks tuned inputs, the native receipt and point comparisons. [test_final_stata_contract.py](tests/test_final_stata_contract.py) covers the fixed and interpolation schedules. These Python tests cannot verify licensed Stata execution.

## Fixed and interpolation schedules

The `run_fixed` function in [c2_model_train.py](../c_modeling/c2_model_train.py)
assembles and audits separate `stata_input/` folders for these studies.
The `BVAR_Stata_Delivery_*.zip` and `BVAR_Interpolation_Delivery_*.zip`
packages in the run directory contain the respective schedules.
Skip the tuned export. In the audit,
native and reconciliation commands above, replace `run_EXAMPLE/tuned` with
the matching path below throughout. The native driver recognizes these
schedules as legacy specifications.

| Path under `output/forecasting/` | Python source and scope |
|---|---|
| `run_EXAMPLE/fixed` | [finalization.py](../src/forecasting/finalization.py) assembles the fixed specifications. [04_compare_models.do](04_compare_models.do) also requires matching training starts. [05_generate_forecasts.do](05_generate_forecasts.do) keeps [operational ZIP choices](../src/forecasting/final_operational.py) separate. |
| `run_EXAMPLE/interpolation` | [interpolation_run.py](../src/forecasting/interpolation_run.py) assembles current jobs from [county](../src/forecasting/interpolation_county.py) and [ZIP](../src/forecasting/interpolation_zip.py) schedules. Empty historical tables are expected. |

Archived examples under `output/forecasting/` include `finalization_2026_12_10/`,
`interpolation_2026_12_10/` and `bvar_tuning_2026_12_11/`. Keep their inputs,
schedules and evidence separate from every new run.

Stata documents [Mata QR solve](https://www.stata.com/manuals/m-5qrsolve.pdf), [Cholesky decomposition](https://www.stata.com/manuals/m-5cholesky.pdf) and [modulus/calendar arithmetic](https://www.stata.com/manuals/m-5mod.pdf).
