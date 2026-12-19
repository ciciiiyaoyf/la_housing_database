# Forecasting assumptions, failures and unresolved work

This register describes the **December 10, 2026 research framework**, including
the authorized October 2025 macro interpolation. Read it with the
[current results](forecasting_results.md), [reproduction guide](forecasting_finalization.md),
[interpolation specification](forecasting_interpolation.md), and
[Stata guide](../stata/README.md). It records decisions and limitations of the
implemented models, rather than claiming that every registered source or model
was usable. The published evidence files are in
[`output/forecasting/current/`](../output/forecasting/current/).

## 1. What a model family means

A family specifies the variables estimated together in a VAR. Each variable
has an equation using lagged values of all variables in that system. A family
is not a single model shared across every location. Models are fitted separately
by geography and system; forecast choices are then recorded by target and
3-, 6-, or 12-month horizon. There is no pooled county/ZIP coefficient estimate,
spatial spillover model, or hierarchical borrowing across locations in this run.

| Family | Exact current system | Status and interpretation |
|---|---|---|
| M1 | Price-only: `p, i`; price/rent: `p, r, i` | Competitive core. ZIP systems use `ci` in place of county alias `i`. |
| M2 | M1 plus `m` | Competitive mortgage-rate extension. |
| M3 | M1 plus `u` | Competitive unemployment extension. ZIP alias `cu` is the shared LA County unemployment series, not ZIP unemployment. Employment growth was not substituted. |
| M4 | `p, i, s, n` | Competitive price/activity system. ZIP aliases `ci, cs, cn` remain county controls; no ZIP inventory or sales target is manufactured. There is no M4 rent equation. |
| M5 | `p, i, m, pay20`; compare with `p, i, m` and `p, i, m, sale_price` | Retained LA County financing comparison, outside the competitive winner map. Earlier 10% and 20% variants were compared separately; the current retained rerun estimates 20% only. |
| M6 | Original candidate: `hmda_median_downpayment_rate_monthly_rt` | Discontinued for this iteration. No fitted M6 or selected M6 forecast is claimed. |
| M7 | Baseline `p, s, m`; one alternative `p, s, m, debt` | One LA County exploratory debt comparison, excluded from selection. |
| M8 | M1 plus `m, u, c` | Competitive combined-control extension for LA. LA CPI is not assigned to other counties. ZIP uses `cu` for `u`. |

| Alias | DuckDB variable ID | Measurement and transformation |
|---|---|---|
| `p` | `zhvi` | Zillow home-value index for the actual target geography; `100 * diff(log(level))`. |
| `r` | `zori_smoothed_sa` | Active Zillow smoothed, seasonally adjusted rent index; `100 * diff(log(level))`. Archived NSA rents are excluded. |
| `i`, `ci` | `active_inventory` | County calendar-month active inventory; `100 * diff(log(level))`. |
| `s`, `cs` | `homes_sold` | County calendar-month homes sold; `100 * diff(log(level))`. |
| `n`, `cn` | `new_listings` | County calendar-month new listings; `100 * diff(log(level))`. |
| `m` | `mortgage_rate_30y_monthly_average` | National PMMS weekly observations averaged within the completed month, in annual percentage-point units; retained in levels. |
| `u`, `cu` | `unemployment_rate` | County unemployment rate in percentage-point levels. |
| `c` | `cpi_u_all_items_la_nsa` | LA metro all-items CPI, not seasonally adjusted; `100 * diff(log(level))`. |
| `sale_price` | `median_sale_price` | Redfin county median transaction price, distinct from ZHVI; `100 * diff(log(level))`. |
| `pay20`, `pay10` | `mortgage_payment_20pct_down`, `mortgage_payment_10pct_down` | Modeled new-buyer monthly principal and interest; `100 * diff(log(level))`. |
| `debt` | `acs_implied_first_mortgage_balance_raw_monthly_rt` | Modeled ACS/PMMS debt scenario from the finance table; `100 * diff(log(level))`. |

AR3 and NAIVE are separate benchmark estimators. AR3 forecasts from the target's
own three lagged transformed values and an intercept. NAIVE forecasts the last
observed target level unchanged. A row labeled `family=M1, estimator=AR3` means
an AR3 benchmark evaluated in the M1 comparison cohort; it is not an M1 BVAR.

## 2. Data and geography assumptions

| ID | Implemented decision | Consequence and check |
|---|---|---|
| D1 | Live DuckDB is the source of record. Model loading validates actual values and source provenance. | A geography registration or a raw national archive does not establish model coverage. Missing source observations must be ingested and validated before forecasting. |
| D2 | The current county universe has eight eligible counties: Alameda, Los Angeles, Orange, Riverside, Sacramento, San Bernardino, San Diego, Santa Clara. | The other 50 California counties lack accepted core observations in this live database. Older archive-expanded 55-county experiments do not define current coverage. See [county exclusions](../output/forecasting/current/county_universe_and_exclusions.csv). |
| D3 | The LA postal-ZIP reference contains 477 entries. Identifiers remain strings, distinct from Census ZCTAs. | The reference defines the scope, not guaranteed data. 274 ZIPs support selected price models and 74 support selected rent models. See [every ZIP/outcome status](../output/forecasting/current/zip_all_outcome_status.csv). |
| D4 | Native ZIP price/rent targets are combined with explicitly shared LA County activity/unemployment and LA metro CPI controls. | The shared controls may explain common conditions but do not measure local ZIP inventory, employment, or inflation. Missing ZIP targets are never replaced with county outcomes. |
| D5 | Redfin ZIP overlapping rolling-three-month observations remain separate from calendar-month county inputs. | They are not relabeled as monthly inventory or sales. All 477 ZIP inventory and sales target requests are deferred. |
| D6 | Source-specific frequency, units and adjustment conventions are preserved. | The forecasting layer adds no universal aggregation, seasonal adjustment, month dummies, trend, shutdown dummy, pandemic dummy or external scenario path. Residual seasonality/regime changes can therefore impair predictions. |
| D7 | Only completed observation months are admitted at the dated issue cutoff. | Observation month, provider release date, retrieval timestamp and issue date are different fields. A newer retrieval does not imply a newer observation. |
| D8 | Current-vintage historical inputs and actuals are used for retrospective scoring. | This is revised-history analysis, not an origin-specific release-vintage backtest. Revisions and reconstructed histories can make historical results differ from what was possible then. |
| D9 | Internal missing months fail training unless they are one of the nine explicitly authorized macro cells. | No automatic forward fill, seasonal fill, restart after a gap, interpolation of housing, or cross-geography target substitution occurs. |
| D10 | Raw archives and canonical observations remain unchanged by forecasting. | The interpolation table is a separate derived product; counts/hashes and prior-delivery checksums test preservation. |

The [county input coverage](../output/forecasting/current/county_input_coverage.csv)
and [ZIP variable coverage](../output/forecasting/current/zip_variable_coverage.csv)
identify first/latest nonmissing months and source geographies. The current
county/ZIP selected forecasts use October 2026 origins. In the loaded history,
county activity and monthly mortgage rates reach November 2026, while selected
housing targets, unemployment and LA CPI generally bind the joint endpoint at
October. Newer values of an individual predictor do not automatically move a
joint monthly model's forecast origin forward.

## 3. Estimation and forecast assumptions

| ID | Implemented decision | What it means for interpretation |
|---|---|---|
| E1 | Lag length is fixed at 3; prior lambda is fixed at 0.20. | The three lagged months are predictors. Forecast horizons of 3, 6 and 12 months are distances into the future, not three different lag choices. No new lag/prior search was run during finalization or interpolation. |
| E2 | Expanding samples start at the later of January 2015 and the first required nonmissing series, fixed across origins. | Older data are not used merely because available; samples do not restart after a later gap. M7 is the explicit exception, starting January 2022. |
| E3 | One monthly difference and a six-month common holdback are used. | Regression response rows equal level months minus seven; a full January 2015-October 2026 sample has 142 levels and 135 responses. The common holdback exceeds the three fitted lags to preserve comparison conventions. |
| E4 | Require at least `max(36, regressor_columns + 12)` response rows. | With `k` variables and lag 3, the system has `1 + 3*k` regressors per equation. A short series can have observations but still be ineligible. |
| E5 | Positive levels use log differences multiplied by 100; mortgage and unemployment rates remain in levels. | Nonpositive log inputs fail. A CPI level is filled before differencing, so the imputation affects October and November CPI growth, not only one transformed row. |
| E6 | Independent-normal Minnesota coefficient prior conditional on the full fixed OLS residual covariance. | This is an analytic Gaussian coefficient posterior, not a full posterior integrating unknown covariance. OLS design rank and positive-definite covariance are required. |
| E7 | Own-lag prior SD is `lambda / lag`; cross-lag SD is `lambda * 0.5 * equation_scale / predictor_scale / lag`; intercept SD is ten times equation residual scale. | Longer and cross-variable lags are more tightly shrunk. The analyst chooses this prior structure; observed data and the prior jointly determine posterior coefficients. |
| E8 | Growth prior means are zero; the first own lag of rate/unemployment levels has prior mean one. | This encodes persistent rate levels and modest prior growth predictability. Shrinkage does not set coefficients exactly to zero or certify that important predictors cannot be shrunk too much. |
| E9 | Multi-step forecasts recursively use the model's own projected future values. | Future rates and other controls are jointly forecast inside the system, not replaced with actual future observations. Coefficients are fixed within each forecast path. |
| E10 | Forecasts are back-transformed using the plug-in cumulative log-growth path. | No Jensen/lognormal bias correction is applied. These are conditional point projections, not guaranteed predictive means in levels. |
| E11 | Current adoption requires finite predictions and spectral radius below one. | This stability check constrains the fitted dynamics; it does not prove accurate forecasts or stable parameters across economic regimes. AR3 stability is checked for its own equation, not inherited from BVAR. |
| E12 | No causal identification, structural shock interpretation, automatic variable-importance ranking or predictor elimination is performed. | Forecast comparisons test usefulness of whole specifications; they do not establish that a predictor causes housing changes. |
| E13 | Published current points condition on the chosen specification and imputed values. | Model-selection uncertainty, fixed-covariance uncertainty and imputation uncertainty are not integrated into these point projections. Diagnostic scenario ranges are not confidence intervals. Native Stata simulation options require separate validation. |

These decisions are implemented in [`final_core.py`](../src/forecasting/final_core.py),
the county/ZIP adapters, and the tracked
[finalization configuration](../config/forecasting_finalization.json).

## 4. Selection and evaluation assumptions

Validation origins are December 2020 and March, June, September and December
2021. Candidate comparison requires all five exact origins, comparable training
starts and stable own-model dynamics. Separate price-only and price/rent cohorts
prevent a longer price history from being silently compared with a shorter
rent-dependent system. Benchmarks use matching target histories and origins.

County ranking is RMSE, then lower model complexity, MAE, specification ID and
estimator. ZIP ranking is RMSE, MAE, specification ID and estimator. RMSE is the
square root of the mean squared level error; lower is better and large mistakes
receive more weight. MAE is mean absolute level error. Direction accuracy compares
the sign of forecast change from the origin with the sign of actual change.
A no-change forecast has sign zero, so its direction score needs that context.

The ten January 2023-April 2025 quarterly origins are an assessment period only.
They were previously examined and are not an untouched final test. Their errors
and stability failures remain visible but do not select models. Even a model
that wins all five validation comparisons can perform poorly in that later period.

The current execution policy uses the original validation ranking. It adopts
the first complete, finite, stable candidate with the authorized interpolation
available; a failed winner would fall back to the next eligible ranked candidate.
It does not re-rank using post-gap errors or favor an interpolation value because
it improves a score. Today's best feasible **unimputed** fallback is held fixed
across the post-gap assessment origins. That comparator is not a reconstruction
of the fallback that would have been chosen separately at every past date.

Post-gap comparisons pair the same target, origin, horizon and training start.
Only realized targets enter RMSE. Errors from overlapping monthly multi-step
forecasts are dependent, and no significance test or universal superiority claim
is made. Current county benchmark forecasts retain the parent system's joint
endpoint; ZIP benchmark current fits retain their native target endpoint. Those
endpoint policies must be checked when comparing across products.

## 5. Why October 2025 was interpolated, and exactly how

The source files and live canonical rows lacked October 2025 county unemployment
and LA CPI. The problem was not solved by refreshing: BLS did not collect the
October household-survey observations underlying LAUS and did not retroactively
collect them. Its LA CPI release also explains unavailable October survey data
during the lapse in appropriations. See the official
[LAUS shutdown explanation](https://www.bls.gov/news.release/archives/laus_01072026.htm)
and [LA CPI explanation](https://www.bls.gov/regions/west/news-release/2025/consumerpriceindex_losangeles_20251218.htm).
Available payroll employment or statewide annual CPI are different concepts and
were not silently substituted for county unemployment or monthly LA CPI.

An internal gap prevents constructing a complete monthly lag matrix, even when
later observations are available. The user authorized a narrowly defined
interpolation to evaluate whether the existing M3/M8 systems could be restored.
For the **same variable and geography**, the approved rule is:

`October 2025 estimate = 0.5 * September 2025 observed level + 0.5 * November 2025 observed level`.

| Geography | Variable | September | November | Estimated October |
|---|---|---:|---:|---:|
| Alameda County | Unemployment % | 4.9 | 4.7 | 4.8 |
| Los Angeles County | Unemployment % | 5.9 | 5.5 | 5.7 |
| Orange County | Unemployment % | 4.4 | 4.3 | 4.35 |
| Riverside County | Unemployment % | 6.1 | 5.6 | 5.85 |
| Sacramento County | Unemployment % | 5.3 | 5.2 | 5.25 |
| San Bernardino County | Unemployment % | 5.7 | 5.5 | 5.6 |
| San Diego County | Unemployment % | 4.9 | 4.8 | 4.85 |
| Santa Clara County | Unemployment % | 4.5 | 4.3 | 4.4 |
| LA metro | CPI index | 345.865 | 345.650 | 345.7575 |

The [published nine-cell ledger](../output/forecasting/current/imputed_inputs.csv)
includes anchors, original NULL status, source/vintage/retrieval/filename/checksum,
method, flags and a layer fingerprint. The table
`analytics.forecast_input_imputations` stores constructed estimates separately;
`analytics.fact_housing_observation` and original archives keep the missing cells.
The table is rebuilt only from validated live DuckDB inputs. It is not an
unrestricted imputation service.

The assumptions and safeguards are explicit:

1. Change within the two-month interval is smooth and linear in the **level**.
   No seasonal pattern or shutdown shock is estimated. The true October value
   remains unknown; a midpoint can be wrong.
2. Unemployment is filled in percentage-point units; CPI is filled in index
   units before monthly log changes are calculated. No housing data are filled.
3. Both anchor observation months must be at or before the estimation origin.
   A November observation is never used in an October-or-earlier forecast.
   November month labeling still does not prove the value had been released
   during November: historical publication-time availability is unverified.
4. The original validation and earlier assessment origins precede the gap.
   The interpolation cannot improve those earlier training samples, and their
   model rankings remain unchanged.
5. The exact nine-cell whitelist, anchors, formula, source provenance and
   fingerprint are validated. A duplicate, changed target, stale anchor or
   unexpected fill stops the layer. An official nonmissing October value would
   require retiring or explicitly revising this fixed layer rather than
   overwriting the official observation.
6. Left-anchor-only and right-anchor-only fills are diagnostic alternatives.
   They do not replace the midpoint, determine selection, or constitute a
   probability distribution for missing data.
7. Interpolation restored computationally usable stable selections, but did
   not establish better forecast accuracy. The recent LA M8 price comparison
   favors M2 at both observable horizons; see [results](forecasting_results.md).
8. Input uncertainty is not integrated into forecast uncertainty. The small
   sensitivity ranges measure only these three nearby assumptions, not all
   plausible October values or overall forecast reliability.

For price/rent, post-gap three-month errors span November 2025-July 2026 origins
(up to nine errors), and six-month errors span November 2025-April 2026 (up to six).
No post-gap 12-month price/rent error is yet observed through October 2026.
Inventory actuals reach November 2026, permitting one 12-month error for each of
four affected county choices. One error cannot establish dependable superiority.

## 6. Financing variables: what did not work and what was retained

The following live DuckDB audit concerns LA County at the stored August 17, 2026
finance construction cutoff. Monthly rows do not imply independent monthly
measurements. These definitions remain relevant even though M6 and additional
financing searches have been stopped.

| Family/input | Observed problem | Treatment |
|---|---|---|
| Original M5: `acs_mortgage_debt_service_to_income_monthly_rt` | 56 nonmissing January 2022-August 2026 rows but only one distinct value. The underlying ACS reference period is 2020-2024; repeated monthly values provide no monthly variation. | Replaced for the retained comparison with the new-buyer payment scenario. The replacement answers a different economic question; it is not actual household debt service divided by income. |
| M6: `hmda_median_downpayment_rate_monthly_rt` | 56 calendar rows, only 20 nonmissing January 2025-August 2026; every nonmissing value is 0.20, based on the annual 2025 source period. Earlier rows are missing. | No M6 estimation in this final iteration. Both short history and lack of variation obstruct the existing monthly VAR design. |
| M6 cash alternative: `down_payment_20pct` | A fixed 20% of transaction price has exactly the same log growth as price. It measures a hypothetical dollar requirement, not observed buyer down-payment behavior. | Not promoted as an independent financing predictor; deferred. |
| Canonical debt: `acs_implied_first_mortgage_balance_cal_monthly_rt` | All 56 LA January 2022-August 2026 rows are NULL because the required compatible calibration is unavailable. | Cannot estimate with these NULL targets. Only the separately labeled raw scenario was used for M7. |
| Canonical equity: `acs_implied_owner_occupied_home_equity_all_monthly_rt` | All 56 LA rows are NULL; canonical equity depends on compatible calibrated debt. | Equity comparison deferred; no missing value was replaced by a scenario and relabeled as observed equity. |
| M7: `acs_implied_first_mortgage_balance_raw_monthly_rt` | 56 populated rows, 51 distinct values; modeled ACS/PMMS scenario, January 2022-August 2026. Its construction cutoff is later than the tested 2025 forecast origins. | One explicitly hindsight-only comparison; not eligible for final selection or a claim of historical real-time predictive performance. |

M5 assumes a hypothetical new 30-year fixed-rate mortgage on the county median
sale price. Principal is 80% of price for 20% down, or 90% for 10% down. Payment
is the standard amortizing principal-and-interest payment using the national
monthly-average PMMS rate. Taxes, homeowners insurance, PMI, HOA fees,
maintenance, borrower-specific rates, credit risk and income are excluded.
It describes financing a new purchase, not the debt service of existing owners.

The earlier requested 10% and 20% scenarios were estimated separately. With the
same price, term and interest rate and no PMI, the 10% payment is exactly
`0.90 / 0.80 = 1.125` times the 20% payment. That constant disappears in log
differences, so both add the same monthly growth information. They must not be
included together as independent variables. The current finalization explicitly
retains only `M5_payment_20pct` and the rate-only/rate-plus-price controls; it does
not claim a fresh 10% or 3.5% rerun. See the
[retained configuration](../config/forecasting_m5_finalization.yaml) and
[original alternative configuration](../config/forecasting_m5_payment.yaml).

M7 uses the fixed July and October 2025 origins, two models, two targets (price
and sales), and horizons 3/6/12. Its 2024 ACS5 anchor describes 2020-2024 and was
reconstructed backward from the 2026 construction cutoff. The stored
`lookahead_safe` label concerns that construction cutoff, not availability at
the 2025 forecasting origins. Debt-growth/rate-change correlation is about
-0.986 in the common history, so the apparent debt input largely reflects rate
dependence. Four fits are stable and all 24 forecast rows now have actuals;
two errors per target/horizon remain too few for a reliable superiority claim.
No additional debt/equity search, M6 estimation, interval analysis or current
M7 production forecast was performed.

## 7. Failure register: observed failures, exclusions and remaining limits

The counts below refer to **attempts or target/horizon choices**, not all unique
locations. A failed fit means the model could not be estimated; an unstable fit
means coefficients were obtained but failed the stability rule. A deferred
target can be absent from estimation entirely. These categories must not be
combined into a single success rate.

| ID | Observed issue | Evidence and current disposition |
|---|---|---|
| F1 | 50 registered California counties lack accepted core observations. | [County universe](../output/forecasting/current/county_universe_and_exclusions.csv). They are excluded; no raw-only expansion or county substitution. |
| F2 | M8 requires LA CPI outside its allowed geography. | 14 non-LA county specification/cohort combinations have no eligible `c`. Across 15 validation/assessment origins this creates 210 baseline failed attempts. They remain excluded; LA CPI is not assigned to them. |
| F3 | Alameda rent misses June 2020; Santa Clara rent misses June-August 2020. | 45 baseline failed attempts for each county. Rent-dependent systems remain unavailable, including the two M3 rent systems after macro interpolation. Housing gaps were not filled. |
| F4 | Baseline county current fits encounter October 2025 macro gaps. | Nine failed system attempts require unemployment; one requires unemployment plus CPI. These system failures block 21 selected target/horizon choices. All 21 choices are restored by the approved macro layer; observed-data failures remain documented. |
| F5 | Baseline county fitting produced 310 failed attempts and 807 fitted systems. | [All failed jobs](../output/forecasting/current/county_failed_jobs.csv). The failed-job breakdown is F2:210, F3:90, F4:10; separate current-system diagnostics contain the additional observed comparison contexts. Never interpret 310 as 310 counties. |
| F6 | County fitted dynamics can be unstable. | [Fit diagnostics](../output/forecasting/current/county_fit_diagnostics.csv): 2 validation and 28 assessment fitted systems fail stability. Unstable validation candidates cannot win; assessment errors remain visible. These are separate from failed attempts. |
| F7 | 203 ZIP price targets and 403 ZIP rent targets lack a complete eligible five-origin validation cohort. | [All ZIP/outcome statuses](../output/forecasting/current/zip_all_outcome_status.csv). Reasons include wholly absent targets, late starts, short samples and internal gaps. Availability today alone does not establish historical validation eligibility. |
| F8 | ZIP historical candidate attempts fail input/sample requirements. | [Every failure](../output/forecasting/current/zip_historical_fit_failures.csv): 37,797 rows = 28,245 absent-required-series, 4,988 origin-before-start, 3,376 insufficient-response, 1,188 internal-gap attempts. Exact variables, months, origins and specifications remain in the ledger. Negative computed response counts mean an unusably short requested window, not negative observations. |
| F9 | ZIP fitted dynamics can be unstable. | [Historical diagnostics](../output/forecasting/current/zip_historical_fit_diagnostics.csv): 102 validation and 1,213 assessment fits fail stability. Scores do not silently discard finite unstable assessment errors. |
| F10 | 631 ZIP original choices were blocked by October macro gaps. | All 631 now fit stably. All 660 eligible M3/M8 current systems checked are stable. This does not resolve other ZIP coverage exclusions; see [current checks](../output/forecasting/current/zip_all_eligible_m3_m8_current_fits.csv). |
| F11 | Native ZIP calendar-month inventory and sales targets are unavailable. | All 477 ZIPs for each target are deferred. Shared county controls and rolling-three-month Redfin ZIP metrics do not fill this gap. |
| F12 | The original September 2026 comparison flagged ZIPs 90265, 90290, 90604 and 91011 for review. | New runs check the live provenance of consecutive observed ZIP rent months in each training window. A single Zillow release clears the join warning. The check never fills rents or changes model selection. |
| F13 | M5 historical instability. | [M5 diagnostics](../output/forecasting/current/m5_fit_diagnostics.csv): all three retained systems are unstable at July and October 2023, six fits total. Their fixed-origin errors remain in the comparison; all three current October 2026 fits are stable. M5 is not promoted to the winner map. |
| F14 | M6 constant/short HMDA history and M7 canonical debt/equity NULLs. | Exact variables and counts are in section 6. M6 remains discontinued, equity deferred, and M7 is only the declared scenario sensitivity. |
| F15 | Interpolation does not improve every forecast. | [Paired post-gap comparisons](../output/forecasting/current/postgap_comparison_by_location.csv): original models beat fallbacks in 4/12 scored county cells. LA M8 price errors and most ZIP price comparisons favor fallbacks. The active map follows frozen validation, not a claim of newly proven accuracy. |
| F16 | Post-gap 12-month price/rent outcomes are not yet realized. | 232 affected ZIP choices have no realized 12-month comparison; county price/rent comparisons are also pending. Four county inventory cells have only one 12-month error each. Future projections are available, future accuracy is not. |
| F17 | Native Stata has not been run locally. | No licensed installation is available. Static contract checks and Python reference points are supplied; syntax execution, cross-platform numerical equivalence and interval reconciliation remain unverified. |
| F18 | Native current-export selection routing required repair. | Publication review found ZIP jobs labeled `operational` but only a selected-model map exported. The mapping is corrected so the native current export can route ZIP selections; a regression check protects it. This repair is not a completed Stata execution. |
| F19 | Seven project validation warning checks remain. | [QA results](../output/forecasting/current/qa_results.json): incomplete selected HSH flow coverage; obsolete HSH cover links with valid retrieved full reports; Redfin ZIP percentage outliers; Redfin ZIP rows outside the Zillow panel spine; retained nonmonthly gaps; one stale-series warning; four Zillow ZIP movement warnings. No warning is silently turned into a filled observation. |
| F20 | Historical release vintages, untouched future tests and uncertainty about imputation are incomplete. | Current research forecasts must be frozen and scored against newly realized outcomes; original release vintages and imputation-aware predictive uncertainty require additional work. |

The baseline county failed-job ledger has 310 rows: 210 absent-CPI, 90 rent-gap,
nine unemployment-only current failures and one unemployment/CPI current
failure. The interpolation current-system ledger has 27 rows because it also
retains **observed** no-fill comparison attempts: 14 geographically ineligible
CPI systems, two remaining rent-gap systems under the linear scenario, ten
observed unemployment-only failures and one observed unemployment/CPI failure.
Use its `scenario` column before counting unresolved failures; the approved
linear layer does not still fail all 27 systems. See
[county current-system failures](../output/forecasting/current/county_failed_systems.csv).

The following are structural stop conditions implemented in code, **not claims
that all were observed in this run**: duplicated or ambiguous input/provenance
joins, missing source checksum/lineage, unapproved imputed inputs, invalid
calendar dates, nonfinite or nonpositive log inputs, constant endogenous series,
rank-deficient regressions, non-positive-definite covariance, invalid lag/prior,
nonfinite coefficients/forecasts, stale interpolation anchors, altered whitelist,
changed baseline inputs, or unrecognized native job/selection contracts.
Their purpose is to fail visibly rather than fabricate completion.

## 8. How to inspect a specific failure or forecast

In [current model choices](../output/forecasting/current/current_model_choices.csv),
filter `geo_id`, `outcome` and `selection_horizon`. Review the chosen estimator,
original specification, original failure reason, interpolation flag, training
start, current origin and stability fields. In
[current forecasts](../output/forecasting/current/current_forecasts.csv), also
check `target_month` and the actual `horizon`: March 2027 is five steps from
October 2026 even when the selection policy is labeled 3, 6 or 12.

For a rejected candidate, use the complete failure ledgers above rather than
assuming it performed poorly: it may never have been estimable. For a fitted
candidate, inspect stability and paired scores. Reproduction outputs retain
additional candidate-attempt, post-gap failure and coverage tables. A header-only
failure table means no failures in that particular check; it does not erase
failures in other stages or establish complete data coverage.

Git-visible results are a reviewed dated evidence extract. Full DuckDB, raw
archives and all detailed local intermediate files remain separately provisioned.
Code refresh, data refresh, model rerun and publication are distinct operations.
