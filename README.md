# Los Angeles Housing Database

This project uses a local, writable **DuckDB database** for housing research and
forecasting across Los Angeles postal ZIP codes and eligible California counties.
GitHub contains the code, configuration, documentation, tests, and selected reviewed
results. The database and source archives must be provisioned separately.

[Set up the project](#start-here) · [Build and refresh DuckDB](docs/database_build_and_refresh.md) · [Query the data](docs/duckdb_sql_guide.md) · [Local browser](docs/query_and_export_commands.md#browser-downloads) · [Hosted viewer](#free-hosted-viewer-trial) · [Forecasting guide](docs/forecasting_walkthrough.md)

## Run all forecasts

After [one-time setup](docs/forecasting_walkthrough.md#2-prepare-the-project-once),
activate the project environment and close the data browser and other DuckDB
connections. From the repository root, run the **only forecasting command**.

```bash
python c_modeling/c0_one_click.py
```

[**C0**](c_modeling/c0_one_click.py) runs [three stages](c_modeling/README.md)
in order. **C1** checks the live data, **C2** fits and backtests all studies,
and **C3** builds the scorecard and training-window comparison. Keep the
terminal open. Each run gets its own local folder under `output/forecasting/`,
named by start time, for example `Forecast 2026-12-15 18-49`. Git ignores
these folders. Wait for `completed.json`, then open
`tuned/summary/best_bvar_by_location.csv` inside the printed folder.
A new launch starts from the beginning and leaves earlier runs intact.

- [Follow a six-month forecast for ZIP 90001](docs/forecasting_walkthrough.md) from input checks to the point prediction and backtest errors.
- [Match each Stata file to its Python counterpart](stata/README.md#stata-and-python-file-map) for optional native verification.
- [Read the reviewed model choices](output/forecasting/tuned_review/best_bvar_by_location.csv) and [compare errors](output/forecasting/tuned_review/performance_overview.csv) directly on GitHub.

## Update, rerun models, and browse on a Mac

Use your existing project with a writable DuckDB and the original permitted
inputs. Stop the data browser with **Control+C** and exit DuckDB with `.quit`
before updating or fitting. Run each block from the project root.

```bash
cd ~/Downloads/la_housing_database
git pull --ff-only origin main
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python run_system_refresh.py
echo $?
```

The last number matters. **1** means stop and inspect the printed diagnostic
paths. **2** means validation passed with actions. Review the retained sources
and dates in `metadata/source_refresh_status.csv` before interpreting results.
**0** means the checks passed without pending actions. The
[recovery guide](scripts/README.md) explains missing inputs and checkpoints.
Git delivers code and reviewed evidence. The refresh contacts configured
providers for available releases. The four Zillow feeds apply historical
revisions on every successful refresh. Raw releases remain archived.
An existing licensed HUD–USPS series can stay at its accepted vintage without
an API token. The project does not grant new rights to that data.

**Finance runs by default.** The refresh verifies frozen Version A, rebuilds
the retrospective monthly history in B and creates C for today's UTC cutoff.
If that cutoff already exists, the refresh validates it and keeps it unchanged.
The [finance guide](docs/housing_finance_versions.md#routine-refresh)
explains how to check coverage and which inputs can change each result.
Use `scripts/repair_workspace.py --apply --refresh-available` only when
recovering a workspace with missing generated products.

To see which sources were skipped or failed and why, run this after checking
the exit code. It reads the latest source report without repeating the refresh.

```bash
.venv/bin/python run_system_refresh.py --report
```

**Review revisions.** The same command now reports revised values, backfills,
newly missing values, removals, IRS attribution corrections and changed
products. Open the printed `revisions/` folder to compare individual rows,
source files and the largest changes per variable. The first full refresh
after upgrading rebuilds IRS lineage and may take longer while Census
archives are checked. The [revision guide](docs/database_build_and_refresh.md#review-historical-revisions)
explains the checks and which files to inspect.

When the latest source report matches an integrated run, check for `rebuilt`
for B and `built_new_cutoff` or `validated_existing_cutoff` for C. The dates
show the last LA month with any value in each layer. Individual series can
end earlier. The report counts verified sources, failed updates with retained data and
skipped sources with retained data. It shows the last available dates and
groups matching Census ACS key errors. A successful workspace validation
can coexist with these pending updates. See `metadata/source_refresh_status.csv`
for each source and `metadata/system_refresh_run_log.csv` for the overall result.

**All 14 ACS five-year tables can refresh without a key** when the local
database already contains accepted history through 2021 or later.
If `CENSUS_API_KEY` is missing or Census rejects it, the same command fetches
official [Census Summary Files](docs/database_build_and_refresh.md#acs-demographic-and-housing-tables).
It checks the latest stored year's values and missing cells before adding
new releases. The fallback covers releases ending in 2022 or later. Building
earlier history from scratch requires a valid Census API key. Look for
`ACS five-year tables: 14 of 14 verified` in the report.

**All four BLS sources use official public files.** The two former API
sources now read California CES and LAUS files directly, using zero BLS
API calls. The normal refresh includes both. To update just those two on
macOS, close database readers and run these commands from the project root.

```bash
.venv/bin/python run_system_refresh.py --source bls_labor --skip-version-b --skip-version-c
.venv/bin/python run_system_refresh.py --report
```

Check that the refresh itself succeeded and that the report shows
`BLS industry CES and county LAUS: 2 of 2 verified | 2 via BLS bulk files.`
The targeted command keeps the finance products in place. See the
[file coverage and comparison](docs/database_build_and_refresh.md#bls-bulk-files).

**Five sources can reuse verified editions in an existing DuckDB project.**
The usual refresh checks California AHS Table 14A and three CDC WONDER
series locally. It also checks previously authorized HUD–USPS data locally
when no HUD token is set. This step needs no account or manual download.
The report lists the dates separately from provider updates. A newer
edition still requires official access or an export by a maintainer.

To check and rebuild just these editions on a Mac with the working database
already provisioned, close its readers and run the following in the project.

```bash
.venv/bin/python run_system_refresh.py --source local_editions --skip-version-b --skip-version-c
.venv/bin/python run_system_refresh.py --report
```

This command restores absent clean files from matching stored tables.
It leaves conflicting files untouched and blocks publication if verification
fails. See [local coverage and limitations](docs/database_build_and_refresh.md#local-editions).

Monthly Census building permit downloads reuse verified history and retry
interrupted transfers or temporary server failures up to three attempts per
file. Every required month must be accounted for before the series can
advance. If Census rejects the April 2015 county file, the normal unfiltered
refresh can keep that month's four original LA County observations from
the accepted DuckDB. The clean table, facts, file identity and reviewed
checksums must agree. No manual file transfer is needed. A mismatch keeps
the previous series in place. A partial update lists the retained month and
the new endpoint in `--report`. The rejected request stays visible in
`output/coverage/bps_archive_download.csv` and the period decision appears
in `output/coverage/bps_archive_period_report.csv`. Explicit source filters
and date ranges still require the original monthly archives.

The refresh continues to the next provider after a download, cleaning or
coverage failure. It keeps the previous verified data for that source when
available. If a required input has no usable copy, the remaining providers
are still checked, but the incomplete database cannot be published.

If the post-refresh check flags missing raw archives, use
`.venv/bin/python scripts/repair_workspace.py --validate` to recheck the
published data without downloading it again. For supported ACS, AHS, CDC and
HUD–USPS sources, matching accepted data and provenance may qualify for a
warning. The raw inventory continues to show which originals are absent.
Retained observations do not count as new downloads.

After validation, activate the environment with `source .venv/bin/activate`
and follow [Run all forecasts](#run-all-forecasts). Compare the new run's
`tuned/summary/` with the [reviewed CSVs](output/forecasting/tuned_review/).
Input revisions can change results even at the same cutoff. Wait for C0 to
finish before reopening the database for writable SQL access.

```bash
.venv/bin/duckdb -ui database/housing.duckdb
```

Edits affect this Mac's local database. Refreshes rebuild managed schemas.
Exit DuckDB before opening the separate browser for previews and CSV downloads.
The browser excludes licensed HUD–USPS and BAA10Y measures from general exports.

```bash
.venv/bin/python run_data_browser.py --open-browser
```

## Current forecasting framework

Refresh audit history is now preserved separately from current transformation
records. Validated data and their authoritative audit are published together in
DuckDB; interrupted CSV mirrors can be recovered. See the
[transformation-history and repair guide](docs/transformation_audit.md).

The fixed and recent-window studies are dated **December 10, 2026**. The
[tuned study](output/forecasting/tuned_review/) is dated **December 11, 2026**.
For the fixed study, start with the
[model choices, RMSE/MAE, and data-freshness guide](docs/model_selection_accuracy_and_freshness.md),
[model results](docs/forecasting_results.md) and the
[assumptions and failure register](docs/forecasting_assumptions_and_failures.md).
These explain what was estimated, which inputs or models failed, the fallback
comparisons, and the limits of the evidence.

| Current work | Status and guide |
|---|---|
| County and LA postal-ZIP forecasts | Eight counties have accepted core data in live DuckDB. LA ZIP eligibility is checked against all 477 reference entries; the current choices cover 274 price ZIPs and 74 rent ZIPs. See the [finalization guide](docs/forecasting_finalization.md). |
| October 2025 macro interpolation | Eight unemployment values and one LA-area CPI value are estimated in a separate, flagged table. Original observations remain unchanged. See [why interpolation was needed and its exact construction](docs/forecasting_interpolation.md). |
| M3/M8 restoration | All 21 affected county choices and 631 affected ZIP choices now fit stably. Recent price errors often favor the complete-data fallback; restoration does not establish improved accuracy. |
| M5 financing comparison | The finalization reruns the retained 20%-down payment specification and two matched controls. The separate earlier 10%/20% scenario comparison is documented in the assumptions register; 10% is not silently presented as part of the final shortlist. |
| M6 and M7 | M6 is discontinued for this iteration. M7 is one exploratory debt comparison, excluded from final model selection. Unresolved financing inputs are documented as future work. |
| Native Stata | All Stata code is in the separate [stata/ folder](stata/README.md), with setup, commands, inputs, and limitations. Native execution remains unverified because a licensed installation was unavailable. |
| Future projections | Current operational forecasts start in October 2026. March 2027 is five monthly forecast steps from that endpoint. Exact training dates and input flags are included in the result tables. |

Read the [detailed interpolation report](output/pdf/BVAR_Interpolation_2026_12_10.pdf)
and the selected reviewed tables under [current results](output/forecasting/current/).
Those are published evidence from the stated run, not a live connection to the
local database. Full generated experiments remain under ignored `output/` paths.
The [selected-model scorecard](output/forecasting/current/selected_model_accuracy.csv)
contains all 1,134 choices and both error measures. The
[data-period table](output/forecasting/current/selected_model_data_periods.csv)
separates actual fitted history from current input availability; the
[source calendar](config/source_release_calendar.json) records verified upcoming
release dates and unknown dates explicitly. Each new run builds its own
scorecard from that run's selections and the live DuckDB.

The [recent-training experiment](docs/forecasting_recent_windows.md) compares
the full history with 60- and 48-month windows on a separate validation and
assessment calendar. See `recent/summary/` and `recent/joint_review/` within
the run folder for the results.

The concise [final Word comparison](output/docx/LA_Housing_Training_Window_Comparison_2026_12_10.docx)
pairs the best model with its training window for every county/ZIP target and
3-, 6-, and 12-month horizon. It reports validation and later RMSE/MAE for the
same model, with a separately labeled retrospective winner. The
[reviewed ranking evidence](output/forecasting/recent_window_review/)
uses fixed common location cohorts; it does not replace the older operational
winner map. Numeric evidence rebuild instructions are in the
[recent-training guide](docs/forecasting_recent_windows.md). Finished documents
are retained; document-generation code is excluded from the repository.
Its results require review; the experiment does not replace the published frozen
winner map or refresh provider sources automatically.

A separate **December 11 BVAR tuning experiment** selects a BVAR for each
geography, target and 3/6/12-month horizon. It searches 1/3/6 lags, shrinkage
0.05/0.2/0.5, full/60/48-month histories, optional monthly seasonal indicators,
and mortgage-rate levels or percentage-point changes. Level-rate prior means
of 1 and 0.95 are compared; rate changes use a zero prior mean. The declared
grid is in [forecasting_tuning.json](config/forecasting_tuning.json), and all
derived inputs and evidence fields are in the
[tuning dictionary](metadata/tuned_forecast_dictionary.csv).

The matching [Stata implementation and macOS/Windows guide](stata/README.md)
live together under `stata/`. For [independent verification](stata/README.md#using-a-new-python-rerun),
use the completed run's `tuned/config.json` and matching outputs. Stata refits
the selected specifications from the exported levels. Python performs the
grid search and model selection. Native Stata execution and reconciliation
require a licensed installation and remain unverified.

Each estimation stage reads observations and source lineage from the live
DuckDB. C0 keeps the forecasts, settings and checks from each run together.
The [walkthrough](docs/forecasting_walkthrough.md) explains how to read a
result and diagnose a failed run. Tuning selects models using eight origins
in 2022–2023, then evaluates the frozen choices at four later origins from
December 2024 through September 2025. The backtest uses revised history and
a previously examined assessment period. Searching many settings can make
validation accuracy look optimistic.

The primary choice requires complete, finite, strictly stable validation fits.
A separate finite-only sensitivity retains candidates failing that stability
rule. Current availability and later performance never rerank historical
choices. AR(3) and no-change are separately window-selected benchmarks, not
replacements for the BVAR. Shared county controls retain their source geography
for ZIP models; no ZIP housing observations are filled. M5 remains LA-only;
M6 has insufficient constant inputs; M7 is an unranked short-history sensitivity.

Results are numerical CSV/Parquet/JSON files under
`tuned/` inside each new run. The `county/` and `zip/`
`selected_bvar_comparison.csv` files give the exact model settings, training
dates and both validation/later errors for each location. Summary medians
describe location-specific tuned choices, not one universal model. Finished
Word documents and the earlier frozen publication remain unchanged. Run
`python -m pytest` and `python run_pipeline.py --stage validate` after changes;
if Windows sandbox temporary-file renames fail, pass pytest a unique
`--basetemp` inside the project's ignored `output/qa/` directory.

The completed December 11 run selects 1,194 core BVAR policies: 90 county
target/horizon choices, 822 ZIP home-value choices and 282 ZIP rent choices.
Start with the reviewed [local model settings and training dates](output/forecasting/tuned_review/best_bvar_by_location.csv)
and [matched RMSE/MAE overview](output/forecasting/tuned_review/performance_overview.csv).
The compact [tuning evidence bundle](output/forecasting/tuned_review/) also includes
family comparisons, M5 results, M6/M7 status, source coverage, and verification
receipts. Its [publication manifest](output/forecasting/tuned_review/publication_manifest.json)
records the source paths, checksums, commands and configuration used in that
historical study. For a new run, use [C0](#run-all-forecasts).
The files are byte-for-byte copies from the completed local run; larger panels
and candidate forecasts remain ignored. The separate new Word deliverable and
document-authoring helpers are not published to GitHub.
Later-period median RMSE and MAE improve over the fixed-lag/prior BVAR policy
in 14 of 18 target/horizon cells; later RMSE beats AR(3) in 17 of 18. These
are retrospective comparisons of validation-selected local policies. Rent
comparisons cover 93 complete ZIP histories. ZIP 91301 has a missing November
2023 rent observation, blocking its three current choices; ZIP 91767's
12-month home-value choice fails current stability. The other 1,190 current
choices are finite and stable. No gap is filled to make a model usable.

C0 keeps local forecasts separate from published evidence. The
[publication configuration](config/forecasting_publication.json) still points
to the dated, reviewed files. Check source paths, validation receipts and
checksums before publishing a new study. The tuned review has a separate
manifest and allowlist.

## Start here

**First-time collaborator setup: steps 1–4, in order.** Each step contains its
Windows and macOS/Linux commands; the collaborator uses only the matching
platform's block. GitHub sign-in, Python setup, working-data requirements, and
the first query are included in that sequence.

| Stage | When it is needed |
|---|---|
| **1–4: setup and first query** | Once for a new collaborator's local copy. |
| **5: explore tables and variables** | After setup, when choosing data. |
| **6: modeling** | Optional Python analysis and source refresh in a provisioned workspace. |
| **7: CSV downloads** | Optional alternative to SQL/Python. |
| **8: later updates** | Pull project changes, update the local database, and reopen it. |

Collaborators work with the full project and its actual writable DuckDB database.
The collaboration section after step 8 explains commits, pushes, and pull requests.
Use `main` for accepted project updates and a named branch for proposed changes.

For readers who prefer spreadsheet files, the
[CSV browser and export tutorial](docs/query_and_export_commands.md#browser-downloads)
is an alternative. CSV export is not required for SQL analysis or modeling.

For the nine county and ZIP housing constructions in one download, choose
**Nine housing constructions — All geographies and periods** in the Data Browser,
or query `analytics.nine_constructions`. Here, **nine** means nine indicator
families containing **41 existing variables**, including alternate measures and
supporting diagnostics. Expand **Variables** to search and check several measures,
or keep **All variables** checked for the full selection. The table keeps county months, ZIP months,
ZIP-quarter classifications, quarterly summaries, and quarterly transitions as
separate row types. Follow the [combined-table instructions](docs/query_and_export_commands.md#download-all-nine-housing-constructions-together)
before interpreting its blanks or combining rows.

The local preview has five row-type views, each showing up to 20 latest matching
rows with its own relevant columns. **Not applicable** identifies measures outside
a row's geography or row type; **Missing** identifies absent values in applicable
fields. Source and audit fields are available through **Show source and audit
fields**. Switching views changes only the preview; the CSV includes all matching
row types and preserves original blanks.

Every Data Browser dataset groups its variable choices by subject or an existing
indicator family. Finance, homebuying scenarios, and regime datasets use more
specific groups so related measures are easier to find. These headings organize
the picker; variable definitions, Domain filters, and exported values stay the same.

## Free hosted viewer trial

[Open the public read-only trial](https://la-housing-data-trial.pages.dev/).
It updates only when a maintainer republishes a generated build. The website's
dataset menu and build timestamp identify the version currently deployed.

The hosted viewer lets readers open the website without cloning
the project or installing Python. It publishes **27 entries:
23 datasets from the local browser catalog and four structured HDIS/HSH supplements**,
including general observations, finance Versions A/B/C, county/ZIP/control panels,
regimes, scenarios, and the nine housing constructions. The supplements include
HDIS native metrics and noncanonical PIT
comparisons, plus HSH selected report flows and the report index. It excludes the
two restricted sources described below. This is the public viewing/export layer;
the working research database remains local.

Click **Preview data** to move directly to the results area. The first 20
matching rows appear as files load, while a progress message counts the remaining
matches. The final count is shown when scanning finishes; CSV downloads include
every matching row.

For charts of **Nine housing constructions**, select a measure first. The place
and row-type menus show combinations with numeric observations in the published
data. A sole applicable row type is selected automatically. County-level
unemployment cannot be charted for a postal ZIP. County-wide ZIP regime summaries
also need a regime, and transitions need a source and destination regime.
The chart reports its available date coverage; missing periods remain gaps.

A maintainer with the provisioned project builds it with
`python run_static_browser.py`. The command prints a new folder under
`output/public_browser/`; its `site/` subfolder is the standalone website to
upload to a static host. The [free hosting guide](docs/query_and_export_commands.md#free-hosted-viewer-trial)
explains Cloudflare Pages Direct Upload, the included `pages.dev` address, and
later updates. No domain purchase is needed for the trial. Generating a folder
does not publish a website or establish a live URL.

The viewer preserves existing observations, nulls, identifiers, frequency rules,
definitions, and provenance. It does not fetch new releases: maintainers refresh
and validate the working project, regenerate the site, and deploy the new build.
The eight HUD-USPS variables and three Moody's-derived BAA10Y variables are
excluded, along with raw archives, archived NSA rent vintages, private project
files, and the DuckDB file. Free hosting still has asset/upload limits; it is not
unlimited database hosting. Contributors who change code or data continue to use the full
working project and writable DuckDB through the Git/CLI workflow below, with
ignored data and required build inputs provisioned separately.

## Before you start

A collaborator needs repository access, an internet connection, and enough local
space for the working database, source archives, build products, and local backups.
The Git clone contains code, configuration, tracked metadata/documentation, the
exact frozen Version A benchmark, and the selected reviewed results linked above.
The database, raw archives, full
model-input panels and other generated products are excluded from Git and must
be provisioned or rebuilt separately, as explained in step 3.

| Window or prompt | Purpose |
|---|---|
| **Windows PowerShell** (`PS ... >`) | Windows installation and project commands. |
| **macOS/Linux Terminal** | macOS/Linux installation and project commands. |
| **Web browser** | GitHub sign-in and this guide. |
| **DuckDB** (`D` prompt inside the terminal) | SQL, after step 4 starts the database client. |

Each command runs separately. The collaborator copies one command line into the
terminal, presses **Enter**, waits for the prompt to return, and stops if the
command fails. Pasting uses **Ctrl+V** on Windows and **Command+V** on macOS.
The `PS ... >` or `D` prompt itself is not
part of a command. Commands are not entered in GitHub's webpage, a browser address
bar, or a Python prompt (`>>>`). A Python prompt closes with `exit()`.

On Windows, the Start menu's **Windows PowerShell** opens the correct shell.
A window showing only `C:\...>` is Command Prompt; entering `powershell` there
starts PowerShell. Administrator mode is not required for the project commands.

### macOS and Linux

On macOS, **Command+Space → Terminal** opens the correct window. Linux uses its
Terminal application. Both platforms follow the same numbered steps below using
the macOS/Linux blocks. There is no separate setup walkthrough to complete later.

## 1. Install the tools and clone the project

### Install the tools

The required tools are **Git**, **Python 3.11 or newer**, and **GitHub CLI (`gh`)**.
An already installed tool can be kept if its version check succeeds.

**Windows:** the collaborator installs Git from
[Git for Windows](https://git-scm.com/downloads/win) and Python from
[Python for Windows](https://www.python.org/downloads/windows/). A new installation
can use the Python install manager; after installation, a new PowerShell window
runs the following command to install Python 3.11:

```powershell
pymanager install 3.11
```

GitHub CLI is installed separately in PowerShell:

```powershell
winget install --id GitHub.cli --exact
```

The collaborator closes and reopens PowerShell after installation, then checks:

```powershell
git --version
py -3.11 --version
gh --version
```

Each line runs separately. A different supported Python version can replace
`-3.11` consistently in the Windows commands. If `gh` is installed in its normal
location but an existing PowerShell window cannot find it, that window runs:

```powershell
$env:Path = "$env:ProgramFiles\GitHub CLI;$env:Path"
gh --version
```

**macOS:** with [Homebrew](https://brew.sh/) installed, Terminal runs:

```bash
brew install git python gh
git --version
python3 --version
gh --version
```

**Linux:** the collaborator installs Git and Python 3.11+ using the distribution's
package manager and GitHub CLI using its
[official installation instructions](https://github.com/cli/cli#installation),
then runs the same three version checks as macOS. Some distributions also require
their Python `venv` package.

### Sign in to GitHub

In the same terminal, on either platform:

```text
gh auth login
```

The collaborator chooses **GitHub.com**, **HTTPS**, and **browser sign-in**, using
the account granted access to this repository. If asked to authenticate Git with
the GitHub credentials, the collaborator chooses **Yes**.

The terminal displays a one-time code. The collaborator copies that code into the
browser's **Authorize your device** page, approves **GitHub CLI**, and waits for
the terminal's authentication-success message. The code comes from the terminal,
not email; GitHub Desktop is not required. An expired code requires another
`gh auth login` attempt. Sign-in is checked with:

```text
gh auth status
```

### Download the project

**For a new local copy**, the collaborator runs the matching block, one line at
a time. The clone command runs only when the destination folder does not exist.

**Windows PowerShell:**

```powershell
Set-Location -LiteralPath (Join-Path $HOME 'Downloads')
git clone https://github.com/ciciiiyaoyf/la_housing_database.git
Set-Location -LiteralPath 'la_housing_database'
```

**macOS/Linux Terminal:**

```bash
cd "$HOME/Downloads"
git clone https://github.com/ciciiiyaoyf/la_housing_database.git
cd la_housing_database
```

### Return to the project folder in PowerShell

**For an existing copy**, or after reopening a terminal, the collaborator enters
the existing project instead of cloning again. A different clone location
replaces the example path.

**Windows PowerShell:**

```powershell
Set-Location -LiteralPath (Join-Path $HOME 'Downloads\la_housing_database')
Get-Location
Get-ChildItem -Name
```

**macOS/Linux Terminal:**

```bash
cd "$HOME/Downloads/la_housing_database"
pwd
ls
```

The folder listing must include `README.md`, `requirements.txt`,
`run_pipeline.py`, and `run_system_refresh.py`. To update an existing clone,
follow step 8. Before changing branches or pulling, check:

```text
git status --short
```

Local work is preserved and reconciled before proceeding; a failed pull is not
bypassed by discarding files. The same terminal stays open for step 2.

## 2. Set up the project

The collaborator remains in `la_housing_database` in the terminal from step 1.
A Python environment named `.venv` holds this project's packages. It is created
once for each local copy; an existing working `.venv` can be reused.

**Windows PowerShell:**

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_query.py --help
.\.venv\Scripts\duckdb.exe --version
```

**macOS/Linux Terminal:**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python run_query.py --help
.venv/bin/duckdb --version
```

Each line runs separately and must finish successfully before the next line.
Environment creation may be silent. The final two commands should show query-tool
help and a DuckDB version. `requirements.txt` installs both DuckDB's Python library
and its command-line client. These checks do not install housing observations.
The terminal stays in the same folder for step 3; environment activation is not
required because the commands name the environment's Python directly.

## 3. Get a local database

The working database is **`database/housing.duckdb`**. Collaborators use the full
working project: code, source archives and provenance, build inputs and products,
and this actual writable database. Git keeps code and tracked metadata in sync;
it does not transfer the database or the ignored data directories.

**A. Provision the working data once.** If the full project is already present,
keep it and continue with the checks below. For a new clone, the maintainer must
provide the permitted working data through the team's agreed file-transfer
location, preserving these paths and their matching provenance records:

- `database/housing.duckdb`: the complete working database for the agreed scope.
- `data/raw/`, `data/restricted/` where authorized, and their source manifests:
  archived official inputs with original filenames, vintages, and checksums.
- Ignored files in `data/interim/`, `data/clean/`, `data/final/`, and
  `data/benchmark/`: supporting inputs, analytical products, and finance C
  vintages needed by the project. The frozen
  `data/final/housing_finance_benchmark.parquet` is already supplied by Git,
  together with its frozen code, configuration, catalogs, and checksum manifest.
- Ignored provenance files such as `metadata/raw_file_manifest.csv` and
  `metadata/version_a_raw_file_manifest.csv`, together with the matching build
  records and the code revision used to produce the data.
- Required provenance and validation evidence under `output/qa/`, including
  `output/qa/hsh_quarterly_reports/inventory.json` for the county-report archive.

Both people close database applications before transferring a database file.
Preserve existing local work before placing supplied files; never overwrite an
archived raw vintage. Create `.venv` locally using step 2. Credentials are configured
locally, and access to restricted inputs must be established separately.

**There is no automatic full-workspace transfer configured in this repository.**
A Git clone alone is therefore not a complete data installation. Missing files
must be obtained before claiming the collaborator has the full project. The
[build prerequisites](docs/database_build_and_refresh.md#what-a-rebuild-requires)
and source inventory identify the required inputs and restrictions.

If the database needs to be built from provisioned inputs, follow
[Rebuild from existing archives](docs/database_build_and_refresh.md#rebuild-from-existing-archives).
Its `run_pipeline.py --stage all --offline` command rebuilds the general layers;
it does not supply missing archives or reconstruct all finance layers. A complete
workspace must also contain the required finance inputs and products.
Zillow cleaning checks proposed coverage against the approved geography
registry and prior observations in the existing DuckDB. Provision that working
state separately before the first refresh.
`run_system_refresh.py` requires an existing database and frozen finance A files;
Git now supplies every file covered by the Version A freeze manifest, without a
separate ZIP. The runner is still not an empty-clone database installer.

**B. Confirm the database exists, then validate the provisioned project.** Close
all database sessions and run each command separately in the project folder.
Stop if the file is missing or validation fails.

If the working DuckDB exists but generated Parquets are missing, use the project
interpreter to run `scripts/repair_workspace.py --apply --validate`. It checks
the missing products together, restores those available from stored tables, and
lists remaining issues in `output/qa/workspace_recovery_issues.csv`. Existing
files and raw archives are preserved. See the [recovery commands](scripts/README.md).

**Windows PowerShell:**

```powershell
Test-Path -LiteralPath '.\database\housing.duckdb'
.\.venv\Scripts\python.exe run_pipeline.py --stage validate
```

**macOS/Linux Terminal:**

```bash
ls -lh database/housing.duckdb
.venv/bin/python run_pipeline.py --stage validate
```

The Windows file check must return `True`; the macOS/Linux check must list the
file. Validation must finish with zero errors. Review coverage and warnings too:
passing structural QA does not prove that every provider has published every
requested value. Continue to step 4 only after checking the results. Opening a
nonexistent path with the DuckDB CLI would create an empty database.

## 4. Open DuckDB and run your first query

Step 3 must have succeeded. In the same project folder, the collaborator opens
the working database using the matching terminal command:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\duckdb.exe .\database\housing.duckdb
```

**macOS/Linux Terminal:**

```bash
.venv/bin/duckdb database/housing.duckdb
```

DuckDB displays a **`D` prompt** inside that terminal. SQL goes at this prompt;
PowerShell and shell commands do not. The local session permits writes. An
optional `-readonly` flag before the file path provides a viewing-only session.
Local database edits persist in this file but are not sent through Git.
Pipeline rebuilds can recreate managed tables; permanent shared changes belong
in reproducible Python or SQL contributions.

At **`D`**, the collaborator runs:

```sql
SELECT current_database() AS database_name;
```

The result should contain `housing`. The first data query is:

```sql
SELECT date::DATE AS month, county_fips, zori
FROM analytics.county_monthly_panel
WHERE county_fips = '06037'
ORDER BY date DESC
LIMIT 10;
```

The result contains up to ten LA County rows, most recent first. `zori` is the
Zillow Observed Rent Index in USD/month; a blank/null cell remains missing. The
panel column corresponds to variable ID `zori_smoothed_sa`. Results depend on the
current local database; the query does not export a CSV.

SQL statements finish with a semicolon. **Ctrl+C** cancels an incomplete statement.
The session stays open for exploration in step 5. A collaborator stopping here
can close the session and return to the terminal with:

```text
.quit
```

**Initial setup is complete.** Step 5 covers exploration. Steps 6–7 are optional
uses of the working database. Step 8 covers later project and data updates.

## 5. Find tables, datasets, and variables

The collaborator continues in the DuckDB session from step 4. At the **DuckDB
`D` prompt**, the following display command runs **without a semicolon**:

```text
.mode table
```

This prints the complete result instead of DuckDB's shortened preview. The next
SQL block runs at the same prompt, including its final semicolon:

```sql
SELECT table_schema, table_name, table_type
FROM information_schema.tables
WHERE table_catalog = current_database()
ORDER BY table_schema, table_name;
```

This lists **every table and view in every schema of the open database**. The
output can extend beyond one screen; scrolling up reveals the beginning of the
list, and a wider terminal helps with long names. The following command restores
the usual compact display at **`D`**, without a semicolon:

```text
.mode duckbox
```

A *schema* is a group of related
tables; `analytics.county_monthly_panel` means the `county_monthly_panel` table
inside the `analytics` schema. A *view* is a saved query presented like a table.
A table's presence does not guarantee non-missing values for every variable/date.

The [DuckDB SQL guide](docs/duckdb_sql_guide.md) is the main usage tutorial. It
explains, in order, how to:

1. Inspect column names, data types, sample rows, and variable definitions.
2. Select geography, frequency, Domain, Layer, Proxy, Constructed, units, and temporal type.
3. Retrieve a whole dataset or one series, with explicit date and location filters.
4. Check missingness and duplicate keys before joining tables or modeling.
5. Reuse saved SQL and load its results directly into a Python DataFrame.

The [data inventory](docs/data_inventory_and_limitations.md) describes product
choices and links to source/finance methods for interpreting modeled values.
For homelessness, the supplemental-source adapters retain the three existing
annual PIT IDs. The verified LAHSA 2026 summary supplies CA-600 observations
where HUD has no key; HUD remains preferred, including its intentional nulls.
HDIS's complete provider records, dictionary, and PIT comparisons are materialized
as `raw.ca_hdis_system_performance`,
`metadata.ca_hdis_system_performance_dictionary`, and
`clean.ca_hdis_system_performance`. Its service measures remain provider-native,
and its PIT rows are for reconciliation because the reporting year can differ
from the count year. The October 2026 release adds an overlapping April 2025
through March 2026 column. It stays in the native table and dictionary. The
annual comparison still covers calendar years 2020–2025.
See the [homelessness methods](docs/source_definitions_and_methods.md#homelessness-supplemental-sources)
for exact tables, stock-versus-program-flow distinctions, geography limits, and
the source selection rule. These tables are produced by the normal source
acquisition and database build; a source-reference document alone does not update
an existing database.
The county reports contribute only three selected flow families to
`raw.hsh_quarterly_flows`: newly engaged unsheltered people, interim-housing
entries/enrollment, and permanent-housing exits/placements.
`raw.hsh_quarterly_reports` retains a minimal PDF provenance index.
The native schema dictionary is `metadata.hsh_quarterly_report_dictionary`.
Original periods, units, programs and geography labels remain distinct; these
source-native records add no analytical variable IDs. Full PDF text, unrelated
cells and OCR payloads are excluded from active database tables.
After exploration, `.quit` closes DuckDB and returns to the terminal.

## 6. Use query results for modeling

To run the supplied models, follow the [step-by-step forecasting guide](docs/forecasting_walkthrough.md).
The examples below show how to query inputs for your own analysis.

This section is optional after initial setup. The first example reads the
working database. The later source-refresh commands use the full project inputs
provisioned in step 3.

### Load model inputs from DuckDB

The collaborator can load query results from DuckDB into Python without a CSV.
The repository includes a small, reproducible example:

- [sql/model_input.sql](sql/model_input.sql) selects LA County monthly rent data.
- [scripts/load_model_data.py](scripts/load_model_data.py) runs that query against
  the local database and returns a pandas DataFrame, a table in Python memory.

The collaborator closes DuckDB with `.quit` and runs the matching command in
the project folder. **Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe scripts/load_model_data.py
```

**macOS/Linux Terminal:**

```bash
.venv/bin/python scripts/load_model_data.py
```

The program prints the result's size and a preview; it does not fit a forecasting
model, fill missing values, or modify the database. The
[modeling section of the SQL guide](docs/duckdb_sql_guide.md#8-use-the-query-result-in-python)
explains how to use the function in an analysis and change the saved query.

For forecasting, historical observation dates alone do not establish what was
known at a past forecast date. Provider revisions, release dates, finance cutoffs,
missing months, and model-training periods matter. The
[forecasting guidance](docs/duckdb_sql_guide.md#9-prepare-for-forecasting-without-using-future-information)
describes these considerations before a training sample is created.

### Refresh the data before modeling

Collaborators with the required working inputs can run this source-acquisition
workflow locally. Use step 8 to retrieve accepted code changes first, then select
a refresh command that matches the intended data update.

**The whole-project update command is `run_system_refresh.py`.**
It downloads and validates each eligible release, rebuilds the general
database and its exports, then rebuilds monthly finance B and adds or validates
a C cutoff. Version A and published C cutoffs stay frozen. Sources requiring
attention appear in the report. An existing verified release can remain in
place on a provider failure, with exit code 2 if the combined build passes QA.
A structural failure stops publication. The narrower general-data refresh
leaves finance products unchanged.

The [finance calculations](docs/housing_finance_versions.md#routine-refresh)
use one verified statewide ZHVI release. Other inputs, including quarterly
California mortgage balances, can still limit the latest available estimates.

**Zillow refreshes include historical revisions.** Each of the four county
and postal-ZIP ZHVI and smoothed, seasonally adjusted ZORI feeds supplies its
entire current history. A revised August rent and a new November rent therefore
come from the same file. The first refresh after upgrading should include all
four feeds. Use the regular command above. No manual Parquet edits are needed.

The usual `--report` lists the end month and revision counts for each verified
Zillow source from that attempt, including newly missing and backfilled values.
A removed value stays missing. A removed ZIP remains in the archived release
and drops out of that feed's active data. Review changes in
`output/coverage/<source_id>_latest_verified_history.json`. The
[Zillow history policy](docs/source_definitions_and_methods.md#zillow-full-history-refresh)
explains the coverage limits and audit checks.

For an optional Zillow-only update, select all four sources together:

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source zillow
```

This selects county and postal-ZIP prices (`zhvi`) and active smoothed,
seasonally adjusted rents (`zori_smoothed_sa`), then rebuilds and validates
DuckDB and updates the saved exports. A release can change past values even
when its final month stays the same. The group excludes other providers.
Zillow refresh rejects `--start-date` and `--end-date`, since those rebuild
filters could truncate accepted history; filter queries or exports afterward.

If using the integrated command instead, run
`run_system_refresh.py --source zillow --skip-version-b --skip-version-c` with
the same Python executable for a general Zillow-only update. Omit those two
flags to run the finance steps as well. The unfiltered command already
includes Zillow alongside the other sources.

The whole-project command requires a **fully provisioned research workspace**:
installed packages, existing source archives, permitted
source access, an existing database, and the frozen finance A files. The
[complete refresh guide](docs/database_build_and_refresh.md#refresh-everything-before-modeling)
describes prerequisites and source-specific actions.

All Version A freeze inputs arrive with the Git checkout, including the small
accepted benchmark Parquet. Their original checksums are preserved across
Windows, macOS, and Linux. For an older checkout, follow
[the one-time freeze migration](docs/database_build_and_refresh.md#version-a-freeze-in-new-and-existing-checkouts)
before its first pull of this correction. A missing database or source archive
still requires the working-data setup above.

First, the maintainer closes **every DuckDB session** with `.quit`, including the
terminal running DuckDB's graphical interface, stops the CSV Data Browser with
**Ctrl+C** in its terminal, and closes Python database connections. Closing a
web-browser tab alone does not stop either server.

**Where the command runs:** in **Windows PowerShell** or **macOS/Linux Terminal**,
inside the existing `la_housing_database` project folder. The maintainer runs only
the command for the matching operating system and waits for the prompt to return.

**Windows PowerShell — whole-project update:**

```powershell
.\.venv\Scripts\python.exe run_system_refresh.py
```

**macOS Terminal — whole-project update:**

```bash
.venv/bin/python run_system_refresh.py
```

Version C's default information cutoff is **today's UTC date**. To choose a
specific cutoff, the maintainer uses the guide's `--information-cutoff` instructions. Existing
C vintages and frozen A remain preserved. Fixed source editions are checked within
their configured scope; this command does not silently replace them with newer
products or make unavailable manual inputs current.

Immediately after the command finishes, the maintainer checks its exit code in
the same window.

**Windows PowerShell:**

```powershell
$LASTEXITCODE
```

**macOS Terminal:**

```bash
echo $?
```

| Result | What to do before modeling |
|---|---|
| `0` | Refresh completed for the configured scope. Review coverage, QA, and fixed-edition limitations. |
| `2` | Eligible updates were published after validation, but some sources or finance products retained their previous data. Read every reported reason before choosing model inputs. |
| `1` | A fatal preflight, missing-baseline, build, or structural QA error stopped completion. Read the run logs; do not treat this as a completed update. |

**Reopen the CSV Data Browser after updating the database.** Before refreshing,
stop its server with **Ctrl+C** in the terminal that launched it and close the
old browser tab. After the refresh succeeds and its results have been checked,
run the [opening command in step 7](#7-csv-downloads-as-an-alternative) and use
the newly opened page. Click **Preview data** again and download a new CSV.
Do not use the old page's Reload button as the database-update procedure.
For datasets already supported by the browser, previews and downloads read the
current database; there is no separate browser dataset to update. Previously
downloaded CSVs remain saved copies. The
[Windows/macOS reopening steps](docs/database_build_and_refresh.md#use-the-refreshed-data-in-the-csv-browser)
explain how to download updated data.

The complete [dataset update schedule](docs/database_build_and_refresh.md#dataset-update-schedule)
is directly in the refresh guide. It lists all **73 configured datasets, finance
inputs, and products**, distinguishes observation frequency from provider release
cadence, and gives each update command or required action. The same guide explains
refresh logs and actions to resolve before modeling.

Redfin ZIP acquisition uses the provider's public file index and downloads its
national CSV directly (about 2 GB in December 2026). The ZIP file has a one-hour
transfer limit. It requires no browser automation or API key.
The cleaner keeps the newer days-on-market YoY change in days separate from the
legacy percentage measure. County acquisition now resolves the official public
monthly housing-market and price-drop CSVs from the same index. Each refresh
replaces the full active county history from the newer release, preserving old
raw vintages and avoiding a splice between revised and legacy levels. County
normalization uses separately frozen v2 parameters. See
[Redfin downloads](docs/database_build_and_refresh.md#redfin-downloads).

For **only the general sources and tables**, the maintainer can choose the
following alternative. It includes cleaning, rebuilding, validation, and exports,
but leaves finance B/C unrecomputed. It is an alternative to the whole-project
command, not an additional setup step.

**Windows PowerShell — general data only:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage refresh
```

**macOS Terminal — general data only:**

```bash
.venv/bin/python run_pipeline.py --stage refresh
```

To select **both Redfin county and ZIP sources**, the smaller alternative below
acquires and cleans those sources, then validates a candidate database before
publishing it. It does not recompute finance B/C.

**Windows PowerShell — both Redfin sources:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source redfin
```

**macOS Terminal — both Redfin sources:**

```bash
.venv/bin/python run_pipeline.py --stage refresh --source redfin
```

The guide's [command selector](docs/database_build_and_refresh.md#choose-the-right-refresh-command)
also covers individual-source updates. A successful complete refresh already
includes cleaning; separate cleaning commands are for the documented maintenance
workflow.

## 7. CSV downloads as an alternative

For inspecting data in Excel or sharing permitted tables as files, the
[step-by-step CSV browser tutorial](docs/query_and_export_commands.md#browser-downloads)
provides Windows launcher and macOS/Linux Terminal instructions. It explains
how to choose a whole dataset or selected variables, where files are saved, and
how to import them into Excel without losing leading zeros. The same guide covers
saved command-line exports and their companion variable definitions.

This is an alternative interface to the local database. SQL queries and Python
modeling do not require a CSV export first. The browser does not fetch new provider
releases or install a missing database.

**Open or reopen the Data Browser from the project folder.** After a successful
database update, close the old browser tab and use
the page opened by one of these commands. The previous browser server must have
been stopped with **Ctrl+C** in its terminal before the database update.

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_data_browser.py --open-browser
```

**macOS/Linux Terminal:**

```bash
.venv/bin/python run_data_browser.py --open-browser
```

On Windows, double-clicking **Open_Data_Browser.cmd** in the local project folder
starts the same browser. Keep the new launcher terminal running while using the
page. Choose the dataset and filters again, then click **Preview data** or
**Download CSV**. Leave **Through** blank to include all available later dates.
Reopening displays supported datasets from the current local database; adding a
new source table to the browser menu requires browser integration. The selected
HSH report flows and original HDIS supplementary tables remain available through
SQL, with a separate selected HSH CSV export; the expanded static publication
contract includes these supplements separately from the local browser catalog.

## 8. Update an existing copy

Reuse the full working project and `.venv`. Git updates code and tracked metadata;
a local build or refresh updates **`database/housing.duckdb`**.

**A. Close active sessions and enter the project folder.** DuckDB closes with
`.quit`; the Data Browser stops with **Ctrl+C** in its terminal. Close its old
browser tab and any Python database connections. Closing a tab alone does not
stop the server. Preserve local database experiments separately before rebuilding;
they do not appear in `git status`.

**Windows PowerShell:**

```powershell
Set-Location -LiteralPath (Join-Path $HOME 'Downloads\la_housing_database')
git status --short
```

**macOS/Linux Terminal:**

```bash
cd "$HOME/Downloads/la_housing_database"
git status --short
```

Preserve and reconcile any code changes before proceeding. Once the working tree
is clean, the following commands run on either platform, one line at a time:

```text
git switch main
git pull --ff-only origin main
```

If a switch or pull fails, resolve the reported issue before continuing. A
fast-forward failure must not be bypassed with a forced reset. Existing
contribution branches remain available. If an older setup left Git detached,
save any work made there on a named branch before switching to `main`.

**B. Update the installed packages.**

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**macOS/Linux Terminal:**

```bash
.venv/bin/python -m pip install -r requirements.txt
```

**C. Update the actual database when data or build logic changed.** First obtain
any newly required manual, archived, or frozen inputs. The choice depends on
the update:

| Intended update | Command or guide |
|---|---|
| Documentation or query changes only | No database rebuild is needed. |
| Rebuild general data from the available archives | Follow [Rebuild from existing archives](docs/database_build_and_refresh.md#rebuild-from-existing-archives), using `run_pipeline.py --stage all --offline`. This does not recompute finance B/C or reconstruct frozen A. |
| Acquire current sources and rebuild the integrated database | Follow [Refresh the data before modeling](#refresh-the-data-before-modeling), using `run_system_refresh.py` after checking its prerequisites and unresolved source actions. |
| A particular source or finance change | Use the [command selector](docs/database_build_and_refresh.md#choose-the-right-refresh-command) and the relevant finance instructions. A partial update must retain its stated scope. |

The integrated-refresh preflight is available as
`.\.venv\Scripts\python.exe run_system_refresh.py --check` on Windows or
`.venv/bin/python run_system_refresh.py --check` on macOS/Linux. It reports known
requirements without downloading or rebuilding. It does not check every source
file or prove the full data transfer is complete. Redfin county now uses the
official successor download and replaces its complete active history after
validation; its archived raw vintages remain unchanged. The all-source command
can publish validated updates with code 2 when other sources or finance products
are retained. Read the retained-source report; a code-1 run is not complete.

After a build or refresh, inspect its logs and run validation separately:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage validate
```

**macOS/Linux Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage validate
```

**D. Reopen the data after a successful update.** Use the writable DuckDB command
in [step 4](#4-open-duckdb-and-run-your-first-query), or launch a fresh browser
page using [step 7](#7-csv-downloads-as-an-alternative). Keep the browser's new
launcher terminal open. Re-select filters, preview the data, and download any
CSV again. The update command does not automatically reopen the browser.

## Collaborate on the full project

Every collaborator uses the project code, required working data, and actual
DuckDB database. **Pull accepted code → rebuild or refresh locally → validate →
open DuckDB or reopen the browser.** Shared code and metadata changes use Git
commits, pushes, and pull requests. Ignored source archives, build inputs, and
database files need separate provisioning as described in step 3; the exact
Version A benchmark and its freeze manifest are included in Git.

Git does not synchronize two open databases or merge independent SQL edits.
Record changes intended for everyone in reproducible Python or SQL, with the
relevant definitions and tests, so they can be applied to each working database.

### One-time setup for collaborators

Steps 1–4 cover GitHub CLI sign-in, Python, working-data provisioning, and direct
database access. Repository access permits code collaboration; source credentials
and permission to use restricted data are separate. Credentials remain outside
tracked project files. Collaborators use normal working branches, with `main`
holding accepted changes.

### Commit and push accepted changes

This sequence uses the maintainer's `main` branch when direct pushes are permitted.
If a change requires a pull request, the maintainer starts with the contribution
branch sequence below **before editing or building**, keeping local `main`
unchanged until that request is merged.

**A. Pull the accepted code, then build.** The maintainer closes database
applications and enters the existing build workspace. GitHub CLI sign-in from
step 1 must already be complete. The following Git commands work in both Windows
PowerShell and macOS/Linux Terminal, one line at a time:

```text
git status --short
```

The status must be empty before switching branches or pulling. Existing local
work is preserved and reconciled first. Once reviewed contributions have been
merged into GitHub's `main`, the maintainer runs:

```text
git switch main
git pull --ff-only origin main
```

If the pull fails, the maintainer stops and resolves the reported issue before
building. `git pull` retrieves code and tracked metadata; it does not download
provider observations or replace `database/housing.duckdb`.

The maintainer installs the pulled code's requirements. **Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**macOS/Linux Terminal:**

```bash
.venv/bin/python -m pip install -r requirements.txt
```

The maintainer then builds the intended database using the
[build and refresh guide](docs/database_build_and_refresh.md). The command
depends on the change and available source inputs. Redfin county uses its
validated successor download. Zillow prices and rents use one complete
release per source. Other sources and finance products can
still require manual action. Report the actual updated sources and coverage;
code 2 does not mean every source is current.

**B. Validate before the final review and commit.** The maintainer closes DuckDB
with `.quit`, stops the Data Browser with **Ctrl+C** in its terminal, and closes
Python database connections. The following commands run in the project folder,
one at a time, stopping on any failed check.

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests
.\.venv\Scripts\python.exe run_pipeline.py --stage validate
git status --short
```

**macOS/Linux Terminal:**

```bash
.venv/bin/python -m pytest -q tests
.venv/bin/python run_pipeline.py --stage validate
git status --short
```

Pipeline validation regenerates tracked `metadata/source_coverage.csv` and may
update the database's QA tables. The resulting metadata changes belong in the
review; they must not be reverted merely to obtain a clean checkout.

**C. Review, commit, and push.** After both checks pass, the maintainer reviews
the resulting files. These commands work on both platforms:

```text
git status --short
git diff
```

The example below stages `metadata/source_coverage.csv`. The maintainer replaces
or extends that path list with the actual reviewed code, configuration, and
metadata files reported above. New files also require inspection before staging.
Raw archives, credentials, and `.duckdb` files stay outside the Git commit.

```text
git add -- metadata/source_coverage.csv
git diff --cached
```

The staged diff must contain only the intended changes. The maintainer then
commits them with a message describing the actual update:

```text
git commit -m "Update database build and source coverage"
```

If there are no changes to commit, the maintainer skips staging and committing.
For a maintainer authorized to push directly to `main`, the next commands are:

```text
git push origin main
git status --short
```

Confirm that the push succeeded and review the final status.
An `Everything up-to-date` response is normal when that commit is already on
GitHub. If a push is rejected, the existing local commit is preserved
and reconciled with the maintainer before retrying; a force push is not used.
The new-contribution recipe below starts from remote `main` and does not carry
over an unpublished commit already made on local `main`. Unrelated local work is
preserved and resolved. Database applications remain closed.

After the push succeeds, collaborators follow step 8 to pull the accepted code
and update their working databases. Newly required inputs must be provisioned
with their matching provenance. A push alone does not send ignored observations or
change another person's database.

### Contributing changes to the shared database

A **pull request** proposes merging a branch's changes into `main`. It is
different from `git pull`, which updates a local branch from GitHub. This sequence
is for contributing code or documentation; updating the working database follows
step 8. All Git and `gh` commands below work in both Windows PowerShell
and macOS/Linux Terminal, inside the project folder, after GitHub sign-in.

**A. Start a new contribution before editing.** The collaborator closes database
applications and checks for local code changes:

```text
git status --short
```

The status must be empty. Existing work is preserved first; an existing proposal
continues on its own branch. For a new proposal, the collaborator runs:

```text
git fetch origin
git switch -c codex/update-model-query origin/main
```

`codex/update-model-query` is an example new branch name. The collaborator chooses
a distinct descriptive name for each proposal and uses the same name in the push
and pull-request commands below. It starts the proposal from current remote
`main` without deleting saved branches.

**B. Install requirements, edit, and check the change.** The collaborator runs
the matching package command. **Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**macOS/Linux Terminal:**

```bash
.venv/bin/python -m pip install -r requirements.txt
```

Reusable SQL belongs in `sql/`; Python changes belong in the appropriate existing
module under `src/`. The collaborator makes the proposed edits, runs applicable
checks, and updates tests, variable definitions, and the transformation log when
methods change. The pull request states the checks actually run and any missing
build inputs. A collaborator with the required inputs performs the build and
database validation before sharing the result. Database experiments use a separate local
copy; edits typed only into DuckDB are not captured by Git.

**C. Commit and push the proposal branch.** The collaborator reviews the changes:

```text
git status --short
git diff
```

The next example assumes `sql/model_input.sql` is the edited file. The collaborator
substitutes the actual reviewed paths and includes the relevant tests and metadata.

```text
git add -- sql/model_input.sql
git diff --cached
```

After confirming the staged diff and choosing an accurate commit message:

```text
git commit -m "Update model input query"
git push --set-upstream origin codex/update-model-query
```

**D. Open the pull request after the push succeeds.**

```text
gh pr create --base main --head codex/update-model-query
```

The terminal prompts for a title and description. The collaborator describes the
change, its purpose, actual validation, and remaining limitations, then submits
the request. The command prints its GitHub URL. For requested revisions, the
collaborator edits on the same branch, repeats review/staging/commit, and runs
`git push`. Those commits update the existing pull request; a second request is
unnecessary.

### Review a pull request and receive the merged code

**A. The maintainer locates and reviews the request.** These commands run in the
project folder on either platform:

```text
gh pr list --base main --state open
```

The list includes each request's number. `123` below is only an example and is
replaced with the actual number:

```text
gh pr view 123 --web
```

The maintainer reviews the diff, validation evidence, and any required checks or
approvals on GitHub. Opening the request does not merge it. After review is
complete, an authorized maintainer can merge from the terminal:

```text
gh pr merge 123
```

The command prompts for an allowed merge method. A blocked or queued merge must
finish before the maintainer proceeds; the GitHub request must show **Merged**.

**B. The maintainer retrieves the merged code.** After closing database
applications and confirming `git status --short` is empty:

```text
git switch main
git pull --ff-only origin main
```

Each collaborator then follows step 8: install requirements, obtain any newly
required inputs, rebuild or refresh the affected products, validate, and reopen
the database or browser. A merged pull request alone does not update any
collaborator's DuckDB file. Review and commit intended generated metadata through
the same contribution process.

### Existing databases and local changes

The working file stays at **`database/housing.duckdb`**. Queries and permitted SQL
writes operate on that file. Builders can recreate pipeline-managed tables, so
save experiments separately and express shared transformations in project code.
An ordinary Git commit does not capture database edits, raw archives, or ignored
build products. `git status` cannot serve as a backup check for those files.

Close database applications normally before rebuilding or transferring files.
Preserve needed local database changes and inputs before replacement. A remaining
`.wal` belongs with its database for recovery; never delete it to bypass a lock.
Raw archived vintages remain immutable. This workflow does not create automatic
database backups or perform background synchronization.

## Troubleshooting

| Symptom | Resolution |
|---|---|
| `'Set-Location'`, `'Get-Location'`, or `'Test-Path'` is not recognized as a command | Command Prompt is open. The collaborator enters `powershell` and confirms the prompt starts with `PS` before retrying the guide's PowerShell commands. |
| `git` or `py` is not recognized | Install the tool, reopen PowerShell, and repeat the version check. |
| `pymanager` is not recognized | This command requires the Python install manager. Complete its installation and reopen PowerShell; if Python 3.11 is already installed, use the version check in step 1 instead. |
| A prompt showing `>>>` | Python is open. The collaborator enters `exit()` and then opens Windows PowerShell from Start or Terminal on macOS/Linux. |
| A prompt showing `>>` after pasting | PowerShell is waiting for the rest of an incomplete command. Press Ctrl+C, then copy the complete command again, including both closing quotes and parentheses. |
| Cannot find `requirements.txt` or `run_query.py` | The terminal is probably in the wrong folder. The collaborator follows [Return to the project folder](#return-to-the-project-folder-in-powershell), then retries the failed command. |
| Clone destination already exists | The collaborator enters the existing folder and continues with step 2. Step 8 applies only after initial setup is complete. |
| Python environment is missing | Run step 2 inside the project folder. |
| Package installation reports an error | Stop before the next step. Check the internet connection and Python version; give the complete error to the maintainer if retrying does not resolve it. |
| Database not found | Complete step 3; cloning alone does not provide the database. |
| Missing raw archives, local source manifests, or supporting finance inputs | Complete the working-data provisioning in step 3; `git pull` does not supply these ignored files. |
| `Version A freeze mismatch` | Follow [the freeze migration/check instructions](docs/database_build_and_refresh.md#version-a-freeze-in-new-and-existing-checkouts). All 18 freeze inputs are supplied by Git; preserve local edits, pull the correction, and verify exact hashes. Do not regenerate the benchmark or edit its manifest. |
| Redfin county successor refresh fails validation | Inspect the source status and publication report. Raw archives remain immutable; a failed candidate does not replace live DuckDB. |
| GitHub authentication fails | Run `gh auth status` and complete step 1 with the repository-authorized account. |
| `duckdb.exe` cannot be found | Return to the project folder and rerun step 2's `pip install -r requirements.txt` command. |
| SQL produces a PowerShell error | Start DuckDB first; paste SQL at its `D` prompt. |
| DuckDB says a table or column is missing | Use the SQL guide's table/column discovery; confirm the local build contains the product. |
| DuckDB reports a file lock | Close other database sessions and any active build before reconnecting. |
| CSV launcher closes / nothing appears | Use the PowerShell launch instructions in the [CSV guide](docs/query_and_export_commands.md#browser-downloads). |
| CSV browser port already in use | Use the earlier launcher's page or stop that launcher before reopening. |
| Browser cannot reach the database | Keep the launcher running; reopen it if closed. |
| No matching rows or variables | Reset filters, check coverage, and widen the date range. |
| Restricted HUD-USPS download refused | Licensed detail is excluded from ordinary exports; select public measures. |
| macOS `git status --short` lists only untracked `.DS_Store` files | These are Finder display settings. In Terminal inside the project, the collaborator runs `printf '\n.DS_Store\n' >> .git/info/exclude`, then repeats `git status --short`. This ignores those filenames throughout the local checkout without deleting files or changing the shared project. |
| `git commit` reports `Author identity unknown` | The contributor sets a repository-local identity with `git config user.name "Contributor Name"` and `git config user.email "GITHUB_EMAIL_ADDRESS"`, replacing both example values with the contributor's name and GitHub-associated email or GitHub-provided no-reply address, then retries the commit. |

When asking for help, the collaborator includes the step number, the command
entered, and the full error text. A screenshot can help for a browser or File
Explorer problem. The original message helps the maintainer identify the cause.

## Where to find things

This README covers the current research workflow, setup and the first SQL query.
The guides below cover maintained methods and results. Superseded narrative
reports remain in Git history or the ignored local archive.
Each top-level module folder has a short `README.md` explaining its role,
key files, and inputs/outputs. Nested modules are described in their parent guide.

| Guide | Read it for… |
|---|---|
| [Current model results](docs/forecasting_results.md) | Selected models, comparison evidence, actual training dates, and published result files. |
| [Assumptions and failure register](docs/forecasting_assumptions_and_failures.md) | Input/model assumptions, exclusions, failed specifications, fallbacks, and unresolved work. |
| [Forecasting reproduction](docs/forecasting_finalization.md) | Fixed specifications, model selection, county/ZIP scope and the C2 training sequence. |
| [October 2025 interpolation](docs/forecasting_interpolation.md) | Reason for the missing values, exact estimates, provenance, timing restrictions, and sensitivity tests. |
| [Native Stata](stata/README.md) | Separate native code, estimation inputs, execution steps, and unverified items. |
| [DuckDB SQL guide](docs/duckdb_sql_guide.md) | Primary workflow: view tables, query data, and prepare model inputs. |
| [Data inventory and limitations](docs/data_inventory_and_limitations.md) | Available layers, coverage records, missing targets, and limitations. |
| [CSV browser and export commands](docs/query_and_export_commands.md) | Alternative downloads, Excel import, repeatable export filters, and metadata meanings. |
| [Database build and refresh](docs/database_build_and_refresh.md) | Acquisition, rebuilds, updates, provenance, and QA. |
| [Source definitions and methods](docs/source_definitions_and_methods.md) | Rental availability, insurance, debt, construction, eviction, and supplemental homelessness sources. |
| [Housing finance versions](docs/housing_finance_versions.md) | Benchmark A, retrospective B, and real-time C. |
| [County and ZIP housing indicators](docs/county_and_zip_housing_indicators.md) | Momentum, tightness, valuation, heat, and market regimes. |

| Folder or file | Contents |
|---|---|
| `Open_Data_Browser.cmd` | Windows launcher for the alternative CSV browser. |
| `run_system_refresh.py` | One-command data refresh and rebuild; see the update schedule in the build and refresh guide. |
| [docs/](docs/README.md) | Index of the maintained modeling and database guides. |
| `metadata/data_dictionary.csv` | Variable names, IDs, definitions, units, and classifications. |
| [metadata/](metadata/README.md) | Inventories, coverage, provenance, audit evidence, and frozen model parameters. |
| [config/](config/README.md) | Sources, variables, geography references, and method settings. |
| [database/](database/README.md) | Local DuckDB file used for SQL and analysis; not included in Git. |
| [data/](data/README.md) | Storage-layer map for source archives, clean inputs, and final analytical products. |
| [output/](output/README.md) | Generated CSVs, coverage, QA reports, and local historical report archives. |
| [src/](src/README.md) | Pipeline and modeling modules and their responsibilities. |
| [stata/](stata/README.md) | Separate native Stata/Mata code and execution guide. |
| [scripts/](scripts/README.md) | Source refresh helpers, audits, browser page, and numeric evidence exports. |
| [sql/](sql/README.md) | Saved model-input query, database schemas, optional views, and checks. |
| [tests/](tests/README.md) | Verification and required local fixtures. |

Metro variables and finer-geography alternatives are covered in the
[data guide](docs/data_inventory_and_limitations.md#metro-variables-and-finer-geography-alternatives).
The standalone progress report has been absorbed there.

For current variable definitions, use the [data dictionary](metadata/data_dictionary.csv),
which contains 559 IDs. The generated Excel catalog is `metadata/data_catalog.xlsx`
in a local build.
[Source coverage](metadata/source_coverage.csv) and the
[dataset inventory](metadata/analytical_dataset_inventory.csv) describe the
maintained build. The local database's contents determine which data are available.

The [housing finance guide](docs/housing_finance_versions.md) compares Versions A/B/C.
Current source adapters and accepted-history rules are documented in the
[build and refresh guide](docs/database_build_and_refresh.md) and
[source methods](docs/source_definitions_and_methods.md). The live database's
nonmissing coverage, rather than geography registration or an older report,
determines whether an input can be used in a new forecast.
