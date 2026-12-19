# Verification tests

`test_revision_report.py` compares historical corrections, missing values,
new periods, derived products and IRS attribution across database snapshots.
`test_irs_historical_refresh.py` checks paired archive acquisition.
`test_irs_migration.py` reconciles the two signed inputs, source files and
database tables. `test_bps_revisions.py` covers rolling and quarterly checks,
partial retries and protection of the reviewed county file.

`test_one_click_forecasting.py` checks the [single forecasting entry point](../c_modeling/c0_one_click.py),
including observed coverage, stage order, isolated output folders, failure
handling and the Stata file map. `test_rerun_tuned.py` checks that C2 uses
one configuration for all five tuning steps. The tests substitute the
long-running fits and keep their data in temporary fixtures.

`test_workspace_recovery.py` covers complete missing-file inventory, verified
DuckDB-to-Parquet recovery, no-overwrite and concurrent-writer protection,
pending checkpoints, raw-path protection, and incomplete-versus-complete QA.

`test_version_a_freeze.py` verifies all 18 accepted Version A checksums.
`test_version_a_clone.py` checks that Git includes the benchmark while other
generated data remain ignored, and that staging and fresh checkouts preserve
every frozen byte under Windows and macOS/Linux newline settings. These tests
protect the clone/pull workflow without changing the freeze manifest or using a
database snapshot.

Transformation-audit tests cover stage ownership, immutable events, original
timestamps, exact replay, historical import, deterministic current pointers,
failed-source attempt history, atomic candidate acceptance, audit/data agreement,
interrupted mirror recovery, publication locks, and legacy migration without
changing canonical observations. Integrated finance tests verify that QA failure
preserves the previously accepted database and audit, restores accepted generated
finance inputs, and blocks refresh after an abrupt process exit leaves a pending
checkpoint. The guards run while holding the publication lock. On Windows use a short
temporary path, for example `--basetemp output/pt_audit`, to avoid OS path limits.
Source checkpoint tests cover interrupted same-shape replacements, rejected
combined builds, accepted-publication proof, and reverse-order whole-run recovery
of shared working files without changing raw archives.

`test_model_scorecard.py` protects score reconciliation, matched comparisons,
eligibility and frozen selections. `test_model_freshness.py` protects completed
month endpoints, missing-input handling, benchmark sample constraints and
provenance/date distinctions. Selective publication tests also ensure untouched
published evidence is checksum-verified without rereading unrelated live sources.

`test_forecasting_publication.py` protects the reviewed current evidence
publication: missing inputs preserve an earlier delivery, database/path escapes
are rejected, and published bytes match the checksum manifest. Native handoff
tests also verify that current ZIP jobs match the selected-model map; they do
not execute Stata. The univariate backtest checks use the live DuckDB when
available and compare the forecasts with an independent calculation.

October 2025 interpolation tests cover the nine-cell whitelist, midpoint formula,
immutable canonical observations, stale-source rejection, future-anchor prevention,
geographic controls, exact paired comparisons, retained unstable errors, current
stability decisions, sparse twelve-month inventory evidence and optional-layer
structural QA. The interpolation step in C2 must preserve the fixed results
from the same run.

`test_finalization.py`, `test_final_county.py`, `test_final_m7.py` and
`test_final_operational.py` verify posterior
math, own-model benchmark dynamics, validation-only ranking, strict calendar and
provenance rules, the one-pair debt scope, current-use fallback and native input
contracts. Stata-specific legacy and tuned contract tests now live under
[`stata/tests/`](../stata/tests/), with usage in the [Stata guide](../stata/README.md).
Run `python -m pytest tests stata/tests` to include both suites. Static Stata
checks do not imply native compilation or execution.

`test_zillow_refresh_cli.py` covers the four-source Zillow group and its routing
through the existing general and integrated refresh commands, including strict
clean verification, rejection of date bounds that would truncate accepted
history, and intentional preservation of finance B/C with both skip flags.
`test_refresh_sources_isolated.py` covers independent all-source refresh,
restoration after source failures, retention of accepted inputs, and the complete
source report. Integrated refresh tests cover automatic B/C updates,
explicit skips and code-2 completion with pending
actions. `test_finance_nmdb.py` checks official quarterly coverage, immutable
archiving, offline fallback and checksum failures for B's NMDB input.

The Week 1 forecasting tests verify calendar and provenance checks, recursive
forecasts, common evaluation samples, validation-only selection, and agreement
with an independent calculation on the provisioned database.

`test_payment_bvar.py` verifies the focused M5 revision's information cutoff,
calendar-gap rejection, proportional-payment equivalence, rank-failure handling,
training-period arithmetic and read-only DuckDB/provenance extraction. Synthetic
unit-test fixtures are isolated from the actual source database.

Checks acquisition, source cleaning, identifiers, formulas, missingness, geography,
frequency, provenance, finance vintages, query/export behavior, and structural QA.
Combined nine-construction checks also cover source-row reconciliation, retained
nulls and diagnostics, row-type keys, variable applicability, and filtered exports
without geographic copying or quarterly-to-monthly expansion.
Browser category checks cover subject labels, finance/scenario/regime families,
and unchanged variable choices and metadata when the picker is grouped.
`test_data_browser_preview_ui.py` runs the local browser's actual JavaScript with
mock API responses. It protects row-type switching, applicability-aware null
labels, retention of all-missing measures and leading-zero ZIPs, full filtered
coverage counts/date tooltips, complete keyboard-accessible long source fields,
unchanged download filters, and invalidation of stale preview views.

Homelessness tests cover exact HDIS response archiving, verified archive reuse,
provider schema and complete-period checks, duplicate native geography keys,
dictionary coverage, and preservation of `N/A` without ZIP/county broadcasting.
LAHSA checks validate the PDF population, CA-600 exclusions, footer dates,
component totals, January count-period context, and the unchanged three PIT IDs.
Integration checks exercise physical native/dictionary DuckDB tables and
canonical HUD-before-LAHSA selection, retaining HUD nulls and keeping HDIS
reporting-period observations out of canonical facts. Controlled fixtures verify
behavior; production availability is established by actual manifests and QA.

County quarterly-report tests cover archive pagination, observed official PDF
links, immutable/checksummed downloads, retryable partial acquisition, native
text/table extraction as an internal cache, selection of only the three requested
flow families, rejection of unrelated metrics, physical DuckDB registration,
removal of broad payload tables and source-cell/provenance reconciliation.
No selected flows become PIT stock facts.

`test_redfin_archive_summary.py` contains eight cases for streaming national
archive coverage in 100,000-row chunks. They preserve the full-archive row count,
date extrema, provider-update maximum, and whole-column date-format semantics
across chunk boundaries, without filtering geography or property type. They also
cover ZIP CSV and county gzip/TSV inputs, absent dates, empty archives, and error
notes for missing or corrupt files; partial reads cannot become successful
coverage reports. This changes memory use, not the archived bytes or observations.

`test_zillow_latest_history.py` checks that the four active Zillow sources
replace every in-scope month with values and provenance from one verified
release. It covers revisions, backfills, published nulls, ZIP additions and
omissions, archive checksums, coverage limits, transformation events, and
Parquet round trips. Rejected releases must leave the prior file intact.
`test_zillow_history.py` covers the DuckDB baseline and approved geography
registry. The append-only tests exercise legacy compatibility for older
configurations. The current project selects `latest_verified_history`.

Run from the project root:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests
.\.venv\Scripts\python.exe run_pipeline.py --stage validate
```

Run these checks before the final metadata review and commit because validation
regenerates tracked `metadata/source_coverage.csv`. Review and commit intended
metadata updates with the code changes. Each provisioned working project runs
the relevant local build and validation after pulling accepted changes.

Some tests use temporary fixtures; integration tests require the corresponding
local database and data products. A clone without observations is not a fully
provisioned integration-test workspace. Tests must not substitute invented data
for missing production observations. Keep failures visible and investigate them.

## Static viewer verification

The static viewer's publication checks verify the explicit allowed scope,
output containment, identifier strings, unchanged values and nulls, retained
definitions/provenance, and asset-size limits. Compare representative generated
rows with the existing query layer, including mixed row types in the nine
constructions. Fixture tests do not establish the current production row counts.

`test_static_browser_ui.py` exercises the actual JavaScript exports through Node:
leading-zero place identity, null versus zero, inclusive dates, variable
projection, mixed-row applicability, CSV escaping, duplicate-date chart
rejection, and gaps between reported periods. These eight tests use labeled
synthetic fixtures and skip when Node is unavailable; they do not replace
browser or deployed-site checks.

`test_static_browser_full_ui.py` adds eight tests for long-observation variable
and source/vintage filters, scenario row keys, native source-record fields,
partition selection, lazy file loading, native series frequency, and mixed
geography metadata. Both files import the actual JavaScript module and use
synthetic fixtures: 16 frontend tests in total, with no production observations
fabricated for testing.

`test_static_browser_preview_ui.py` exercises the preview interaction with a
controlled DOM and deferred data responses: immediate results focus, incremental
rows, provisional versus final counts, and cancellation/error feedback. Live
browser verification also checks that the preview appears within the viewport.

`test_static_browser_chart_ui.py` checks linked chart choices and actual chart
events, including county-only measures, compatible row types, regime identifiers,
and isolation from table selections. Exporter tests check that chart availability
counts preserve applicability, numeric zero, missing values, and place identifiers.

Run the full `pytest` suite and `run_pipeline.py --stage validate` before
publication, then verify the generated viewer in a browser: dataset selection,
date/place/variable filters, empty results, CSV and definition downloads, and
responsive layout. Check the actual deployed address separately. A generated
folder or passing local test alone does not establish successful deployment.

[Project tutorial](../README.md) · [Build and refresh guide](../docs/database_build_and_refresh.md)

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
