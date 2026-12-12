# Stata reproduction of the current tuned BVARs

This folder contains the **Stata 17+ / Mata estimator, execution scripts, input exporter, contract checks, reconciliation tools and tests** for the December 11, 2026 BVAR tuning study. The default study directory is `output/forecasting/bvar_tuning_2026_12_11/`. Earlier December 10 schedules require an explicit run-directory argument.

**Native Stata execution is not yet verified.** No licensed Stata executable was available on the development computer. Python tests and static audits do not establish successful Stata compilation or numerical equivalence. Only a licensed native run followed by reconciliation can establish that.

## Scope and current specifications

Python searches the declared grid and freezes the validation-selected policies. Stata then **estimates those scheduled specifications independently from raw monthly levels**, forecasts them and calculates their historical errors. Native estimation never imports Python-fitted coefficients or calls a Python/R bridge. The Python utilities in this folder are separate Terminal steps for preparing and checking the handoff.

This reproduces the selected tuned specifications; it is **not a second full-grid optimizer in Stata**. Selection remains governed by [the current tuning configuration](../config/forecasting_tuning.json) and the completed, verified Python run. Later assessment and current availability never select or replace historical winners.

| Component | Current specification |
|---|---|
| Core families | M1/M2/M3/M4/M8; native county/ZIP housing outcomes with explicitly shared controls. County M8 is LA-only. |
| Windows | Full history, rolling 60 monthly levels, or rolling 48 monthly levels. |
| Dynamics | 1/3/6 lags; Minnesota prior scale 0.05/0.20/0.50. |
| Mortgage rate | Levels with first own-lag prior mean 1.00 or 0.95; or monthly percentage-point changes with prior mean zero. |
| Seasonality | Optional February–December indicators; January omitted. |
| Primary selection | BVAR-only, complete finite validation errors, strictly stable at every validation origin; lowest RMSE, then MAE and the declared deterministic tie rules. |
| Benchmarks | Separately window-selected AR(3), no-change and the fixed-lag/prior BVAR comparator. |
| M5 | Separate LA County 20%-down payment system and rate-only/underlying-price controls. Primary and finite-only sensitivity policies remain distinct. |
| M6 | Insufficient, constant down-payment inputs; status audit only, no model or invented score. |
| M7 | Short-history modeled-debt sensitivity; no validated winner or entry into the core ranking. |

Validation origins are January/April/July/October in 2022 and 2023. Assessment origins are December 2024 and March/June/September 2025. Current jobs use their actual source endpoint. These are revised-history comparisons using an already-examined later period, not an untouched real-time test. The [reviewed numerical evidence](../output/forecasting/tuned_review/) records choices, RMSE/MAE, dates and limitations.

## 1. Prepare the working project and tuning run

Use the repository root, its existing virtual environment and Python 3.11+. Close writable DuckDB connections before running model/pipeline commands.

Git transfers source and selected numerical evidence. It does **not** transfer the live `database/housing.duckdb`, source archives, generated panels or the full ignored tuning run. Provision the required working inputs separately and follow the [database build/refresh guide](../docs/database_build_and_refresh.md). Do not use a database snapshot or the legacy release installer for this workflow.

The exporter reads observations and lineage from the **live DuckDB**. The completed tuning run supplies frozen policies and numerical comparison references, not replacement observations. It must match the database, configuration, code and artifact hashes. A stale handoff cannot be repaired by editing CSVs or suppressing a mismatch.

If the full tuning run is missing, run these in **macOS/Linux Terminal**, one at a time:

```bash
.venv/bin/python run_tuned_forecasting.py --stage inputs
.venv/bin/python run_tuned_forecasting.py --stage county --workers 4
.venv/bin/python run_tuned_forecasting.py --stage zip --workers 4
.venv/bin/python run_tuned_forecasting.py --stage finance
.venv/bin/python run_tuned_forecasting.py --stage summarize
```

On Windows PowerShell substitute `.\.venv\Scripts\python.exe` for `.venv/bin/python`. Continue only after each command succeeds. These commands do not refresh provider downloads. A full grid can take substantial time; it need not be repeated when the completed run matches the live project. County/ZIP `--resume` verifies identities before reusing work.

The required saved evidence includes county/ZIP per-geography manifests, selected policies, validation forecasts, later/current forecasts, the summary hash chain and finance artifact manifest/results. A Git clone containing only `tuned_review/` is insufficient. If data or the study changes, use a separate tuning configuration with a new output directory, then regenerate all stages; preserve the published study.

## 2. Export and audit

**macOS/Linux Terminal:**

```bash
.venv/bin/python stata/export_tuned.py
.venv/bin/python stata/audit_contract.py
```

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe stata/export_tuned.py
.\.venv\Scripts\python.exe stata/audit_contract.py
```

Defaults target the study's `stata_input/` directory and adjacent static-audit report. The exporter accepts `--config`, `--run-dir`, `--output-dir`, `--geo-level` and `--geo-id`; filters require a separate explicit output directory. Existing handoffs are protected; use `--replace` only when intentionally rebuilding that generated handoff. Never run export concurrently with native estimation against the same directory.

Observed historical inputs, the approved current macro layer and the finance panels have explicit `input_variant` identities. The nine authorized October 2025 macro estimates are validated against live DuckDB and remain separate from observed data. Historical jobs cannot use future macro anchors. No housing observations are filled. Exclusions and current unavailability remain visible.

## 3. Run native Stata

Open a licensed **Stata 17+ application**. The following are Stata commands, not Terminal commands. Replace `YOUR_NAME` with the actual Mac account name:

```stata
cd "/Users/YOUR_NAME/Downloads/la_housing_database"
do "stata/run_all.do" "`c(pwd)'" "county" "COUNTY_06037" 0
```

This runs LA County first. To run every scheduled county and ZIP:

```stata
do "stata/run_all.do" "`c(pwd)'" "" "" 0
```

On Windows, set `cd` to the Windows project folder and use the same `do` commands.

| Argument | Meaning |
|---|---|
| 1 | Absolute repository root. |
| 2 | `county`, `zip`, or empty for both. |
| 3 | Exact ID such as `COUNTY_06037` or `ZIP_90001`; empty selects all within argument 2. |
| 4 | Predictive draws. `0` is the deterministic point reproduction used by the tuning study; simulations are separate diagnostics. |
| 5 | Optional project-relative study directory; default `output/forecasting/bvar_tuning_2026_12_11`. |

All generated native files go in the study's `stata_results/`. Filtered and full runs replace the same result files; execute them sequentially. After a structural failure, inspect `execution.log` and rerun the complete requested chain before using any result.

## 4. Reconcile the actual native output

After the LA County native run, return to **macOS/Linux Terminal**:

```bash
.venv/bin/python stata/reconcile_points.py --geo-level county --geo-id COUNTY_06037
```

After an unfiltered native run:

```bash
.venv/bin/python stata/reconcile_points.py
```

On Windows substitute `.\.venv\Scripts\python.exe`. Match reconciliation filters to the native run. The native estimator never reads `python_reference_forecasts.csv`; only the post-run checker uses it.

Missing native output gives `pending_native_stata_execution` and exit code **2**. A mismatch gives **1**. Exit code **0** requires actual matching native point outputs, exact keys and response counts. Review failures, stability and the execution log as well. Point agreement does not validate posterior simulation bands, publication-vintage availability, causal claims or a new model-selection exercise.

The tuned handoff also requires `native_run_status.csv` from the completed Stata
script chain, bound to the input bundle fingerprint. A point CSV alone, including
a copy of the Python reference, does not establish native execution.

## Contract and calculations

The [contract dictionary](tuning_contract_dictionary.csv) records handoff fields and transformations. Each input manifest binds file checksums, source identity, policies and coverage. Postal ZIPs remain strings and are not Census ZCTAs. Source vintage, retrieval timestamp, source filename, checksum and source geography remain in the exported provenance.

| Handoff file | Purpose |
|---|---|
| `data/model_panel.csv` | Raw monthly levels keyed by geography, input variant and month. |
| `data/variable_contract.csv` | Aliases and base transformations. |
| `model_specifications.csv` | Variables, lag, prior scale, window, rate representation/prior and seasonal choice. |
| `forecast_jobs.csv` | Origin, training start, phase, horizon, input variant and requested outcomes. |
| `selected_models.csv` | Primary core BVAR map, including currently unavailable choices. |
| `policy_selection.csv` | Separately identified comparison and finance policies. |
| `policy_job_map.csv` | Links each frozen policy to its shared native jobs without duplicating estimates. |
| `excluded_jobs.csv`, `current_unavailable.csv` | Explicit absent fits and unavailable current policies; no substituted forecasts. |
| `python_reference_forecasts.csv` | Independent point references for scheduled eligible jobs. |
| `finance_reference_verification.json` | Fresh live-input finance refits checked against the saved numerical references. |
| `run_contract.csv` | Contract version and input-bundle fingerprint copied into the native run receipt. |
| `input_manifest.json` | Coverage, scope, hashes, live-source binding and limitations. |

Housing, CPI, payment and debt use `100*diff(log(level))`; unemployment remains in levels. Mortgage rates use levels or `m[t]-m[t-1]` in percentage points. One initial raw month is removed for alignment and six transformed rows are held back: `N` raw months yield `N-7` responses. Shorter lags do not gain extra response observations. Training ends at each job's origin.

The posterior is analytic with an independent-normal Minnesota coefficient prior conditional on the **full OLS residual covariance**; it is not an inverse-Wishart/MCMC covariance model. Dynamic prior standard deviations are `lambda/lag` for own lags and `lambda*0.5*(sigma_i/sigma_j)/lag` for cross lags. Intercept and monthly-indicator prior standard deviations are `10*sigma_i`, independent of lambda. Unemployment's first own-lag mean is one; mortgage levels use the selected mean and mortgage changes use zero. Other means are zero. Coefficients are column-stacked in the posterior solve.

Seasonal indicators use the **response month** during training and **forecast month** during recursion. They are excluded from the dynamic companion matrix. With `K` variables and `p` lags, BVAR needs at least `max(36,1+K*p+11*seasonal+12)` responses. Constant series, training gaps, nonpositive log inputs, rank defects and invalid covariance are rejected, not silently repaired. Tuned AR(3)/no-change retain the Python benchmark's minimum-response and constant-input checks.

Recursive forecasts use posterior mean coefficients. Log changes reconstruct as `origin_level*exp(cumulative_growth/100)`, without a Jensen correction. Mortgage differences reconstruct as `origin_rate+cumulative_changes`. These deterministic paths are not generally posterior means of nonlinear level distributions. Optional predictive simulations use Stata's own random-number generator and are not claimed to match NumPy draws.

## Performance and current availability

Validation, assessment and exploratory errors remain separate; current jobs never enter historical scoring. Finite later forecasts remain in assessment even when later dynamics are unstable. Primary validation eligibility and current usability use their respective strict stability checks. Current failures never trigger model substitution or an older forecast origin.

The published study selected **1,194 core policies**. ZIP 91301 rent has a November 2023 gap at all three horizons, and ZIP 91767's 12-month home-value choice has unstable current dynamics. Preserve these exceptions; the published usable-current count is **1,190**, not 1,194. Data changes require a newly bound study rather than hard-coded replacement forecasts.

M5 is separate from the core winner map. M6 has no jobs or score. M7 is unranked exploratory/current sensitivity. Regional summaries describe local policies using the same locations and origins; they are not one pooled model. Different selected windows remain explicit. Legacy exact-training-start comparisons and tuned-policy comparisons have different matching scopes and must not be conflated.

## Files and verification

| Source | Role |
|---|---|
| `export_tuned.py` | Live-DuckDB handoff bound to completed tuning evidence. |
| `run_all.do` | Native entry point and orchestration. |
| `01_prepare_data.do` | Input-contract validation and preparation. |
| `02_estimate_models.do`, `job_runner.do`, `bvar_engine.do` | Native fits, recursion, coefficient/covariance exports and failures. |
| `03_backtest_models.do`, `04_compare_models.do`, `04_compare_tuned_policies.do` | Historical scores and matched comparisons, including frozen tuned policies. |
| `05_generate_forecasts.do`, `05_publish_tuned_policies.do` | Frozen current results and policy availability. |
| `audit_contract.py` | Structural and checksum checks, without claiming native execution. |
| `reconcile_points.py` | Actual native-versus-Python point-output comparison. |
| `tests/` | Stata handoff regression tests; described here instead of a nested README. |

From the repository root, run:

```bash
.venv/bin/python -m pytest tests stata/tests
.venv/bin/python run_pipeline.py --stage validate
```

Windows uses `.\.venv\Scripts\python.exe`. These checks are separate from licensed native execution. Generated datasets, logs, QA and numerical reports belong under `output/`. No document-generation or rendering code belongs in tracked source.

## Earlier December 10 schedules

Pass `output/forecasting/interpolation_2026_12_10` or `output/forecasting/finalization_2026_12_10` as argument 5 to reproduce an earlier handoff. Use matching `--input-dir` for the auditor and matching `--reference`, `--native`, `--jobs` and `--output` for reconciliation. The earlier interpolation package is current-only; its historical tables are expected to be empty. Old schedules remain old specifications and do not reproduce the December 11 tuning study.

Official references: [Mata QR solve](https://www.stata.com/manuals/m-5qrsolve.pdf), [Cholesky decomposition](https://www.stata.com/manuals/m-5cholesky.pdf), and [modulus/calendar arithmetic](https://www.stata.com/manuals/m-5mod.pdf).
