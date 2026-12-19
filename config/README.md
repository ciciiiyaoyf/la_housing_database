# Configuration

`pipeline.yaml` enables `revision_report` on validated database refreshes.
`census_bps.revision_lookback_months` controls the rolling window for both
county and state monthly files. Older releases are checked by UTC calendar
quarter. The April 2015 county pin still requires the approved checksum.
IRS refreshes check both directions of each available filing-year pair.

`pipeline.yaml` declares the version-1 `transformation_audit` contract: preserve
recorded events, use stage-owned current pointers, and embed the accepted audit
with the validated database. Refresh rejects unsupported contract values.
This affects audit publication, not source history or observation formulas.

`source_release_calendar.json` records official publication schedules verified
as of December 10, 2026. It separates reference periods, exact scheduled dates,
approximate windows, unannounced dates, evidence URLs, and model eligibility.
It is reviewed documentation, not a scheduler or evidence of local ingestion.
[c3_model_summaries.py](../c_modeling/c3_model_summaries.py) joins the calendar
to the live DuckDB freshness audit. Review the calendar against official
sources when changing the issue date.

## Forecasting configuration

Run `python c_modeling/c0_one_click.py` in the activated environment from the
project root. The [forecasting walkthrough](../docs/forecasting_walkthrough.md)
explains the studies and their output folders under
`output/forecasting/<run name>/`. The workflow keeps fresh calculations
separate from the dated publication paths in these files.

| Configuration | Purpose |
|---|---|
| [forecasting_week1.yaml](forecasting_week1.yaml) | Defines the univariate exercise's historical origins, horizons, training windows, counties and candidate models. |
| [forecasting_m5_payment.yaml](forecasting_m5_payment.yaml) | Defines the historical LA County comparison with separate 10%- and 20%-down payment systems. The two proportional levels must stay in separate models. |
| [forecasting_finalization.json](forecasting_finalization.json) and [forecasting_m5_finalization.yaml](forecasting_m5_finalization.yaml) | Freeze the December 10 design at lag 3 and prior scale 0.20. The fixed comparison retains M1–M4/M8 and benchmarks, a separate M5 20% payment study, no M6 fit and one exploratory M7 pair. |
| [forecasting_interpolation.json](forecasting_interpolation.json) | Specifies exactly nine October 2025 macro estimates, their anchor months, weights, geography and information restrictions. |
| [forecasting_recent_windows.json](forecasting_recent_windows.json) | Defines the full-history, 60-month and 48-month comparisons. |
| [forecasting_tuning.json](forecasting_tuning.json) | Defines candidate dynamics, priors, seasonality, rate treatment, windows, validation and assessment. Read `tuned/config.json` in the run directory for the settings applied. |
| [forecasting_publication.json](forecasting_publication.json) and [forecasting_recent_publication.json](forecasting_recent_publication.json) | Identify the original reviewed files and locations. New runs do not republish evidence. |

See the [assumptions and failure register](../docs/forecasting_assumptions_and_failures.md)
for the methods and limitations. Native Stata execution remains unverified.

## Source and pipeline configuration

`pipeline.yaml` sets `source_refresh_failure_policy: retain_accepted_continue`
for an unfiltered refresh: failed sources retain readable accepted products,
eligible sources continue, and the combined candidate must pass validation.
Source-specific policies still determine how each successful input is updated.

| Files | Role |
|---|---|
| `sources.yaml`, `pipeline.yaml` | Provider acquisition contracts, named source groups, output paths, method settings, and refresh holds. |
| `variables.yaml`, `variable_metadata.csv` | General variable definitions and explicit unit/temporal classifications. |
| `variable_metadata_provenance.json` | Origin and review history of those classifications. |
| `geographies.yaml`, `la_zcta_reference.json` | Geography definitions; postal ZIP and Census ZCTA stay distinct. |
| `rent_control_policy_crosswalk.csv` | Policy scaffold; incomplete coverage does not authorize exact exposure estimates. |
| `nine_constructions.yaml` | Explicit source-table projections and row types for the combined nine-construction table; existing variable IDs and frequencies remain unchanged. |
| `version_a_*`, `version_b_*`, `version_c_*` | Separate benchmark and monthly finance contracts. |

These files affect computation, not just display. Version A files are checksum-frozen;
method changes require a documented version update and validation.

The `browser_preview` section in `nine_constructions.yaml` is presentation-only:
it declares the per-group sample limit, latest-first order, explicit missing-value
labels, and collapsed source/audit fields. Its source projections determine which
columns belong in each view; applicable all-null measures remain visible. It does
not change the combined-table schema or any housing calculation.

`pipeline.yaml` defines the `redfin` source group for `--source redfin`: it selects
both county and ZIP sources. Group selection preserves each source's validation
and refresh holds; it does not change observations or source definitions.

The `zillow` group selects the four active county/ZIP ZHVI and smoothed-SA ZORI
sources. `source_history_update_policies` sets each to
`latest_verified_history`. The ordinary integrated refresh applies a complete
release to each source after checking `zillow_history_guards` against the
prior DuckDB facts. The [method guide](../docs/source_definitions_and_methods.md#zillow-full-history-refresh)
explains coverage changes and rollback.

No source group is needed for the normal all-source command. Both
`run_pipeline.py --stage refresh` and `run_system_refresh.py` select every enabled
general source and apply each source's configured update policy automatically.
The all-source workflow retains accepted data for held/manual/failed sources and
reports those actions while eligible sources continue. The integrated runner
also rebuilds B and adds or validates a C cutoff with accepted county Zillow
history. The Version A benchmark stays frozen. See the
[finance input rules](../docs/housing_finance_versions.md#routine-refresh).
Targeted source groups still require every selected source to pass its checks.

The `homelessness` source group selects `hud_pit_coc_2007_2025`,
`ca_hdis_system_performance`, `lahsa_pit_coc_2026`, and
`hsh_county_quarterly_reports`; `homelessness_supplement` selects the latter three.
The county report source selects only newly engaged unsheltered people, interim
entries/enrollment and permanent-housing exits/placements. It has no analytical
IDs; native selected flows have a separate field dictionary. The PIT source contracts reuse
existing annual PIT IDs. LAHSA supplies the verified full 2026 CA-600 summary;
HDIS retains every provider metric in native database tables and maps only two
PIT measures into a separate reconciliation table. Canonical facts prefer HUD
over LAHSA, preserve HUD's excluded-count nulls, and omit HDIS because a reporting
column does not establish its underlying count year. Quarterly API publication
does not authorize quarterly PIT variables. See the
[source methods](../docs/source_definitions_and_methods.md#homelessness-supplemental-sources).

The
[full-project collaboration workflow](../README.md#collaborate-on-the-full-project)
uses Git for code and tracked metadata, separately provisioned working data,
and local builds of the actual DuckDB database. Credentials stay outside YAML
and tracked project files.

## Static viewer publication contract

[static_browser.yaml](static_browser.yaml), used by `run_static_browser.py`, explicitly
selects all 23 existing browser-catalog datasets, structured HDIS/HSH supplements,
and their source dependencies.
Its exclusion contract removes eight HUD-USPS and three BAA10Y variables from
public outputs, including the two BAA10Y columns in the macro panel. This is a
publication scope, not a new ingestion or economic-method configuration.
Keep restricted HUD-USPS detail and Moody's-derived BAA10Y out of public data
and public source metadata; adding a dataset requires reviewing
its source terms, dependencies, provenance, and export tests.

The package retains the existing variable definitions and all published
frequency/geography distinctions. Its generated transformation log records
`static_browser_presentation_export_v2`, the serialization step. Build metadata
does not replace provider vintage or retrieval metadata. See the
[free hosted viewer guide](../docs/query_and_export_commands.md#free-hosted-viewer-trial)
for generation, upload limits, and update instructions. The export includes
general long observations and finance A/B/C alongside wide panels; retain
estimate variants and all information-cutoff vintages in their own rows.
HDIS/HSH source-record exports use their documented fields, without assigning
new analytical variable IDs or inferring ambiguous dates and geography. HDIS
PIT comparisons remain separate from canonical CoC controls.

The `nine-constructions` entry opts into `include_chart_series` and names the
fixed chart availability dictionary. This exports a navigation index of actual
numeric coverage by measure, place, row type, and regime identifiers. It does
not aggregate observations or substitute a county value for a ZIP value.

[Project tutorial](../README.md) · [Build and refresh guide](../docs/database_build_and_refresh.md)
