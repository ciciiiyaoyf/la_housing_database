# Local DuckDB query database

`housing.duckdb` is the integrated local database for direct DuckDB SQL analysis.
It also supports the optional Data Browser and query/export tools. It exposes
metadata, raw-manifest, clean, analytics, and quality schemas. It is a writable
local working database. Opening it does not contact providers.

The graphical DuckDB workflow can create `sql_workspace.duckdb` in this folder
for notebook storage while attaching `housing.duckdb` read-only. That workspace
file is also local and excluded from Git; it contains UI work, not a second copy
of the housing observations. See the SQL guide's graphical-interface section.

The actual database file is excluded from Git, as are raw archives, generated
data, benchmark inputs, and local raw-file manifests. Each person needs the
complete working project: the Git checkout, this database, permitted archived
and manual inputs, and matching provenance and frozen-finance files. Provision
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
