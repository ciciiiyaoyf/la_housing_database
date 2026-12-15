# Metadata and audit evidence

In DuckDB, `metadata.source_registry.ingestion_status` and
`raw.file_manifest.ingestion_status` can record
`retained_from_accepted_database`. This identifies a historical file record
carried forward from the existing database because a retained fact still
references the exact source ID, vintage, retrieval time, filename and checksum.
The recorded path belongs to the original acquisition. Its presence in DuckDB
does not establish that an archive exists locally or that the source was updated.

`transformation_history.csv` preserves recorded and recovered execution events;
`transformation_log.csv` contains stage-owned current pointers. Their authoritative
accepted versions and publication history are physical tables inside DuckDB.
`transformation_publication.json` identifies and checksums the CSV mirrors.
See the [field dictionary](transformation_audit_dictionary.csv) and
[audit/repair guide](../docs/transformation_audit.md). Recovered legacy events keep
their original fields and unknown run/publication status. Git-transferred mirrors
describe the recorded database publication, not another collaborator's local DB.
The [migration receipt](transformation_audit_migration.json) documents the applied
legacy repair; its [verification record](../output/qa/transformation_audit_validation_2026_12_10.json)
records regression tests, database QA and unchanged canonical observations.

`model_scorecard_dictionary.csv` defines accuracy, sample-matching, fitted-period,
input-freshness, and provider-calendar fields. These are report fields, not new
source observations. The generated scorecard transformation log and manifests
record formulas, input hashes, audit time, and the unchanged selection policy.

`recent_forecast_dictionary.csv` defines the separate live-data experiment's
capped training windows, exact per-origin periods, validation-only ranking,
RMSE/MAE, later assessment and current-feasibility fields. See the
[recent-training method](../docs/forecasting_recent_windows.md). These fields
describe new research runs; they do not replace source observations or the
previously published frozen choices.
The same dictionary also defines the final fixed-cohort model/window report,
its separate validation and retrospective rankings, current-fit coverage, and
the configuration hashes that prevent reuse of mismatched stage evidence.
The univariate dictionary covers numerical model outputs. Document-only
formatting and descriptive prose diagnostics were removed with the document
generators; published historical artifacts remain unchanged.

`final_forecast_dictionary.csv` defines finalization transforms, priors,
validation choices, operational fallback, dates and uncertainty labels.
Each [forecasting run](../c_modeling/README.md) records source provenance,
input coverage and transformation logs under `fixed/` and `interpolation/`
inside its own `output/forecasting/run_<timestamp>/` folder. The separate
`forecast_interpolation_dictionary.csv` defines the nine constructed macro cells,
anchors, flags and information limits. Source observations are unchanged.
The reviewed Git-visible evidence and its checksum manifest are in
[`output/forecasting/current/`](../output/forecasting/current/).

Describes the data and preserves the evidence needed to interpret or reproduce it.
Some files are generated inventories; others are required model parameters or
provenance records. Do not treat this folder as disposable progress reports.

`data_browser_preview_dictionary.csv` defines the local browser's presentation
response, group counts, sampling, and null labels. These fields describe the
display of live DuckDB rows; they are not added economic observations. Existing
measure definitions and transformation audits remain authoritative for the data.

| Start with | Question answered |
|---|---|
| [data_dictionary.csv](data_dictionary.csv) | What does each variable mean? |
| [final_forecast_dictionary.csv](final_forecast_dictionary.csv) | What do current transforms, priors, selection rules, output roles and limitations mean? |
| [forecast_interpolation_dictionary.csv](forecast_interpolation_dictionary.csv) | How are the nine authorized macro estimates constructed and flagged without changing originals? |
| [week1_forecast_dictionary.csv](week1_forecast_dictionary.csv) | Definitions for the maintained univariate regression/teaching harness, not the current BVAR selection map. |
| [m5_payment_forecast_dictionary.csv](m5_payment_forecast_dictionary.csv) | What do the revised M5 payment inputs, separate 10%/20% variants, transformations, sample dates and forecast labels mean? |
| [system_variable_inventory.csv](system_variable_inventory.csv) | Which variables are materialized? |
| [analytical_dataset_inventory.csv](analytical_dataset_inventory.csv) | What tables, keys, and coverage exist? |
| [system_source_inventory.csv](system_source_inventory.csv) | Which providers and acquisition contracts supply them? |
| [source_coverage.csv](source_coverage.csv) | What periods have non-null data? |
| [data_gap_analysis.csv](data_gap_analysis.csv), [paused_variables_decision_register.csv](paused_variables_decision_register.csv) | What is absent, partial, or intentionally deferred? |
| [transformation_log.csv](transformation_log.csv) | Which transformations produced outputs? |
| [hsh_quarterly_report_dictionary.csv](hsh_quarterly_report_dictionary.csv) | Selected county-report flow fields and minimal report provenance; these do not add analytical variable IDs. |
| [nine_constructions_dictionary.csv](nine_constructions_dictionary.csv) | Which existing measure, construction, and row type each combined-table column represents. Use with `applicable_variable_ids` to distinguish inapplicable cells from missing values. |

The [county parameters](comparable_county_reference_parameters_v2.json) and
[ZIP regime model](zip_market_regime_model_v2.json) are frozen inputs to the
database build. The [indicator guide](../docs/county_and_zip_housing_indicators.md)
links to earlier versions recorded in the transformation history. Preserve
the Version A freeze checksums, B/C build manifests and source lineage.
Generated CSV/XLSX inventories describe their recorded build, not a live provider
connection. Local raw manifests and some run logs are excluded from Git.
`history/` holds superseded evidence, including the
[August 3 HUD-USPS build summary](history/hud_usps_official_rebuild_summary_20260803.csv).
These historical values must not be rewritten to describe a later build.

For an all-source refresh, `source_refresh_status.csv` records every selected
source under one run ID, including verified clean products and retained inputs
requiring action. Acquisition success alone does not mean the candidate database
was published; check `output/refresh/<run_id>/publication.json` and
`pipeline_run_log.csv` for that outcome. Status `completed_with_action_required`
means validated publication completed while some source updates remain unresolved.
The integrated `system_refresh_run_log.csv` also records `general_exit_code`,
`version_b_action`, `version_c_action`, and `action_required_detail`, distinguishing
rebuilt finance products from explicit skips or `retained_pending_input_policy`.
These are operational audit fields, not analytical variables or changed units.

The full working project needs matching source manifests, frozen-input records,
and provenance alongside the actual database and archives. Some of those files
are ignored by Git and must be provisioned with the data. Validation regenerates
tracked `source_coverage.csv`; review and commit intended coverage changes with
the corresponding code updates.

## Static viewer metadata

Each `run_static_browser.py` build writes presentation metadata alongside its
selected website data under `output/public_browser/<build>/site/`, not into the
raw archive. `metadata/<dataset>.variables.csv` retains the existing variable
definitions, table-column mappings, and method notes. Its
`delivery_transformation_id` and `delivery_note` describe serialization;
`static_browser_presentation_export_v2` adds no economic variable or formula.
It records long-row partitions, restricted-source selection, and explicit UTC
serialization of timezone-aware timestamps without changing the represented instant.

The package's `sources.json`, `metadata/<dataset>.provenance.csv`,
`manifest.json`, and `transformation_log.csv` record declared sources, available
source vintages/retrieval timestamps/filenames/checksums/geographies, and output
packaging evidence. Dependency-source inventories can include comparison-county
and national inputs and do not claim exact cell-by-cell lineage for constructed
measures. Original row provenance and variable methods retain their meaning.
The website build timestamp is separate from source retrieval time.

For the combined nine-construction table, the manifest also contains
`chart_series` availability records. The
[chart availability dictionary](static_browser_chart_dictionary.csv) defines
these presentation fields. Counts group existing applicable rows by variable,
place, geography, row type, and original regime identifiers. Chart menus use
groups with finite numeric observations; zero remains valid, missing values
remain missing, and precision-preserved text is not converted into a number.
The first/last numeric dates describe coverage rather than a continuous series.
This index changes navigation only; analytical definitions and exported rows
retain their existing methods.

The expanded publication scope is the existing 23-dataset browser catalog plus
structured HDIS/HSH supplements and their existing source-field dictionaries.
General and finance observation rows retain their original variable IDs,
estimate variants, and information-cutoff vintages. Public metadata and data
exclude the two restricted sources (`hud_usps_ncwm_quarterly`, `fred_baa10y`)
and their eleven variables; this does not remove them from the local dictionary
or database. Package definitions describe the published subset explicitly.
HDIS native metrics retain the provider's definitions; its PIT comparisons are
noncanonical. HSH source records retain report references and source-cell evidence,
without assigning analytical variable IDs to report fields. Finance records
retain `lineage_id`; exported source inventories do not replace full intermediate
lineage in the working project.
Supplement dictionaries keep native field definitions with delivery notes.
HDIS reconciliation field descriptions document the existing cleaner; its
native dictionary, existing PIT variable definitions, and metric mapping are
additional downloadable metadata files.

Regenerating the viewer reads the already maintained data and does not refresh
providers, alter dictionary economics, or publish a database snapshot. The
[free hosting guide](../docs/query_and_export_commands.md#free-hosted-viewer-trial)
explains the selected scope, provider attribution, and update process.

[Project tutorial](../README.md) · [Build and refresh guide](../docs/database_build_and_refresh.md)
