# Data access, maintenance, and audit utilities

Use DuckDB directly for viewing, retrieval, and modeling; the Data Browser is a
backup CSV interface. These scripts support data access, acquisition, verification,
and presentation. Run them with the project Python environment; the
[project tutorial](../README.md) explains the main workflow.

| File or folder | Purpose |
|---|---|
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
| `report_authoring/` | Document-building and rendering helpers, described below. |
| `publish_forecasting_evidence.py` | Copy only the reviewed current result/failure allowlist into Git-visible `output/forecasting/current/`, with checksums; never publish databases or raw panels. |

Refresh helpers do not by themselves publish a complete database. Audit outputs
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

## Optional document tools

The [univariate exercise answer builder](report_authoring/build_week1_answers.py)
supports the maintained regression/teaching harness. It converts newly generated
exercise Markdown and charts into Word/PDF; its old published scores have been
retired from the active Git tree.
It requires optional `python-docx`, Node/Sharp and a document renderer; see the
[forecast guide](../docs/forecasting_week1.md#reproduce-the-run) for the command.

[SofficeWordBridge.cs](report_authoring/SofficeWordBridge.cs) is a Windows Word-to-PDF
bridge requiring installed Microsoft Word. Its compiled `soffice.exe` is retained
locally and excluded from Git; it is not a LibreOffice installation.

These helpers are not part of data refresh. Use a new output filename to preserve
an earlier report. Historical workbook authoring scripts, when locally present,
also remain preserved; new reports belong under `output/`.

[Project tutorial](../README.md) · [Build and refresh guide](../docs/database_build_and_refresh.md)
