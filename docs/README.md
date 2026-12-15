# Documentation guide

Start with the [project README](../README.md) for the current status, installation,
and your [first DuckDB query](../README.md#4-open-duckdb-and-run-your-first-query).
The December 10, 2026 fixed and recent-window studies and the December 11 tuning
study have separate results. [Run all forecasts](forecasting_walkthrough.md)
walks through setup, estimation, backtesting and a worked ZIP forecast.

## Modeling and results

| Guide | Purpose |
|---|---|
| [Forecasting walkthrough](forecasting_walkthrough.md) | One command for all Python studies, model definitions, selection dates, output locations and recovery. |
| [Numbered Python workflow](../c_modeling/README.md) | Follow C0 through input validation, model fitting and result summaries. |
| [Historical benchmarks](forecasting_week1.md) | Find the single-series exercises that C2 still runs before fitting the multivariate models. |
| [Stata and Python file map](../stata/README.md#stata-and-python-file-map) | Trace each Stata step to Python and reproduce a selected specification. |
| [Recent training windows](forecasting_recent_windows.md) | Compare full histories with 60-month and 48-month windows. |
| [Model choices, accuracy, and data dates](model_selection_accuracy_and_freshness.md) | All 1,134 adopted choices, every candidate's RMSE/MAE, actual training windows, input freshness, provider release schedules, and reporting reproduction. |
| [Current model results](forecasting_results.md) | County and LA postal-ZIP selections, simpler-model comparisons, training dates, and reviewed published results. |
| [Assumptions and failure register](forecasting_assumptions_and_failures.md) | Every documented modeling/input assumption, excluded or failed specification, fallback treatment, unresolved item, and interpretation limit. |
| [Forecasting reproduction](forecasting_finalization.md) | Current fixed specifications, validation policy, live DuckDB inputs, M5 retention, M6 discontinuation and the exploratory M7 comparison. |
| [October 2025 interpolation](forecasting_interpolation.md) | Why unemployment/CPI were unavailable, the nine-cell formula and provenance, information timing, original-data preservation, reruns, and sensitivity checks. |
| [Native Stata](../stata/README.md) | Separate Stata/Mata code, required inputs, commands, reconciliation, and unverified native execution. |

The [reviewed interpolation PDF](../output/pdf/BVAR_Interpolation_2026_12_10.pdf)
and [current result tables](../output/forecasting/current/) are included in GitHub.
Full generated experiments, source archives, and DuckDB remain local and must be
provisioned or rebuilt separately. A Git pull does not refresh observations.

## Database and source methods

DuckDB SQL is the primary analysis workflow. The CSV browser and export commands
are optional alternatives.

| Guide | Purpose |
|---|---|
| [DuckDB SQL guide](duckdb_sql_guide.md) | Explore tables, select data, join measures, and prepare analysis. |
| [Data inventory and limitations](data_inventory_and_limitations.md) | Available products, actual coverage, missing concepts, and geography choices. |
| [CSV browser and export commands](query_and_export_commands.md) | Browser downloads, repeatable CSV/Parquet exports, and unit/temporal reference. |
| [Database build and refresh](database_build_and_refresh.md) | Source acquisition, one-command refresh, source-specific history policies, rebuilds, provenance, and checks. |
| [Transformation history and publication](transformation_audit.md) | Immutable execution history, stage-owned current records, validated data/audit publication, legacy migration, and interrupted-mirror recovery. |
| [Source definitions and methods](source_definitions_and_methods.md) | Source-specific formulas, assumptions, and restrictions. |
| [Housing finance versions](housing_finance_versions.md) | Benchmark A, retrospective B, and real-time C. |
| [County and ZIP housing indicators](county_and_zip_housing_indicators.md) | Momentum, tightness, valuation, heat, and regimes. |

Top-level folder READMEs explain local responsibilities and link to these guides.
Nested modules are described in their parent guide. Superseded narrative reports
remain in Git history or the ignored local archive; raw vintages remain immutable.
