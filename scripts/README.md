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
| `normalize_workbook_theme.py` | Normalize workbook theme display names without changing cell values. |
| `report_authoring/` | Document-building and rendering helpers, described below. |

Refresh helpers do not by themselves publish a complete database. Audit outputs
are evidence, not replacement observations. Preserve these scripts even when they
are invoked manually instead of by the main runner.

## Optional document tools

The [Week 1 answer builder](report_authoring/build_week1_answers.py) converts the
generated exercise Markdown and charts into the complete Word/PDF submission.
It requires optional `python-docx`, Node/Sharp and a document renderer; see the
[forecast guide](../docs/forecasting_week1.md#reproduce-the-run) for the command.

[SofficeWordBridge.cs](report_authoring/SofficeWordBridge.cs) is a Windows Word-to-PDF
bridge requiring installed Microsoft Word. Its compiled `soffice.exe` is retained
locally and excluded from Git; it is not a LibreOffice installation.

These helpers are not part of data refresh. Use a new output filename to preserve
an earlier report. Historical workbook authoring scripts, when locally present,
also remain preserved; new reports belong under `output/`.

[Project tutorial](../README.md) · [Build and refresh guide](../docs/database_build_and_refresh.md)
