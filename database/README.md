# Local DuckDB query database

`analytics.forecast_input_imputations` is an optional, explicitly constructed
modeling layer for nine October 2025 unemployment/CPI cells. Official missing
values remain unchanged in clean tables and canonical facts. The layer stores
the two observed anchors and full source provenance. The
[forecasting workflow](../docs/forecasting_walkthrough.md) rebuilds and
verifies the layer against live facts when you run
`python c_modeling/c0_one_click.py` in the activated environment from the
repository root. Close open DuckDB sessions before starting the run.
See [the interpolation contract](../docs/forecasting_interpolation.md).

`housing.duckdb` is the integrated local database for direct DuckDB SQL analysis.
It also supports the optional Data Browser and query/export tools. It exposes
metadata, raw-manifest, clean, analytics, and quality schemas. It is a writable
local working database. Opening it does not contact providers.

The homelessness build includes the physical tables
`raw.ca_hdis_system_performance` (all provider location/metric/annual-text rows),
`metadata.ca_hdis_system_performance_dictionary`, and
`metadata.homelessness_source_metric_mapping`. The HDIS normalized table
`clean.ca_hdis_system_performance` is for PIT reconciliation only.
`clean.lahsa_pit_coc_2026` contains the verified CA-600 summary using the three
existing PIT IDs. Canonical facts and `analytics.coc_annual_controls` prefer HUD,
then LAHSA only for absent HUD keys; they never fill HUD nulls with HDIS values.
The native HDIS tables are regenerated from archived inputs and recreated on
each build, so they are part of the database rather than an external audit file.
The [source methods](../docs/source_definitions_and_methods.md#homelessness-supplemental-sources)
explain why county/tract records and program flows are not equivalent PIT inputs.

County reports contribute `raw.hsh_quarterly_flows`, limited to newly engaged
unsheltered people, interim-housing entries/enrollment and permanent-housing
exits/placements, plus the minimal `raw.hsh_quarterly_reports` provenance index.
`metadata.hsh_quarterly_report_dictionary` defines these selected native fields.
Original source labels, reporting periods, program scope, units and geography
remain distinct. Report tables do not add analytical IDs or replace PIT stocks.
Use [the county-report SQL examples](../sql/hsh_quarterly_reports.sql) to inspect
selected flow coverage and source evidence. The
report number identifies its listing page; distinct PDF checksums distinguish
documents from repeated cross-links and overlapping attachments.
Full PDF text, generic cells, unrelated measures and OCR payloads are excluded
from active database tables, including after incremental registration.

The graphical DuckDB workflow can create `sql_workspace.duckdb` in this folder
for notebook storage while attaching `housing.duckdb` read-only. That workspace
file is also local and excluded from Git; it contains UI work, not a second copy
of the housing observations. See the SQL guide's graphical-interface section.

The actual database file is excluded from Git, as are raw archives, generated
data, benchmark inputs, and local raw-file manifests. Each person needs the
complete working project: the Git checkout, this database, permitted archived
and manual inputs, and matching provenance and frozen-finance files. Required
QA evidence includes `output/qa/hsh_quarterly_reports/inventory.json`. Provision
these working files separately from the maintainer, preserving their relative
paths and checksums; see [database setup](../README.md#3-get-a-local-database) and
[build prerequisites](../docs/database_build_and_refresh.md#what-a-rebuild-requires).
A new clone cannot recreate the maintained database through an all-source
refresh alone. In particular, the integrated refresh requires an existing
database and verifies the frozen Version A inputs before acquisition.

Confirm `database/housing.duckdb` exists before opening it: a nonexistent path
can cause DuckDB to create an empty database. From the project folder, use the
direct writable CLI command for your computer.

**Windows PowerShell:**

```powershell
Test-Path -LiteralPath .\database\housing.duckdb
.\.venv\Scripts\duckdb.exe .\database\housing.duckdb
```

The first command must return `True` before running the second.

**macOS/Linux Terminal:**

```bash
ls -l database/housing.duckdb
.venv/bin/duckdb database/housing.duckdb
```

The first command must find the file before running the second. These commands
open the actual working database without a read-only flag. Exit with `.quit`.
See the [DuckDB SQL guide](../docs/duckdb_sql_guide.md) for queries.

The [full-project collaboration workflow](../README.md#collaborate-on-the-full-project)
uses normal Git pull, code/SQL contributions, validation, and commit/push or pull
requests. Git does not synchronize local SQL edits or merge database files.
Put reproducible changes in code or SQL so each complete working project can
apply them. A documentation-only pull needs no data refresh. For methods or data
changes, use the appropriate [build or refresh command](../docs/database_build_and_refresh.md#choose-the-right-refresh-command)
with the complete required inputs and then validate the result.

Before any database update, preserve local work, exit DuckDB and other database
connections, close the old Data Browser tab, and stop its server with **Ctrl+C**
in the terminal. A remaining WAL belongs with its database for recovery; do not
delete it to bypass access checks. After a successful update, reopen the Data
Browser with `run_data_browser.py --open-browser` using the
[Windows or macOS/Linux launcher command](../docs/query_and_export_commands.md#after-a-database-refresh),
and use the newly opened page for **Preview data** and a new CSV download.
Licensed source detail retains its access and export restrictions; provisioning
a working project does not change those permissions.

[Project tutorial](../README.md) · [Build and refresh guide](../docs/database_build_and_refresh.md)
