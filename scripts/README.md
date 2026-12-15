# Data access, maintenance, and audit utilities

Use DuckDB directly for viewing, retrieval, and modeling; the Data Browser is a
backup CSV interface. These scripts support data access, acquisition, verification,
and numeric evidence exports. Run them with the project Python environment; the
[project tutorial](../README.md) explains the main workflow.

| File or folder | Purpose |
|---|---|
| `repair_workspace.py` | List missing general analytical/source Parquets and supporting inputs together. `--apply --validate` restores missing files available as physical DuckDB tables, preserves existing files, and runs QA when final inputs are ready. Remaining issues appear in `output/qa/workspace_recovery_issues.csv`. |
| `repair_transformation_audit.py` | Inspect or apply legacy audit migration using actual Git history and accepted refresh evidence; `--recover-mirrors` restores the database's exact audit CSVs. `--recover-source-run RUN_ID` previews whole-run working-file recovery; add `--apply` to restore an uncommitted run. No downloads or forecast refits. |
| [load_model_data.py](load_model_data.py) | Primary DuckDB-to-pandas example: read [saved SQL](../sql/model_input.sql) through a read-only connection, preserving nulls and source values for later modeling. |
| `refresh_county_analytics.py` | Acquire and strictly clean the county/ZIP indicator inputs. |
| `refresh_macro_request.py` | Acquire and strictly clean the macro source contracts. |
| `report_macro_request.py` | Generate per-variable macro coverage and frequency-delivery evidence. |
| `audit_county_exact_sep22.py`, `audit_regimes_exact_sep22.py` | Independent formula, source, null-mask, and regime checks. |
| `audit_redfin_successor_csv_sep22.py` | Check successor Redfin files without accepting them into active history. |
| `data_browser.html` | The running browser interface; served by the reporting module. |
| `static_browser/` | Standalone public-trial viewer assets: `index.html`, `style.css`, and `app.js`. The static exporter copies these with selected generated data. |
| `hsh_ocr.ps1` | Optional diagnostic Windows OCR helper for image-only pages; its unreviewed text and coordinates are not loaded into the active database. |
| `normalize_workbook_theme.py` | Normalize workbook theme display names without changing cell values. |
| `publish_forecasting_evidence.py` | Copy only the reviewed current result/failure allowlist into Git-visible `output/forecasting/current/`, with checksums; never publish databases or raw panels. |

Refresh helpers do not by themselves publish a complete database. The
[model summaries](../c_modeling/c3_model_summaries.py) produce the forecast
scorecard and input audit during the full run. The publication helper
uses the dated [publication configuration](../config/forecasting_publication.json)
and verifies the checksums of any retained evidence. It does not automatically
pick up a new run.

### Repair and update the working project

Close all DuckDB sessions, including the browser, before running
`.venv/bin/python scripts/repair_workspace.py --apply --refresh-available`.
This opt-in online workflow restores missing generated products where possible,
checks for conflicting files and uncommitted runs, then invokes the integrated
refresh. Only missing public HDIS, LAHSA, HSH and Redfin ZIP inputs owned by
the active downloaders can be deferred to acquisition. The refresh adds
official vintages, rebuilds analytical outputs and validates a candidate before
publication. It then rechecks the published workspace. A failure can leave
source checkpoints for review. Check the printed error and
`metadata/source_refresh_status.csv` before retrying. Do not delete archives.
Run `.venv/bin/python run_system_refresh.py --report` to display the last
source failures and skipped updates without starting another refresh.
Ordinary provider failures allow later sources to run. Publication still
requires a usable version of each required input and passing structural QA.

If the three separate restricted HUD–USPS products are absent, a complete
set of stored tables verified against the accepted clean observations and
lineage stays inside DuckDB. The missing files remain visible in the report.
The tool never exports those detail tables. A partial or inconsistent set
blocks the update. A workspace with only a verified long series and no detail
tables keeps the series and reports the unavailable detail as a warning.
An unfiltered refresh without HUD credentials retains the
accepted series and reports the hold. Under the append-only Zillow policy,
the general refresh preserves accepted finance B/C observations and lineage
together even when local finance partitions are absent. These holds do not
establish current provider coverage. Exit 2 means validated with pending
actions, 1 means stop, and 0 means validated without pending actions.

### Run forecasts after a validated refresh

In the activated project environment, run `python c_modeling/c0_one_click.py`
from the repository root. The [forecasting walkthrough](../docs/forecasting_walkthrough.md)
describes input checks, estimates and reports. The printed
`output/forecasting/run_<timestamp>/` directory contains the complete
experiment. Inspect `tuned/summary/` for the tuning comparisons and
`scorecard/` for fixed-model accuracy and input dates.

### Local recovery without provider downloads

For missing local Parquets alongside an existing working DuckDB, close database
readers and run the following from the project root on macOS/Linux:

```bash
.venv/bin/python scripts/repair_workspace.py --apply --validate
open output/qa/workspace_recovery_issues.csv  # macOS: view the consolidated issues
```

On Windows use `.\.venv\Scripts\python.exe`; open the CSV in File Explorer.
Omit `--apply` for an inventory without restoration. Omit `--validate` to skip
numerical QA. Restoration copies stored versions, not newer provider releases.
It verifies schema, row counts and logical row fingerprints, then publishes each
missing file without overwriting. It never downloads data, changes raw archives,
rebuilds the database, or modifies observations or their source provenance.
Existing files that differ from DuckDB block restoration and remain untouched.
Pending source/finance checkpoints require their separate recovery workflow.

Each dated receipt under `output/qa/workspace_recovery_.../` contains the product
inventory, source table signatures, restored file checksums and unresolved issues.
Convenient summaries are `workspace_recovery_latest.json` and
`workspace_recovery_issues.csv` under `output/qa/`. This is a storage recovery
operation, not an analytical transformation; its receipt records the operation
without rewriting accepted transformation history. Optional validation uses the
ordinary QA, including its normal reports and DuckDB `quality` table updates.
Exit code 1 means unresolved errors/actions; code 0 means the requested checks
completed without errors. Warnings remain listed. Blocked or incomplete validation
never counts as a pass.

Raw/manual inputs, absent stored tables, frozen model artifacts and HSH evidence
bound to original file checksums require separate provisioning. The tool checks
manifest-referenced archive presence but does not rehash every raw archive or
verify all finance B/C prerequisites. Full QA can find further content errors
after blocking inputs are supplied. Git does not transfer these ignored inputs.

`data_browser.html` displays the local nine-construction preview as separate
native row-type views. It uses the server's schema-based columns and per-row
applicability to distinguish missing values from inapplicable measures. Wrapped
table cells and a source/audit-field toggle keep long provenance readable. View
switches do not enter download parameters or change the CSV's nulls and values.

Audit outputs
are evidence, not replacement observations. Preserve these scripts even when they
are invoked manually instead of by the main runner.

## Static viewer assets

`static_browser/` contains the website interface for the free hosting trial.
Build a complete deployable folder from the project root with
`python run_static_browser.py`; copying these source assets alone omits the
required generated data and metadata. The default destination is a new
`output/public_browser/<build>/site/` folder. Publish that complete folder with
Cloudflare Pages Direct Upload, then use the returned `pages.dev` address.
Generation does not itself deploy or refresh data.

The expanded viewer contract covers all 23 local-browser datasets plus structured
HDIS/HSH supplements, excluding
the eight HUD-USPS and three BAA10Y variables. It preserves existing values,
definitions, source nulls, identifier strings, estimate variants, and vintages,
and provides filters
and CSV downloads without a running Python server. Keep provider attribution
and methodology notes visible. See the
[free hosted viewer guide](../docs/query_and_export_commands.md#free-hosted-viewer-trial)
for publication, updates, scope exclusions, and the separate contributor workflow.

The nine-construction chart uses the manifest's `chart_series` coverage index
to link measure, place, row-type, and regime choices. Its selections are separate
from the table filters except for the shared date range. Unsupported combinations
are excluded from chart choices; exported observations are not changed.

Document-building and rendering code is excluded from this repository.
Finished reports remain under `output/`. The forecasting workflow produces
the numerical CSV/JSON evidence for review.

[Project tutorial](../README.md) · [Build and refresh guide](../docs/database_build_and_refresh.md)
