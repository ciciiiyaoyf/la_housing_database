# Python source

`common/transformation_log.py` records immutable events and stage-owned current
pointers, routes pending runs to audit staging, and recovers legacy evidence.
`common/audit_publication.py` validates and embeds the audit in candidate DuckDB,
preserves publication history, and verifies/recovers CSV mirrors. All refresh CLI
selections use `refresh_all.py`; `system_refresh.py` publishes a second candidate
only when finance products are rebuilt. Source checkpoints restore current
pointers after failure while retaining recorded attempt history.
`common/source_checkpoint.py` and `common/finance_checkpoint.py` retain durable
working-file backups and block uncommitted interrupted builds from being reused.
Source recovery restores a whole run in reverse order; accepted database
publication history is the proof that a pending run committed.

`forecasting/model_scorecard.py` reconciles saved predictions and metrics into
selected-model, candidate, paired post-gap, and financing RMSE/MAE tables.
`forecasting/model_freshness.py` audits actual inputs in a read-only DuckDB
transaction, separates saved training from current availability, excludes
unfinished monthly observations, and joins verified provider schedules.
Run both with `python run_model_scorecard.py`; neither fits models nor refreshes
or changes observations. Definitions and limitations are in the
[scorecard guide](../docs/model_selection_accuracy_and_freshness.md).

The `forecasting/interpolation*.py` modules implement the separately authorized
October 2025 macro-input layer, county/ZIP current reruns, paired fallback
comparisons, sensitivity diagnostics and native input/evidence exports. Only nine
macro cells may be constructed; original observations are unchanged. The shared
forecast kernel remains unchanged. See [the method guide](../docs/forecasting_interpolation.md).

`run_final_forecasting.py` uses `forecasting/final_core.py`, `final_zip.py`,
`final_county.py`, `final_m7.py`, `final_operational.py`, `finalization.py` and
`final_evidence.py` for frozen research comparisons, live input reconciliation,
one debt sensitivity, transparent current-use fallbacks, Stata exports and the
numeric evidence tables. See `docs/forecasting_finalization.md` for scope and limitations.

`run_recent_forecasting.py` is a separate live-DuckDB experiment using
`forecasting/recent_run.py`, `recent_windows.py`, `recent_finance.py` and
`recent_summary.py`. The separate `recent_evidence.py` reduces saved, verified
results to fixed-cohort joint model/window rankings and preserves validation
selection separately from retrospective later rankings. It compares full, capped 60-month and capped 48-month
training histories while retaining the existing lag, prior, transforms and
minimum sample. Eight recent validation origins choose the family/window;
four later assessment origins do not rerank it. Exact starts, source lineage,
failures and current feasibility remain explicit. See the
[recent-training method](../docs/forecasting_recent_windows.md) and
[field dictionary](../metadata/recent_forecast_dictionary.csv); this run does
not overwrite the published frozen results. Run the full test suite and
`python run_pipeline.py --stage validate` before declaring a rerun complete.

This package acquires official data, normalizes observations, builds analytical
tables, materializes DuckDB, validates results, and serves queries. Run the root
entry points from the project directory. A fresh clone contains code and metadata,
not a ready-to-query database.

## Entry points and data flow

- [run_forecasting.py](../run_forecasting.py) runs the separate univariate
  regression/teaching harness, not the current selected-model workflow. Its old
  published results are retired to the ignored local archive and Git history.
  Within `forecasting/`, `data.py` verifies monthly facts and source lineage,
  `models.py` fits and iterates univariate models, `week1.py` evaluates common
  historical targets and exports numerical accuracy/selection tables.
  Document composition, narrative exercise answers and report figures are excluded.

- [run_payment_forecasting.py](../run_payment_forecasting.py) runs the focused LA
  M5 revision in `forecasting/payment_bvar.py`. It reads the live DuckDB, estimates
  separate 20%-down and 10%-down BVARs against matched core/rate/underlying-price
  controls, and exports provenance, training dates, failures and accuracy. It does
  not import the legacy archive-expanded experiment or modify source observations.

- [run_pipeline.py](../run_pipeline.py) calls [pipeline.py](pipeline.py) for
  discovery, download, clean, harmonize, database, validation, catalog, and export stages.
  Its unfiltered `--stage refresh` uses [refresh_sources.py](refresh_sources.py)
  to refresh sources independently, restore accepted generated products on a
  source failure, and retain held/manual sources with explicit actions. Normal
  source rules and the four Zillow append-only policies run together. The
  combined candidate database must pass QA before replacing the live database;
  unresolved retained-source actions produce exit code 2. Targeted source/group
  refreshes retain strict failure behavior.
- [run_system_refresh.py](../run_system_refresh.py) calls [system_refresh.py](system_refresh.py)
  for the general refresh and integrated finance checks, preserving frozen Version A.
  It accepts a validated general refresh with retained-source actions and keeps
  those actions visible. With append-only county Zillow configured, it retains
  finance B/C and reports that their raw-file loader needs adaptation; eligible
  finance builds otherwise follow their existing rules.
- [run_version_a.py](../run_version_a.py), [run_version_b.py](../run_version_b.py), and
  [run_version_c.py](../run_version_c.py) expose the separate finance pipelines.
- Direct SQL analysis reads the existing database through DuckDB; follow the
  [DuckDB SQL guide](../docs/duckdb_sql_guide.md).
- [run_query.py](../run_query.py) and [run_data_browser.py](../run_data_browser.py)
  provide optional filtered exports and browser downloads from that database;
  they do not fetch new provider releases.
- [browser_categories.py](reporting/browser_categories.py) organizes the browser's
  variable picker using existing domains and explicit finance, scenario, regime,
  and nine-construction families. These display categories do not rewrite the
  variable dictionary, query filters, observations, or export definitions.
- `run_pipeline.py --stage nine-constructions` builds, registers, and exports the
  combined nine-construction table from five accepted final products. The union
  retains monthly and quarterly row types, source keys, applicability, and
  diagnostics; it performs no new geographic allocation or frequency conversion.

The general path is official files → immutable `data/raw/` → `data/clean/`
observations → `data/final/` tables → local DuckDB → SQL analysis or optional exports. Configuration
defines contracts; `metadata/` records provenance, variables, models, and transformations.

For the four active Zillow sources, `cleaning/zillow_history.py` also reads the
accepted observations and approved geography registry from the existing live
DuckDB before cleaning. `cleaning/zillow.py` preserves every accepted row,
including nulls and original provenance, and appends later calendar dates per
source/variable/geography series. A new approved geography starts only after the
source-wide accepted endpoint; missing provider geographies keep their accepted
history. Overlapping provider revisions and backfills remain in immutable raw
archives and do not replace accepted observations. The policy is configured in
`config/pipeline.yaml` and recorded as
`zillow_preserve_history_append_new_months_v1` in the transformation log.
An absent database or absent accepted source history stops cleaning and requires
explicit provisioning or restoration of the accepted working state; the latest
raw file is not a substitute for that history.

This policy covers the general Zillow clean/fact/panel path. Finance B/C still
load a selected county-Zillow raw snapshot directly in
`housing_finance_monthly/pipeline.py`; the append-only update does not rebuild
those products. Changing their input selection and per-row lineage is separate
work, so a whole-project finance rebuild must not be described as implementing
the general Zillow history-preservation policy.

The homelessness adapters in `ingestion/hdis.py` and `ingestion/lahsa.py` archive
official public API responses and the verified full CA-600 PDF. Their matching
cleaners retain existing PIT IDs. HDIS also writes all provider-wide rows and
dictionary definitions to `data/interim/` for physical DuckDB tables; program
metrics do not become new analytical IDs. `harmonization/build.py` chooses HUD
before LAHSA at each PIT key, retaining HUD nulls and excluding HDIS from canonical
facts. `validation/homelessness.py` checks native/clean reconciliation, provenance,
geography, frequency, source selection, and preservation of missing values.

`ingestion/hsh_reports.py` follows every published county archive page and PDF
link, preserving exact downloads and discovery evidence. `cleaning/hsh_reports.py`
supplies an internal parser cache; `cleaning/hsh_selected_flows.py` retains only
the three requested engagement, interim-entry and permanent-housing flow families
with source labels and provenance. `database/hsh_reports.py` registers selected
flows and minimal report provenance, removing legacy broad payload tables.
`validation/hsh_reports.py` reconciles selected data against the source evidence.
These records bypass canonical fact construction. `cleaning/hsh_ocr.py` and the
Windows OCR helper are optional diagnostic tools, not active database outputs.

## Module map

| Module | Main files and responsibility | Inputs and outputs |
|---|---|---|
| [ingestion](ingestion/) | [download.py](ingestion/download.py), [refresh.py](ingestion/refresh.py): official acquisition, immutable archives, strict freshness checks; provider-specific adapters handle special sources. | Configured endpoints or official local files → archives, manifests, refresh reports. |
| [cleaning](cleaning/) | [runner.py](cleaning/runner.py) dispatches source parsers; [common.py](cleaning/common.py) defines the observation contract. | Archived vintages + provenance → source-specific clean Parquet and transformation records. |
| [geography](geography/) | [build.py](geography/build.py), [zcta_reference.py](geography/zcta_reference.py), [comparable_counties.py](geography/comparable_counties.py): identifiers and explicit geographic universes. | Configured references + observed keys → geography/crosswalk tables and validated scopes. |
| [features](features/) | [derived.py](features/derived.py), [comparable_counties.py](features/comparable_counties.py), [market_regimes.py](features/market_regimes.py), [macro_financial.py](features/macro_financial.py): formulas, scenarios, fixed models, sparse macro controls. | Clean frames + explicit parameters → derived frames and versioned model/reference parameters. |
| [harmonization](harmonization/) | [build.py](harmonization/build.py): `build_analytical_outputs()` assembles the fact, panels, controls, regimes, and scenarios. | Clean observations + feature/geography contracts → final Parquet and transformation log. |
| [benchmark](benchmark/) | [pipeline.py](benchmark/pipeline.py), [build.py](benchmark/build.py), [finance.py](benchmark/finance.py): native-frequency Version A; source adapters, schema, and QA remain separate. | Official finance inputs → benchmark clean files, benchmark observations, manifests, and QA. |
| [housing_finance_monthly](housing_finance_monthly/) | [pipeline.py](housing_finance_monthly/pipeline.py), [retrospective.py](housing_finance_monthly/retrospective.py), [realtime.py](housing_finance_monthly/realtime.py): monthly Versions B/C with source, schema, QA, and metadata helpers. | Frozen A anchors + eligible inputs → paired observations/lineage, manifests, completion markers. |
| [database](database/) | [build.py](database/build.py), [housing_finance.py](database/housing_finance.py), [variable_metadata.py](database/variable_metadata.py): DuckDB materialization and labeled views. | Accepted Parquet + metadata + SQL definitions → clean, analytical, metadata, provenance, and quality relations. |
| [reporting](reporting/) | [query.py](reporting/query.py), [data_browser.py](reporting/data_browser.py), [export.py](reporting/export.py), [catalog.py](reporting/catalog.py), [system_inventory.py](reporting/system_inventory.py): filtering, downloads, catalogs, and inventories. | Local database/configuration → metadata workbooks/CSVs, user exports, and browser responses. |
| [validation](validation/) | [qa.py](validation/qa.py), [macro_financial.py](validation/macro_financial.py): structural, arithmetic, geography, and coverage checks; finance modules add dedicated QA. | Materialized data + contracts → local QA/coverage reports and DuckDB quality tables. |
| [common](common/) | [config.py](common/config.py), [io.py](common/io.py), [logging.py](common/logging.py), [variable_metadata.py](common/variable_metadata.py): shared configuration, file/provenance helpers, logging, and labels. | Configuration/manifests/frames → validated objects, registry enrichment, and explicit metadata updates. |

## Rules that cross module boundaries

- Raw files are immutable; retain source filenames, retrieval times, vintages, checksums, and geography. Credentials stay outside recorded configuration and URLs.
- Preserve missing values and exact calendar lags. ZIPs, ZCTAs, county portions, and broader geographies are distinct; never substitute or broadcast observations silently.
- Frequency conversion is source-specific. Redfin ZIP windows overlap; annual controls stay labeled; GDP remains quarterly; active rent ingestion uses smoothed, seasonally adjusted ZORI only.
- Ordinary refresh does not refit frozen models or rewrite frozen Version A. Version B publishes a complete retrospective pair atomically; Version C appends cutoff vintages excluding future information.
- Missing compatible finance inputs leave canonical targets null. Scenarios stay labeled, and panel features need not also be fact-table rows.
- Unit/temporal enrichment does not rescale values or select aggregation rules. Structural failures stop validation; plausible economic outliers remain review warnings.
- Licensed HUD USPS archives/derivatives stay access-controlled under `data/restricted/`. The local database may contain restricted records; ordinary public exports reject them.
- Contributors use the full working project and actual writable DuckDB through
  Git and CLI workflows. Git does not transfer ignored databases, source archives,
  or generated build inputs; provision them separately and use the supported
  local rebuild/refresh process.

## Static viewer delivery

The local `reporting/data_browser.py` preview groups the nine-construction product
by its configured native row types and samples the latest rows of each group.
Column inclusion follows the source schema, not nonmissing counts. The read-only
response carries row counts, measure applicability, and source-field visibility
metadata; query/export filters and stored values are unchanged. The response
fields are defined in [the preview dictionary](../metadata/data_browser_preview_dictionary.csv).

`run_static_browser.py` invokes [reporting/static_browser.py](reporting/static_browser.py)
for the public viewer: the 23 local-catalog datasets (general observations,
finance A/B/C, housing/control panels, regimes, scenarios, and nine constructions)
plus structured HDIS/HSH supplements with their existing field dictionaries.
It reads the existing DuckDB/query metadata, serializes selected rows without
changing values or nulls, and produces a new standalone `site/` folder under
`output/public_browser/`. The browser performs viewing/filtering against those
published files; it does not call the local Python API or query a live DuckDB.

The publication contract uses explicit dataset/source allowlists, preserves
identifier strings and source context, and emits variable definitions,
dependency-source provenance inventories, checksums, and a packaging
transformation log. This delivery does not change the underlying variable
dictionary or economic methods. Regenerate and deploy after a validated
working-data refresh; no provider refresh occurs when the site is opened.
HUD-USPS and BAA10Y observations/columns are explicitly excluded from public
assets and associated source metadata; the working database remains unchanged.
Long observation exports retain variable identifiers, native dates/frequencies,
geography, provenance, and all finance estimate variants/information cutoffs.
See the [maintainer publishing guide](../docs/query_and_export_commands.md#free-hosted-viewer-trial).

See the [project README](../README.md), [DuckDB SQL guide](../docs/duckdb_sql_guide.md),
[optional CSV/export reference](../docs/query_and_export_commands.md),
[build and refresh guide](../docs/database_build_and_refresh.md), [data inventory](../docs/data_inventory_and_limitations.md),
[source methods](../docs/source_definitions_and_methods.md), [finance versions](../docs/housing_finance_versions.md),
and [county/ZIP indicator methods](../docs/county_and_zip_housing_indicators.md).

## December 2026 source-format compatibility

The December 9 refresh adds three narrowly scoped provider-format adapters.
Redfin ZIP accepts an exact 87-column `official_all_metrics_nsa_v4` contract and
requires every row to declare seasonal adjustment `false`. Existing metric
mappings and the versioned LA postal ZIP filter are retained; added measures
remain raw-only. California FHFA purchase-only HPI accepts exact `indx_nsa` /
`indx_sa` aliases while rejecting ambiguous or missing columns. IRS migration
CSV decoding accepts UTF-8 with a byte-order mark and falls back to Latin-1 for
legacy files. Raw archives are unchanged. Configuration, variable notes and
transformation logs describe these adapters; focused tests protect all three.
The source refresh audit and before/after coverage are in
`output/refresh/2026_12_09/`. A format adapter does not waive source coverage
checks. The later county successor adapter is described below.

## Redfin county successor migration

County downloads resolve both monthly CSV products through the public index and
preserve original bytes inside an immutable bundle. The cleaner selects explicit
NSA calendar-month observations and replaces full history, with separate frozen
normalization v2. County-only and combined Redfin refreshes validate a candidate
DuckDB before publication. Tests cover member provenance and checksums, calendar
windows, identifiers, missing values, independent release dates, duplicate keys,
inventory semantics, percentage conversion, and failure before publication.
See [the refresh contract](../docs/database_build_and_refresh.md#county-download-method-and-history-policy).

## Refreshed forecasting finalization (December 10)

The dated finalization now refits ZIP comparisons directly from live DuckDB,
reruns the eight-county comparison, refits the retained three-specification M5
design, and repeats the single M7 pair. It preserves old deliveries. Current
forecasts and March illustrations expose actual origins and missing-input blocks.
Regression tests protect revised-input sensitivity, no future-data leakage,
complete-history gaps, per-model stability, paired BVAR benchmark reporting,
M5 full-history reconciliation and native input contracts. Evidence exports
contain numerical outputs; Stata execution remains unverified.

## BVAR tuning (December 11)

`forecasting/tuning_core.py` prepares each training design once, then reuses
its likelihood for shrinkage/prior comparisons. It preserves the original
Minnesota kernel when seasonal indicators and rate differencing are disabled.
Monthly rate changes are percentage-point differences within the observed
window; predictions are accumulated back to rate levels. Housing and CPI use
100 times monthly log differences and are reconstructed in their original
units. Eleven monthly indicators use January as the reference and are excluded
from the companion-matrix stability calculation. The minimum response count
is still `max(36, number_of_regressors + 12)`, including seasonal regressors.

`forecasting/tuning_run.py` reads current DuckDB values/provenance, evaluates
the declared grid on validation only, checkpoints each geography, and then
refits frozen choices for later accuracy/current projections. The CLI wrapper
`run_tuned_forecasting.py` limits each worker's BLAS threads to one. Resume
validates code, configuration, panel, database identity and output hashes.
`tuning_selection.py` checks identical origins and observed targets, ranks
only validation scores, and separates the strict-stable BVAR policy from the
finite-only sensitivity and target-only benchmarks. `tuning_finance.py` treats
M5 separately, audits M6, and keeps M7's inadequate hindsight history unranked.
`tuning_evidence.py` exports paired numerical comparisons and configuration
counts; it generates no documents. Per-run dictionaries and transformation
logs accompany source lineage, settings, exclusions and actual training dates.
