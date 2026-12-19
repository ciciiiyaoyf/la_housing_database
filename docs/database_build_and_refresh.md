# Database build and refresh

All `--stage refresh` selections publish a validated candidate database with
its matching transformation history and current audit records embedded. Cleaning
cannot remove downstream method history. CSV audit mirrors are recoverable from
the accepted database; read the [audit and repair guide](transformation_audit.md)
for the history tables, migration command, and interrupted-write recovery.

This guide is for everyone working with the complete project and local database.
For first-time installation, complete the [README setup](../README.md#2-set-up-the-project).
For analysis, start with the [DuckDB SQL guide](duckdb_sql_guide.md).
For optional CSV downloads, use the [Data Browser instructions](query_and_export_commands.md#browser-downloads).
The commands here rebuild or update local research products; they are not a
complete database installation recipe for a fresh clone.

## Provision the full working project

Each person works with the Git checkout and the actual writable
`database/housing.duckdb` file, together with the inputs needed to maintain it.
Git synchronizes code, configuration, SQL, documentation, tracked metadata, and
every file in the Version A freeze manifest. This includes the exact accepted
`data/final/housing_finance_benchmark.parquet`; no separate ZIP is needed for the
freeze. Git excludes the DuckDB file, raw archives, other generated data and
supporting benchmark inputs, and local raw-file manifests. A clone or pull
therefore does not transfer the maintained database or its complete build inputs.

After cloning and setting up a local Python environment, obtain the permitted
working data from the project maintainer through the agreed file-transfer method.
Preserve the project's relative paths, original archived filenames, checksums,
and matching manifests. The full provision includes the actual database,
required raw/manual/supporting files, and the eligible finance inputs and existing
immutable C vintages needed for the
intended products. Include required provenance evidence under `output/qa/`,
especially `output/qa/hsh_quarterly_reports/inventory.json`, which county-report
validation reads. Source permissions still apply to licensed detail. Do not
replace an existing working database or local edits without preserving them first.

Confirm that `database/housing.duckdb` exists before opening it: DuckDB can create
an empty database when given a nonexistent path. From the project folder, open
the actual database in the writable CLI with the command for your computer.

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

The first command must find the file before running the second. Exit the DuckDB
session with `.quit` before a build, validation, or refresh. These commands open
the working database directly; local SQL edits are not synchronized by Git.
Save reproducible changes in SQL/Python and commit them for others to apply.

`run_system_refresh.py` requires an existing accessible database and verifies the
frozen Version A inputs before doing any acquisition. It is not an initial-data
installer. A fully provisioned archive set can support the
[offline general rebuild](#rebuild-from-existing-archives), but that command does
not create missing manual inputs or reconstruct all finance products. See
[What a rebuild requires](#what-a-rebuild-requires) before running it.

## Pull the current code before refreshing

Follow this sequence **before** a new refresh, while the checkout
is clean. It assumes the GitHub CLI installation and sign-in in README step 1
are complete. Close DuckDB with `.quit`, close the old Data Browser tab, stop its
server with **Ctrl+C** in its terminal, and close Python database connections.
For a checkout created before the frozen benchmark was tracked, first preserve
its older local benchmark using the [one-time migration below](#version-a-freeze-in-new-and-existing-checkouts).

The existing build folder is opened in the appropriate terminal.
**Windows PowerShell:**

```powershell
Set-Location -LiteralPath (Join-Path $HOME 'Downloads\la_housing_database')
```

**macOS/Linux Terminal:**

```bash
cd "$HOME/Downloads/la_housing_database"
```

The following Git commands work on both platforms. First:

```text
git status --short
```

The status must print nothing. Any existing local work is preserved and reconciled
before proceeding. When working on `main`, the next commands are:

```text
git switch main
git pull --ff-only origin main
```

Each line runs separately. A failed pull stops the sequence; a forced reset or
force push is not a remedy. This downloads accepted code, tracked metadata, and
the frozen Version A benchmark, not raw provider archives or the DuckDB file. Each working project updates its
local database with the supported build or refresh workflow after inputs are provisioned.

Install the pulled code's packages. **Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**macOS/Linux Terminal:**

```bash
.venv/bin/python -m pip install -r requirements.txt
```

Then choose the refresh scope below. A code or method change
requiring review starts on a contribution branch before editing or refreshing;
the [branch and pull-request commands](../README.md#contributing-changes-to-the-shared-database)
describe that route. Pulling or switching branches is not an extra step after a
refresh has already generated uncommitted metadata.

### Version A freeze in new and existing checkouts

A new clone includes all 18 files required by `metadata/version_a_freeze_manifest.csv`.
The benchmark is a narrow exception to the ignored generated-data policy.
`.gitattributes` preserves the exact bytes of the frozen text files, including
their existing mixed line endings. Cloning on macOS or Linux therefore does not
change their checksums. Refresh continues to reject genuinely missing or changed
frozen files; the guard is not disabled.

**Existing checkout: preserve an older local benchmark before the first pull of
this correction.** Close database readers, reconcile any tracked local edits,
and run the command for your platform from the project folder. It copies an
existing benchmark to a new timestamped folder under `output/archive/`; a missing
benchmark needs no backup. It does not modify the database or raw archives.

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; from datetime import datetime, timezone; import shutil; p=Path('data/final/housing_finance_benchmark.parquet'); b=Path('output/archive/version_a_before_git')/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'); b.mkdir(parents=True, exist_ok=False) if p.is_file() else None; shutil.copy2(p, b/p.name) if p.is_file() else None"
```

**macOS/Linux Terminal:**

```bash
.venv/bin/python -c "from pathlib import Path; from datetime import datetime, timezone; import shutil; p=Path('data/final/housing_finance_benchmark.parquet'); b=Path('output/archive/version_a_before_git')/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'); b.mkdir(parents=True, exist_ok=False) if p.is_file() else None; shutil.copy2(p, b/p.name) if p.is_file() else None"
```

Then follow the normal clean-checkout pull sequence above. After installing the
pulled requirements, verify the freeze and preflight. Run one command at a time,
stopping on a failure:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_version_a_freeze.py
.\.venv\Scripts\python.exe run_system_refresh.py --check
```

**macOS/Linux Terminal:**

```bash
.venv/bin/python -m pytest -q tests/test_version_a_freeze.py
.venv/bin/python run_system_refresh.py --check
```

The freeze test needs no database. Integrated preflight also needs the provisioned
working database and can return code 2 for unresolved source
actions after the freeze passes. Review those actions before refreshing. If the
freeze still fails, preserve local edits and confirm that the corrected commit
was pulled in full. Do not force-reset the project, delete raw vintages, rewrite
checksums, or rebuild Version A to bypass a mismatch.

**Maintainer publication:** publish `.gitattributes`, `.gitignore`, the accepted
benchmark, and all 17 accepted frozen text files together. From the maintained
working copy whose freeze test passes, explicitly stage the text bytes with:

```text
git add -- .gitattributes .gitignore data/final/housing_finance_benchmark.parquet
git add --renormalize -- run_version_a.py config/version_a_benchmark.yaml config/version_a_variables.yaml metadata/version_a_source_status.csv metadata/version_a_transformation_catalog.csv src/benchmark
```

Include the regression tests and documentation in the reviewed change, then use
the normal commit/review/push workflow. Publishing only the attributes leaves
older LF-normalized Git blobs in place. Keep the freeze manifest unchanged.

## Choose the right refresh command

**For the usual whole-project update before modeling, use `run_system_refresh.py`.**
It uses each source's configured method. The four active Zillow price and rent
feeds each supply a complete verified history. It verifies frozen Version A,
rebuilds B and adds or validates a C cutoff. This command includes the
general refresh.

Enter commands in **Windows PowerShell** or **macOS Terminal**, inside the project
folder, after closing database readers as explained below. Choose **one** workflow
from this table and copy only the command for your operating system; the rows are
alternatives, not a sequence to run from top to bottom.

| What you want to update | Command |
|---|---|
| **Normal update before modeling** including eligible sources, B/C and integrated validation | **Windows:** `.\.venv\Scripts\python.exe run_system_refresh.py`<br>**macOS:** `.venv/bin/python run_system_refresh.py` |
| General sources and general database products only; finance B/C are not recomputed | **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh` |
| Integrated runner with existing finance B/C preserved, including full-history Zillow updates | **Windows:** `.\.venv\Scripts\python.exe run_system_refresh.py --skip-version-b --skip-version-c`<br>**macOS:** `.venv/bin/python run_system_refresh.py --skip-version-b --skip-version-c` |
| All four Zillow county/ZIP price and active rent sources, including revisions | **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source zillow`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source zillow` |
| The same Zillow-only update through the integrated runner, retaining finance B/C | **Windows:** `.\.venv\Scripts\python.exe run_system_refresh.py --source zillow --skip-version-b --skip-version-c`<br>**macOS:** `.venv/bin/python run_system_refresh.py --source zillow --skip-version-b --skip-version-c` |
| One general source, for example LAUS | **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source bls_laus_la_county`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source bls_laus_la_county` |
| Both Redfin county and ZIP sources together | **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source redfin`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source redfin` |

Every `--stage refresh` command includes acquisition, cleaning, harmonization,
DuckDB rebuilding, validation, catalog updates, and CSV exports. **You do not
run a separate `clean` command after a successful refresh.** The integrated
`run_system_refresh.py` command includes that general refresh and the integrated
finance updates. Running both all-source commands would repeat acquisition.

An **unfiltered all-source refresh** checkpoints generated source products before
cleaning each source. A failed acquisition or clean retains that source's accepted
data; a failed clean restores its generated products and accepted transformation
records. Provider holds and unavailable manual inputs remain explicit actions.
Eligible sources continue. The combined candidate DuckDB must pass structural QA
before replacing the live database. An absent accepted baseline or a failed
restoration is fatal; the command cannot invent a fallback. Targeted `--source`
commands remain strict and stop when their selected scope is blocked.

**Zillow history.** Both unfiltered commands apply historical revisions,
including changes to previously missing values. The first update after upgrading
should refresh all four feeds to remove any existing mixed histories.
The integrated runner also uses the accepted county ZHVI observations for
[finance B/C](housing_finance_versions.md#routine-refresh). Use
`--skip-version-b` or `--skip-version-c` to leave a particular product
unchanged. Using both flags limits the update to general data. The usual
update needs neither flag. Source checks and validation still apply.

The `zillow` group selects exactly `zillow_county_zhvi`, `zillow_zip_zhvi`,
`zillow_county_zori_smoothed_sa`, and `zillow_zip_zori_smoothed_sa`. All four
use the full release even when the final month is unchanged. The latest
file supplies all overlapping dates. Nulls and omitted ZIPs remain unavailable
in the active feed. The immutable archives retain older releases. Inspect
`metadata/source_refresh_status.csv` and the four
`output/coverage/<source_id>_latest_verified_history.json` files for
revisions, gaps and geography changes. The source audit records the SHA-256 of
both the source and its clean Parquet. A failed combined candidate restores
the working clean and analytical Parquets from this run's checkpoints.
Zillow refreshes reject `--start-date` and `--end-date` to avoid truncation.
Apply analytical date restrictions in queries or selected exports after refresh.

A source filter limits which general provider inputs are downloaded and cleaned.
Shared general tables are rebuilt using those inputs and other data already
stored locally. The integrated runner still attempts B/C unless explicitly skipped.
On a filtered run it uses local NMDB if available and only tries to fetch
missing NMDB when online acquisition is allowed. The `local_editions` group
stays offline.
For example, the combined ZIP panel still needs current Zillow ZIP-month keys to
include new Redfin months; the full accepted Redfin subset remains in its clean
and fact tables.

Redfin county also replaces the complete active history. The same refresh
command applies both providers' policies. County-only and combined Redfin refreshes
validate a candidate database before publication. See [Redfin downloads](#redfin-downloads).

## Refresh everything before modeling

For an existing Mac installation with missing working products, see the
[repair and update command](../scripts/README.md#repair-and-update-the-working-project).
It runs the integrated refresh below after local recovery. A general refresh
can retain verified HUD–USPS tables without separately exporting restricted
files. The general phase carries the accepted finance B/C tables and their
lineage forward together until the finance phase can publish its updates. The candidate
also keeps exact [historical archive identities](../metadata/README.md) for
retained observations if the local download history started later. The
maintenance logs distinguish these retained inputs from fresh acquisitions.

For a provisioned research workspace, this is the normal command for updating the
configured sources and rebuilding the validated database using per-source policies.
The [dataset schedule below](#dataset-update-schedule) lists every source, its release
cadence, and the fixed-edition or manual exceptions. A provider's newest available
release can still describe an earlier month, quarter, or year.

**Where to run it:** in **Windows PowerShell** or **macOS Terminal**, inside `la_housing_database`, as
explained in [Open the working folder](#open-the-working-folder-and-run-commands).
Exit DuckDB with `.quit`, stop its graphical UI, stop the Data Browser with Ctrl+C,
and close Python sessions connected to the database. The runner checks database
access before downloading. It also requires the existing source archives and frozen
finance inputs described under [What a rebuild requires](#what-a-rebuild-requires).

For a whole-project update including finance B/C, enter **this one command**
and press Enter:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_system_refresh.py
```

**macOS Terminal:**

```bash
.venv/bin/python run_system_refresh.py
```

It attempts eligible provider acquisition, checks and cleans each source using
its configured method, rebuilds general analytical products, and validates the
candidate database before publication. It registers unit/temporal metadata and
updates exports. The national Redfin ZIP CSV was about 2 GB in December 2026.
The transfer can take more than 15 minutes. Failed or held sources retain their accepted data
and appear in the full source report. Missing accepted baselines, restoration
failures, and structural database QA errors stop completion.

The finance phase checks the official FHFA quarterly release and rebuilds
Version B from frozen A and supporting inputs. A provider outage with a
verified archive allows B to use that archive with a warning. If no usable
NMDB balance series exists, the runner reports B as unavailable for rebuild
and can still process C. See the [finance input rules](housing_finance_versions.md#routine-refresh).

Version C's default cutoff is **today's UTC date**. If that cutoff already exists, its
immutable observations and lineage are validated and reused. Later downloads on
the same day can update general/B products, but cannot overwrite that C vintage.
Frozen Version A and its finance input vintages remain unchanged. For an explicit
historical cutoff, follow [Finance layers and integrated refresh](#finance-layers-and-integrated-refresh).

When your terminal prompt returns, immediately check the exit code using the
command for your operating system:

**Windows PowerShell:**

```powershell
$LASTEXITCODE
```

**macOS Terminal:**

```bash
echo $?
```

| Exit code | Meaning and next step |
|---|---|
| `0` | The configured refresh and integrated checks completed. Review coverage and the fixed-edition/finance limitations before selecting model inputs. |
| `2` | Eligible updates were published after validation, while some sources or finance products retained prior data. Read each reported action; the command has not verified every source or product as current. |
| `1` | A fatal preflight, missing-baseline, restoration, build, or structural QA failure prevented completion. Inspect the run logs before treating any generated product as a completed update. |

Read `metadata/source_refresh_status.csv` for each source's acquisition result,
latest clean observation, and required action. Read the newest
`metadata/system_refresh_run_log.csv` row for `general_completed`,
`version_b_rebuilt`, `version_c_action`, `integrated_completed`, `status`, and `error`.
These fields record completed work, including whether C was newly built or reused.
The QA and coverage reports are under `output/qa/` and `output/coverage/`.

Use `.venv/bin/python run_system_refresh.py --report` on macOS or
`.\.venv\Scripts\python.exe run_system_refresh.py --report` on Windows to
list the latest source failures and holds by name and reason. If a matching
integrated run exists, the report includes the finance actions and latest
populated LA months. See [how to check individual measures](housing_finance_versions.md#routine-refresh).
A filtered general refresh covers only its selected sources.
For each completed set of source attempts, the full report is also saved in
`output/refresh/<run_id>/source_refresh_status.csv`.

### Review historical revisions

Use the regular unfiltered refresh after upgrading. It builds the two-file
IRS audit from the original inflow and outflow records. Keep the working
DuckDB, archives and local Parquets together. Git updates code and definitions.
It does not supply these local inputs.

The existing `--report` prints the revision paths for the corresponding
published runs. General sources and the integrated finance stage publish
separately. Each has a run directory under `output/refresh/`. Check
`publication.json` for `published: true` before using a report found by hand.
A failed candidate is diagnostic evidence only. If a source was retained
after failure, unchanged values do not establish provider freshness.

| File in the printed `revisions/` folder | What to check |
|---|---|
| `variables.csv` | Before and after counts, including series with no changes. |
| `observations.csv` | Source, variable, geography, date, prior and current values, units, filenames, checksums, vintages and retrieval times. |
| `largest_revisions.csv` | Largest absolute numerical change per variable, source and unit. The signed difference is current minus previous. |
| `files.csv` | Source files in both snapshots, including identical values downloaded again. |
| `period_checks.csv` | IRS directions and permit periods checked or reused by accepted sources. |
| `products.csv` | New and removed rows, changed numeric or boolean cells on matching keys, and affected columns. Finance has its own product comparison for B and C. |

The comparison matches source ID, variable ID, geographical ID and observation
date. A backfill fills an existing blank. A newly missing value leaves the
key in place. A removal drops a previously populated key. Historical additions
are new keys through the prior endpoint for that source and variable. Later
dates are new observations. Blank keys and changes of units are counted
separately. Fresh retrieval timestamps alone do not count as revisions.
Changes in derived tables can reflect several inputs or a method change.

An unavailable provider, failed cleaner or coverage regression leaves its
previous accepted data in place when possible. Other sources continue through
their independent downloads and checks. If a required fallback is missing,
the report records both causes and the remaining providers still run. The
database stays at its earlier version until all required inputs are available
and the candidate passes structural QA. Checkpoint failures, interrupts and
unsafe preflight conditions stop immediately. Explicit source selections
still require every selected source to pass before publication.

### Local editions

The regular refresh uses the following editions already held in the writable
project. It checks original file identities, dates, geography, variables and
values against stored clean and fact tables. A missing generated clean Parquet
can be restored from its matching physical table. A conflicting file or
incomplete database blocks publication. The check preserves recorded retrieval
dates and original provenance. It never creates a provider archive.

| Source | Stored period | What limits newer data |
|---|---|---|
| California AHS Table 14A | 2023 | [Census Table Creator uses a private API](https://www.census.gov/programs-surveys/ahs/tech-documentation/user-notes/ahs-table-creator-release-notes.html). The approved edition includes 18 estimates, 18 margins and one derived value. |
| Los Angeles County births | 2007–2024 | The [2025 birth release](https://wonder.cdc.gov/natality-current.html) is outside the accepted edition. The [WONDER API](https://wonder.cdc.gov/wonder/help/wonder-api.html) excludes county birth and death queries. |
| Los Angeles County historical deaths | 2007–2017 | The older mortality series ends here to avoid overlap with the next edition. |
| Los Angeles County recent deaths | 2018–2024 | A new annual county export and a review of coverage are required to extend the series. |
| HUD–USPS address vacancies | 2008 Q1–2026 Q1 | [HUD requires authorized access](https://www.huduser.gov/portal/datasets/usps.html). The project also fixes the ZIP crosswalk at 2026 Q1. Existing restrictions remain in force. |

On a Mac, close database readers and use the following command to check the
five editions without contacting providers or writing generated files.

```bash
.venv/bin/python run_system_refresh.py --check --source local_editions --skip-version-b --skip-version-c
```

Omit `--check` to restore missing clean files and rebuild the general database
from existing inputs, with full QA. The same local checks run in a normal
all-source refresh. A configured HUD token enables the usual authenticated
HUD freshness check during that full refresh. An explicit HUD-only request
still requires authorization.

The `--report` command distinguishes `verified_local_edition` from online
checks. For a filtered rebuild, ACS tables without local archives can appear
as `retained_outside_selection`. Their original observations must still match
the accepted database, working files and rebuilt candidate. Neither status
establishes provider freshness. Git supplies code and configuration. A new
checkout still needs a provisioned working database and supporting inputs.

### Recheck retained data after a refresh

Run `.venv/bin/python scripts/repair_workspace.py --validate` on macOS or
`.\.venv\Scripts\python.exe scripts\repair_workspace.py --validate` on Windows
before starting another download if a collaborator sees
`raw_repository_completeness` after publication. The check uses the current
source report and the matching DuckDB publication. The report must remain
in place. It verifies the original source identity, dates, geography, values
and missingness across clean tables, facts and working files. Before a new
publication it also compares the candidate to the previously accepted data.

`retained_observation_sources` in `config/pipeline.yaml` lists the ACS, AHS,
CDC WONDER and HUD–USPS series with this direct clean-to-fact correspondence.
HUD–USPS also requires its original inventory, 73 quarters of observations
and reconciliation of any stored detail tables. Verified retention produces
a `retained_observations_without_local_archives` warning. Unverified evidence
continues to block analytical validation. The raw inventory remains strictly
file-based and still shows `FAIL` for absent originals. A full rebuild from
raw data requires separate provisioning of those files.

To diagnose database access, the frozen benchmark, and known source actions without
starting downloads or rebuilding, use:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_system_refresh.py --check
```

**macOS Terminal:**

```bash
.venv/bin/python run_system_refresh.py --check
```

This preflight does not contact every provider or certify current releases.
Current Redfin limitations are explained under [Redfin downloads](#redfin-downloads).
The command runs when you invoke it; it does not install a recurring schedule.

### Use the refreshed data in the CSV browser

**Stop the Data Browser before updating the database, then relaunch it and use
the newly opened page.** For datasets already available in its menu, the browser
reads `database/housing.duckdb` for each preview, CSV download, and
variable-definition download. Adding a database table does not automatically add
it to the browser menu; the new HSH and HDIS tables are not yet available there.
A source refresh also regenerates saved exports under `output/exports/`.

1. Before a database rebuild or refresh, close the old Data Browser tab,
   stop its server with **Ctrl+C** in its terminal, and close other database
   readers. Closing the browser tab alone does not stop the server.
2. Run your chosen build or refresh command. Wait for
   success, check its exit code, and review the source actions and QA results for
   a refresh. A failed refresh can leave partially updated products; opening the
   browser does not prove success. Close any DuckDB CLI session before continuing.
3. Relaunch the Data Browser with the command for your computer below. Enter it
   in **Windows PowerShell** or **macOS/Linux Terminal**, inside the project folder.

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_data_browser.py --open-browser
```

**macOS/Linux Terminal:**

```bash
.venv/bin/python run_data_browser.py --open-browser
```

4. Use the newly opened page, choose the dataset and filters, and click
   **Preview data** again. Leave the **Through** date blank to include all
   available later dates; an old end-date filter will still exclude new months.
5. Click **Download CSV** for the updated selection. Previously downloaded files
   in your Downloads folder remain saved copies; download a new copy when needed.

The browser reflects the scope of the completed refresh. A selected-source update
updates that source and its rebuilt general products; finance B/C require the
whole-project workflow. Frozen products and existing information-cutoff vintages
retain their documented rules. Opening the browser itself does not fetch releases
from providers.

## Dataset update schedule

This is the complete update list: **61 configured general source datasets, 8 separately managed finance inputs, and 4 database products**. The same source can support several tables; these entries describe acquisition and rebuild responsibilities, not 73 unrelated provider downloads.

**Observation frequency** describes the periods represented by the values. **Provider release cadence** describes when files or new vintages are published. For example, DOL claims observations are weekly but its bulk file is updated daily. The linked dataset names lead to official provider evidence; release calendars can change.

For a normal update, use [Refresh everything before modeling](#refresh-everything-before-modeling). The source-specific commands below are for refreshing or troubleshooting one source. They acquire and rebuild that source through the general pipeline; they do not replace an integrated finance B/C refresh.

**Where to enter commands:** first follow [Open the working folder and run commands](#open-the-working-folder-and-run-commands), then paste one complete command into **Windows PowerShell** or **macOS Terminal**, in the project folder. Each runnable example provides both versions; choose only the one for your computer. Close database readers before updating. Paths such as `C:\path\to\official_ahs.csv` or `/path/to/official_ahs.csv` are placeholders to replace with the actual downloaded file path. The macOS commands also work in a Linux shell with the project environment installed.

| Refresh mode | Meaning |
|---|---|
| Automatic | The pipeline can request the configured official source; access errors and provider review holds still matter. |
| Manual | An official export or source-specific action is required; a routine command cannot certify a newer release. |
| Fixed edition | The command checks a named year, vintage, or file edition. Extending coverage requires a verified source/configuration review. |
| Frozen | Preserve the historical edition or benchmark and its immutable inputs. It is not supposed to advance during a routine refresh. |
| Derived | Recompute from eligible inputs; there is no separate provider download. |

A recent successful download is not proof that a provider published new observations. Read the action and notes, then check the refresh and coverage reports before selecting model inputs. In particular, the integrated runner preserves frozen A and existing C vintages.

### When a refresh does not add newer observations

**The following actions are for obtaining or accepting new editions.** Routine
use of verified [local editions](#local-editions) requires no manual download.
Use the trigger column to distinguish an action needed now from an edition change needed
when the provider publishes a successor. The detailed source sections below give
the update commands and import instructions.

| Dataset requiring manual action | When action is needed | Manual action required |
|---|---|---|
| HUD-USPS quarterly vacancies (`hud_usps_ncwm_quarterly`) | A newer release needs checking or coverage must extend beyond 2026 Q1. | Supply an authorized token locally. A maintainer must validate new quarters and extend both acquisition and cleaning, separating the observation end date from the ZIP-crosswalk vintage. Keep the approved weights fixed or publish a new allocation-method version. See [HUD-USPS source access and geography](source_definitions_and_methods.md#hud-usps-vacancy). |
| AHS California mortgage characteristics (`census_ahs_2023_ca_table14a`) | An updated official table is needed. | Manually export Table 14A from the official Table Creator with margins of error, then import the unchanged CSV. A different survey year also requires configuration and coverage review. See [wealth and debt surveys](#wealth-and-debt-surveys). |
| CDC WONDER natality and current mortality (`cdc_wonder_natality_county`, `cdc_wonder_ucd_2018_2024_county`) | A new final annual release is needed. | Manually export the official county tables and follow the source-specific provenance and archiving workflow. Preserve suppression markers. No generic local-file importer is implemented. See [population and migration](#population-and-migration). |
| Census PEP Vintage 2025 population and housing units (`census_pep_county_population_v2025`, `census_pep_county_housing_units_v2025`) | A newer annual vintage is published and needed. | A maintainer must select and verify the successor edition, then update and test its source configuration and field mappings. See [population and housing stock](#population-and-housing-stock). |
| SIPP 2025 debt and wealth tables (`census_sipp_2025_state_debt_2024`, `census_sipp_2025_state_wealth_2024`) | A newer survey/reference-year edition is published and needed. | A maintainer must verify the new workbook, reference year and definitions, then update and test the configured edition and extraction rules. See [wealth and debt surveys](#wealth-and-debt-surveys). |
| HUD PIT estimates (`hud_pit_coc_2007_2025`) | A successor to the configured 2007–2025 workbook is published and needed. | A maintainer must select the official successor workbook and validate its years, fields and Continuum of Care geography before extending coverage. See [housing insecurity](#housing-insecurity). |
| Current HVS state and metro vacancy files (`census_hvs_state_rental_vacancy`, `census_hvs_metro_rental_vacancy_2026`) | The provider moves to a new year-specific file or edition. | A maintainer must update and test the configured file selection and year coverage. Quarterly additions within a supported file are handled by normal refresh. See [vacancy](#vacancy). |

After completing the applicable manual action, use the source's command below or
the [whole-project refresh](#refresh-everything-before-modeling), then check its
reported results. Repeating refresh alone does not complete the actions listed here.

### Interest rates

National series. Monthly modeling aggregates retain source-specific rules and exclude incomplete months where required.
If FRED returns HTTP 403 for a public CSV, the downloader tries FRED's official
Excel download for the same series. Both formats retain original frequencies
and missing values. The archive records the actual file and URL.

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [Effective Federal Funds Rate [FEDFUNDS]](https://fred.stlouisfed.org/series/FEDFUNDS)<br>`fred_fedfunds` | Monthly | Monthly observations added after month end; FRED may revise history | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source fred_fedfunds`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source fred_fedfunds` | See group note above. |
| [2-Year Treasury constant-maturity yield [DGS2]](https://www.federalreserve.gov/releases/h15/about.htm)<br>`fred_dgs2` | Daily | Business days; FRED may post later than the originating provider | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source fred_dgs2`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source fred_dgs2` | See group note above. |
| [10-Year Treasury constant-maturity yield [DGS10]](https://www.federalreserve.gov/releases/h15/about.htm)<br>`fred_dgs10` | Daily | Business days; FRED may post later than the originating provider | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source fred_dgs10`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source fred_dgs10` | See group note above. |
| [Baa corporate spread over 10-Year Treasury [BAA10Y]](https://fred.stlouisfed.org/series/BAA10Y)<br>`fred_baa10y` | Daily | Business days; FRED may post later than the originating provider | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source fred_baa10y`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source fred_baa10y` | See group note above. |
| [Bank Prime Loan Rate [DPRIME]](https://www.federalreserve.gov/releases/h15/about.htm)<br>`fred_dprime` | Daily | Business days; FRED may post later than the originating provider | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source fred_dprime`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source fred_dprime` | See group note above. |
| [Secured Overnight Financing Rate [SOFR]](https://www.newyorkfed.org/markets/reference-rates/sofr)<br>`fred_sofr` | Daily | Business days; FRED may post later than the originating provider | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source fred_sofr`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source fred_sofr` | See group note above. |
| [Primary Mortgage Market Survey, weekly rates since 1971](https://www.freddiemac.com/pmms/docs/PMMS_Publication_Calendar.pdf)<br>`freddie_mac_pmms` | Weekly | Weekly on Thursday; Wednesday when Thursday is a US holiday | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source freddie_mac_pmms`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source freddie_mac_pmms` | Also supplies finance sensitivity calculations. Weekly observations remain distinguishable from monthly summaries. |

### Employment and prices

Use the provider calendar for actual release dates; observations and publication dates differ.

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [California and Los Angeles division CES industry employment and total-private average hourly earnings](https://www.bls.gov/schedule/news_release/metro.htm)<br>`bls_ces_ca_la_industry_earnings` | Monthly | Monthly; annual benchmark or seasonal revisions may also occur | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source bls_ces_ca_la_industry_earnings`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source bls_ces_ca_la_industry_earnings` | See group note above. |
| [ETA 539 daily-updated bulk file: California weekly initial and continued claims](https://oui.doleta.gov/unemploy/DataDownloads.asp)<br>`dol_ca_ui_claims` | Weekly | Daily bulk-file updates; new claims observations are weekly | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source dol_ca_ui_claims`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source dol_ca_ui_claims` | ETA539 revisions appear in the next daily file. California only; completed-month means require all component weeks. |
| [Local Area Unemployment Statistics, Los Angeles and seven comparable California counties](https://www.bls.gov/schedule/news_release/metro.htm)<br>`bls_laus_la_county` | Monthly | Monthly; annual benchmark or seasonal revisions may also occur | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source bls_laus_la_county`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source bls_laus_la_county` | See group note above. |
| [California Consumer Price Index, All Urban Consumers, annual average](https://www.dir.ca.gov/oprl/CAPriceIndex.htm)<br>`ca_dir_california_cpi` | Annual | Bimonthly publication; annual-average series adds completed calendar years | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source ca_dir_california_cpi`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source ca_dir_california_cpi` | DIR states updates in even-numbered months. The database uses the published annual-average series. |
| [Current Employment Statistics, Los Angeles-Long Beach-Anaheim MSA](https://www.bls.gov/schedule/news_release/metro.htm)<br>`bls_ces_la_metro` | Monthly | Monthly; annual benchmark or seasonal revisions may also occur | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source bls_ces_la_metro`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source bls_ces_la_metro` | See group note above. |
| [CPI-U All Items, Los Angeles-Long Beach-Anaheim published area](https://www.bls.gov/cpi/news.htm)<br>`bls_cpi_la_metro` | Monthly | Monthly; annual benchmark or seasonal revisions may also occur | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source bls_cpi_la_metro`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source bls_cpi_la_metro` | See group note above. |

### Income and output

Retain published vintage and units; state GDP and personal income do not become new monthly observations.

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [SQGDP9 California real GDP all industries](https://www.bea.gov/news/schedule)<br>`bea_ca_real_gdp` | Quarterly | Quarterly with annual revisions | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source bea_ca_real_gdp`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source bea_ca_real_gdp` | See group note above. |
| [SQINC1 Quarterly Personal Income by State](https://www.bea.gov/news/schedule)<br>`bea_state_personal_income` | Quarterly | Quarterly with annual revisions | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source bea_state_personal_income`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source bea_state_personal_income` | See group note above. |
| [CAINC1 Annual Personal Income by County](https://www.bea.gov/news/schedule)<br>`bea_county_personal_income` | Annual | Annual with revisions | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source bea_county_personal_income`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source bea_county_personal_income` | See group note above. |

### Home values and rents

For each Zillow feed the current official file replaces all active months after
coverage validation. A historical backfill, a revised null and a changed level
all come from this one release. Cleaning records every retrieval and preserves
older raw files. The only active rent index is smoothed, seasonally adjusted
ZORI. See the [Zillow history policy](source_definitions_and_methods.md#zillow-full-history-refresh)
for source keys, rebuild requirements, and finance B/C coverage.

For FHFA, selected state/metro series are quarterly; the county developmental index remains annual.

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [County ZHVI, all homes, middle tier, smoothed and seasonally adjusted](https://www.zillow.com/research/data/)<br>`zillow_county_zhvi` | Monthly | Monthly | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source zillow_county_zhvi`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source zillow_county_zhvi` | See group note above. |
| [ZIP ZHVI, all homes, middle tier, smoothed and seasonally adjusted](https://www.zillow.com/research/data/)<br>`zillow_zip_zhvi` | Monthly | Monthly | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source zillow_zip_zhvi`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source zillow_zip_zhvi` | See group note above. |
| [County ZORI, all homes plus multifamily, smoothed and seasonally adjusted](https://www.zillow.com/research/data/)<br>`zillow_county_zori_smoothed_sa` | Monthly | Monthly | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source zillow_county_zori_smoothed_sa`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source zillow_county_zori_smoothed_sa` | See group note above. |
| [ZIP ZORI, all homes plus multifamily, smoothed and seasonally adjusted](https://www.zillow.com/research/data/)<br>`zillow_zip_zori_smoothed_sa` | Monthly | Monthly | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source zillow_zip_zori_smoothed_sa`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source zillow_zip_zori_smoothed_sa` | See group note above. |
| [Purchase-Only House Price Index by State](https://www.fhfa.gov/data/hpi)<br>`fhfa_hpi_state_purchase_only` | Quarterly | Quarterly | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source fhfa_hpi_state_purchase_only`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source fhfa_hpi_state_purchase_only` | See group note above. |
| [Purchase-Only House Price Index for the 100 Largest Metropolitan Areas](https://www.fhfa.gov/data/hpi)<br>`fhfa_hpi_metro_purchase_only` | Quarterly | Quarterly | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source fhfa_hpi_metro_purchase_only`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source fhfa_hpi_metro_purchase_only` | See group note above. |
| [Developmental All-Transactions House Price Index by County](https://www.fhfa.gov/data/hpi)<br>`fhfa_hpi_county_annual` | Annual | Annual observations; publication/revision dates require provider review | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source fhfa_hpi_county_annual`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source fhfa_hpi_county_annual` | See group note above. |

### Home sales and listings

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [Housing Market Tracker monthly county data](https://www.redfin.com/news/data-center/downloads/)<br>`redfin_county_monthly` | Monthly | Monthly product; provider may revise history | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source redfin_county_monthly`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source redfin_county_monthly` | Official-index tracker and price-drop CSV bundle; full revised NSA county history, separately frozen normalization v2. |
| [Housing Market Tracker ZIP measures, rolling three months](https://www.redfin.com/news/data-center/downloads/)<br>`redfin_zip_monthly` | Overlapping 3-month windows | Monthly product; provider may revise history | **Automatic public-file download:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source redfin_zip_monthly`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source redfin_zip_monthly` | Resolves the official CSV from the provider index; see [Redfin downloads](#redfin-downloads) for versioned units and raw-only fields. National CSV stays raw-only; cleaning uses the versioned LA County ZIP reference. |

### Construction

Each full refresh checks the latest 24 published months of county and state
permits and the latest final county year. Earlier monthly and annual files
are rechecked once per UTC calendar quarter, except for the checksum-protected
April 2015 county file. A missing or invalid archive cannot count as an
already checked period. A retry can reuse validated periods from this quarter.
See `output/coverage/bps_revision_checks.csv` for the latest acquisition
attempts and `metadata/source_refresh_status.csv` for acceptance.

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [Building Permits Survey county monthly archive](https://www.census.gov/construction/bps/schedule.html)<br>`census_bps_county` | Monthly | Monthly; county/state data follow the revised-permits release | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_bps_county`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_bps_county` | See group note above. |
| [Building Permits Survey final annual county files, 1990-2025](https://www.census.gov/construction/bps/schedule.html)<br>`census_bps_county_annual_final` | Annual | Annual final release, usually in May | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_bps_county_annual_final`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_bps_county_annual_final` | See group note above. |
| [Building Permits Survey state monthly archive](https://www.census.gov/construction/bps/schedule.html)<br>`census_bps_state` | Monthly | Monthly; county/state data follow the revised-permits release | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_bps_state`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_bps_state` | See group note above. |

### Population and housing stock

The Vintage 2019 sources are historical baselines. Retain them; do not replace their archived files with a newer vintage.

For the Vintage 2025 sources, re-download checks that named edition only. A newer vintage requires an explicit source/configuration and comparability review.

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [Vintage 2019 annual county resident population estimates](https://www.census.gov/programs-surveys/popest/about/schedule.html)<br>`census_pep_county_population_v2019` | Annual | Annual vintage releases; this source ID selects a fixed vintage | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_pep_county_population_v2019`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_pep_county_population_v2019` | See group note above. |
| [Vintage 2025 annual county resident population estimates](https://www.census.gov/programs-surveys/popest/about/schedule.html)<br>`census_pep_county_population_v2025` | Annual | Annual vintage releases; this source ID selects a fixed vintage | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_pep_county_population_v2025`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_pep_county_population_v2025` | See group note above. |
| [Vintage 2019 annual county housing-unit estimates for California](https://www.census.gov/programs-surveys/popest/about/schedule.html)<br>`census_pep_county_housing_units_v2019` | Annual | Annual vintage releases; this source ID selects a fixed vintage | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_pep_county_housing_units_v2019`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_pep_county_housing_units_v2019` | See group note above. |
| [Vintage 2025 annual county housing-unit estimates for California](https://www.census.gov/programs-surveys/popest/about/schedule.html)<br>`census_pep_county_housing_units_v2025` | Annual | Annual vintage releases; this source ID selects a fixed vintage | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_pep_county_housing_units_v2025`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_pep_county_housing_units_v2025` | See group note above. |

### Insurance

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [Residential Property Insurance Report Part I Premium and Exposure Summary Data](https://www.insurance.ca.gov/0400-news/0200-studies-reports/0250-homeowners-study/)<br>`ca_doi_residential_property_part_i` | Annual | Report releases containing annual observations; fixed release date not verified | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source ca_doi_residential_property_part_i`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source ca_doi_residential_property_part_i` | Refresh the provider workbook and inspect its last data year; report release timing need not match the insured year. |

### Wealth and debt surveys

Re-download checks this edition only. A later reference year needs a verified workbook and schema/configuration update.

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [2025 Survey of Income and Program Participation state debt tables, 2024 reference period](https://www.census.gov/topics/income-poverty/wealth/data/tables.html)<br>`census_sipp_2025_state_debt_2024` | Annual reference-year table | Annual survey/table releases; this source selects 2025 SIPP / 2024 reference year | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_sipp_2025_state_debt_2024`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_sipp_2025_state_debt_2024` | See group note above. |
| [2025 Survey of Income and Program Participation state wealth tables, 2024 reference period](https://www.census.gov/topics/income-poverty/wealth/data/tables.html)<br>`census_sipp_2025_state_wealth_2024` | Annual reference-year table | Annual survey/table releases; this source selects 2025 SIPP / 2024 reference year | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_sipp_2025_state_wealth_2024`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_sipp_2025_state_wealth_2024` | See group note above. |
| [2023 American Housing Survey Table Creator Table 14A Mortgage Characteristics, California](https://www.census.gov/programs-surveys/ahs/about.html)<br>`census_ahs_2023_ca_table14a` | Biennial survey year | Biennial survey program; this source selects the 2023 California table | **Manual:** Export official AHS California Table 14A CSV with margins of error, then run **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_ahs_2023_ca_table14a --local-file "C:\path\to\official_ahs.csv"`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_ahs_2023_ca_table14a --local-file "/path/to/official_ahs.csv"` | Interactive export required. Review coverage and configuration before adding a new survey year; do not overwrite the old archive. |

### Population and migration

Manual source-release check required. Preserve suppression markers, geography and source definition; do not replace missing releases with provisional data.

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [SOI Tax Stats County-to-County Migration Data, Los Angeles County](https://www.irs.gov/statistics/soi-tax-stats-migration-data)<br>`irs_soi_county_migration` | Annual | Annual migration-year releases with publication lag | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source irs_soi_county_migration`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source irs_soi_county_migration` | Recheck every published filing-year pair together. [Trace net migration to both input files](source_definitions_and_methods.md#irs-county-migration). The migration year and release year can differ. |
| [Natality, 2007-2024, year by county](https://wonder.cdc.gov/natality-current.html)<br>`cdc_wonder_natality_county` | Annual | Final annual vintages when released; no fixed publication day verified | **Manual:** Use the official CDC WONDER web export and the source-specific provenance/archiving workflow. No generic --local-file importer is implemented. | See group note above. |
| [Underlying Cause of Death, 1999-2020, Los Angeles County annual deaths](https://wonder.cdc.gov/ucd-icd10.html)<br>`cdc_wonder_ucd_1999_2020_la_county` | Annual | Closed historical edition (1999-2020); no new observation years expected | **Frozen:** Retain the official historical export and provenance; this fixed edition has no routine forward update. | Historical mortality baseline; the newer single-race edition is a separate source with an explicit overlap policy. |
| [Underlying Cause of Death, 2018-2024, year by county](https://wonder.cdc.gov/ucd-icd10-expanded.html)<br>`cdc_wonder_ucd_2018_2024_county` | Annual | Final annual vintages when released; no fixed publication day verified | **Manual:** Use the official CDC WONDER web export and the source-specific provenance/archiving workflow. No generic --local-file importer is implemented. | See group note above. |

### Housing insecurity

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [County eviction estimates, 2000-2018](https://evictionlab.org/methods/)<br>`eviction_lab_county_estimates` | Annual | Historical research release covering 2000-2018; no rolling update schedule | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source eviction_lab_county_estimates`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source eviction_lab_county_estimates` | Re-downloading cannot add recent eviction counts. Any successor needs a separate coverage/method review. |
| [2007-2025 Point-in-Time Estimates by Continuum of Care](https://www.huduser.gov/portal/datasets/ahar.html)<br>`hud_pit_coc_2007_2025` | Annual point-in-time count | Annual PIT/AHAR release; this source selects the 2007-2025 workbook | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source hud_pit_coc_2007_2025`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source hud_pit_coc_2007_2025` | Review the next official edition and update configuration. CoC geography is not county geography. |

The `homelessness_supplement` group acquires California's public HDIS API and
LAHSA's complete 2026 CA-600 summary. It retains the existing PIT variable IDs.
HDIS native records and dictionary are queryable in DuckDB; its PIT mappings
remain comparison inputs. LAHSA extends the canonical annual controls where
HUD has no observation key. See the [source contracts and selection rule](source_definitions_and_methods.md#homelessness-supplemental-sources).

To materialize these supplements with the project's Python environment:

```powershell
python run_pipeline.py --stage download --source homelessness_supplement
python run_pipeline.py --stage clean --source homelessness_supplement
python run_pipeline.py --stage harmonize
python run_pipeline.py --stage build-database
python run_pipeline.py --stage catalog
python run_pipeline.py --stage export
python -m pytest -q
python run_pipeline.py --stage validate
```

The LAHSA source selects the 2026 release explicitly. HDIS checks the reviewed
2020–2025 annual fields and stops on a changed schema or incomplete API response;
a later period layout requires a source-contract review. Neither adapter expands
PIT counts to quarterly observations.

### Vacancy

Refresh checks this filename only. Review the rates page and configure the next edition when published; do not splice definitions silently.

Retain the historical edition; newer years belong to a separately configured current edition.

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [HVS Rental Vacancy Rates by State, 2005-present](https://www.census.gov/housing/hvs/data/faq.html)<br>`census_hvs_state_rental_vacancy` | Quarterly | Quarterly releases; this source selects a named historical/current file edition | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_hvs_state_rental_vacancy`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_hvs_state_rental_vacancy` | See group note above. |
| [HVS Rental Vacancy Rates for 75 Largest MSAs, 2005-2014](https://www.census.gov/housing/hvs/data/faq.html)<br>`census_hvs_metro_rental_vacancy_2005_2014` | Quarterly | Quarterly releases; this source selects a named historical/current file edition | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_hvs_metro_rental_vacancy_2005_2014`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_hvs_metro_rental_vacancy_2005_2014` | See group note above. |
| [HVS Rental Vacancy Rates for 75 Largest MSAs, 2015-2025](https://www.census.gov/housing/hvs/data/faq.html)<br>`census_hvs_metro_rental_vacancy_2015_2025` | Quarterly | Quarterly releases; this source selects a named historical/current file edition | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_hvs_metro_rental_vacancy_2015_2025`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_hvs_metro_rental_vacancy_2015_2025` | See group note above. |
| [HVS Rental Vacancy Rates for 75 Largest MSAs, 2026](https://www.census.gov/housing/hvs/data/faq.html)<br>`census_hvs_metro_rental_vacancy_2026` | Quarterly | Quarterly releases; this source selects a named historical/current file edition | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_hvs_metro_rental_vacancy_2026`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_hvs_metro_rental_vacancy_2026` | See group note above. |
| [HUD aggregated USPS administrative data on residential address vacancies](https://www.huduser.gov/portal/datasets/usps.html)<br>`hud_usps_ncwm_quarterly` | Quarterly | Quarterly | **Fixed edition:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source hud_usps_ncwm_quarterly`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source hud_usps_ncwm_quarterly` | Strict refresh requires HUDUSER_API_TOKEN even when archives exist, to verify the latest provider period. A release newer than the approved 2026Q1 geography/crosswalk scope blocks refresh until reviewed. Restricted data stay outside public exports. |

### ACS demographic and housing tables

The regular `run_system_refresh.py` command checks Census group metadata for
the latest published five-year release of each of these 14 tables. With a
valid `CENSUS_API_KEY` in the environment it uses the Census API. If the key
is missing or Census rejects it, the command downloads the official
[ACS Summary Files](https://www.census.gov/programs-surveys/acs/data/summary-file.html)
automatically. There is no manual file import.

The fallback supports releases ending in 2022 or later. The existing DuckDB
must supply earlier history, or a valid API key is required to acquire it.
The refresh checks the latest accepted year against the corresponding file,
preserves existing observations and their provenance, and adds subsequent
years only after the checks pass. An exact match with no new year verifies
the current release. A difference in a value or missing cell blocks the
affected table. The [ACS methods](source_definitions_and_methods.md#acs-five-year-detailed-tables)
describe the comparison and archive format.

On macOS, close the browser and DuckDB, then run the following from the
existing project root. Use the full refresh when other sources rely on
accepted observations without local archives.

```bash
.venv/bin/python run_system_refresh.py
echo $?
.venv/bin/python run_system_refresh.py --report
```

Look for `ACS five-year tables: 14 of 14 verified` in the report. For details,
inspect each ACS row in `metadata/source_refresh_status.csv`. Exit 2 can
reflect pending actions for other sources. Exit 1 means the refresh failed.
The report command displays the last attempt without starting a new one.

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [ACS 5-Year Detailed Table B05002 Place of Birth by Nativity and Citizenship Status, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b05002` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b05002`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b05002` | See group note above. |
| [ACS 5-Year Detailed Table B07001 Geographical Mobility in the Past Year by Age for Current Residence, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b07001` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b07001`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b07001` | See group note above. |
| [ACS 5-Year Detailed Table B11001 Household Type, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b11001` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b11001`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b11001` | See group note above. |
| [ACS 5-Year Detailed Table B19013 Median Household Income, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b19013` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b19013`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b19013` | See group note above. |
| [ACS 5-Year Detailed Table B25001 Housing Units, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b25001` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b25001`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b25001` | See group note above. |
| [ACS 5-Year Detailed Table B25002 Occupancy Status, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b25002` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b25002`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b25002` | See group note above. |
| [ACS 5-Year Detailed Table B25003 Tenure, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b25003` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b25003`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b25003` | See group note above. |
| [ACS 5-Year Detailed Table B25004 Vacancy Status, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b25004` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b25004`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b25004` | See group note above. |
| [ACS 5-Year Detailed Table B25064 Median Gross Rent, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b25064` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b25064`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b25064` | See group note above. |
| [ACS 5-Year Detailed Table B25077 Median Home Value, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b25077` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b25077`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b25077` | See group note above. |
| [ACS 5-Year Detailed Table B25081 Mortgage Status, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b25081` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b25081`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b25081` | See group note above. |
| [ACS 5-Year Detailed Table B25032 Tenure by Units in Structure, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b25032` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b25032`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b25032` | See group note above. |
| [ACS 5-Year Detailed Table B25127 Tenure by Year Structure Built by Units in Structure, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b25127` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b25127`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b25127` | See group note above. |
| [ACS 5-Year Detailed Table B25106 Tenure by Housing Costs as a Percentage of Household Income, 2010-2024 vintages](https://www.census.gov/programs-surveys/acs/news/data-releases/2024/release-schedule.html)<br>`census_acs_5year_b25106` | Annual vintage / 5-year estimate | Annual release of overlapping five-year estimates | **Automatic:** **Windows:** `.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source census_acs_5year_b25106`<br>**macOS:** `.venv/bin/python run_pipeline.py --stage refresh --source census_acs_5year_b25106` | See group note above. |

### Separate finance inputs

`run_system_refresh.py` verifies the frozen Version A file hashes on every run.

Retain the relationship vintage compatible with its PUMS geography.

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [ACS five-year county finance benchmark tables](https://www.census.gov/data/developers/data-sets/acs-5year.html)<br>`census_acs5_finance` | 5-year estimate | Annual release of overlapping five-year estimates | **Frozen:** Preserve the frozen Version A inputs. A separate benchmark revision requires explicit vintage/release dates and the finance guide; the unified refresh does not reacquire this input. | See group note above. |
| [ACS five-year California housing PUMS](https://www.census.gov/programs-surveys/acs/microdata/access.html)<br>`census_acs5_pums_housing_ca` | 5-year estimate | Annual release of overlapping five-year estimates | **Frozen:** Preserve the frozen Version A inputs. A separate benchmark revision requires explicit vintage/release dates and the finance guide; the unified refresh does not reacquire this input. | See group note above. |
| [2020 Census tract-to-PUMA relationship file](https://www2.census.gov/geo/docs/maps-data/data/rel2020/2020_Census_Tract_to_2020_PUMA.txt)<br>`census_tract_to_puma_2020` | Decennial geography | Decennial relationship-file edition; corrections only within the named edition | **Frozen:** Preserve the frozen Version A inputs. A separate benchmark revision requires explicit vintage/release dates and the finance guide; the unified refresh does not reacquire this input. | See group note above. |
| [2010 Census tract-to-PUMA relationship file](https://www2.census.gov/geo/docs/maps-data/data/rel/2010_Census_Tract_to_2010_PUMA.txt)<br>`census_tract_to_puma_2010` | Decennial geography | Decennial relationship-file edition; corrections only within the named edition | **Frozen:** Preserve the frozen Version A inputs. A separate benchmark revision requires explicit vintage/release dates and the finance guide; the unified refresh does not reacquire this input. | See group note above. |
| [HMDA combined Modified Loan Application Register](https://ffiec.cfpb.gov/data-publication/modified-lar)<br>`cfpb_hmda_modified_lar` | Annual | Annual activity-year publication; provider corrections may follow | **Frozen:** Preserve the frozen Version A inputs. A separate benchmark revision requires explicit vintage/release dates and the finance guide; the unified refresh does not reacquire this input. | Official combined ZIP is a manual finance import. Do not silently replace frozen benchmark loan records. |
| [NMDB joint outstanding-rate and remaining-term parameter](https://www.fhfa.gov/programs/nmdb)<br>`fhfa_nmdb_joint_distribution` | Quarterly / published aggregate | Quarterly NMDB program; required exported parameter may be unavailable | **Frozen:** Preserve the frozen Version A inputs. A separate benchmark revision requires explicit vintage/release dates and the finance guide; the unified refresh does not reacquire this input. | Do not construct a joint distribution from separate marginals. Frozen benchmark inputs change only in a separately reviewed revision. |
| [NMDB California unpaid principal balance](https://www.fhfa.gov/data/nmdb)<br>`fhfa_nmdb_ca_upb` | Quarterly state aggregate | Quarterly | **Automatic for Version B** via `run_system_refresh.py` | Uses the FHFA outstanding mortgage statistics state ZIP. All-mortgage UPB measures growth only. See [archiving and fallback](housing_finance_versions.md#routine-refresh). |
| [CPI-U US city average, published annual average for finance deflation](https://www.bls.gov/cpi/news.htm)<br>`bls_cpi_u_us_city_average` | Monthly plus published annual average | Monthly CPI releases; published M13 annual average added after year end | **Frozen:** Preserve the frozen Version A inputs. A separate benchmark revision requires explicit vintage/release dates and the finance guide; the unified refresh does not reacquire this input. | Frozen benchmark uses published M13 and its explicit release date; do not recompute the annual average. |

### Database products

| Dataset and source ID | Observation frequency | Provider release cadence | Update command or required action | Additional notes |
|---|---|---|---|---|
| [General clean tables, analytical panels and derived features](database_build_and_refresh.md)<br>`general_analytical_products` | Source-specific frequencies | On each successful project refresh; no independent provider release | **Derived:** **Windows:** `.\.venv\Scripts\python.exe run_system_refresh.py`<br>**macOS:** `.venv/bin/python run_system_refresh.py` | Rebuilt from available official inputs using the configured geography/frequency rules. Missing values are preserved. |
| [Version A frozen housing-finance benchmark](housing_finance_versions.md)<br>`version_a_housing_finance_benchmark` | Mixed native frequencies | On each successful project refresh; no independent provider release | **Frozen:** **Windows:** `.\.venv\Scripts\python.exe run_system_refresh.py`<br>**macOS:** `.venv/bin/python run_system_refresh.py` | Preserved with exact hash verification. A routine update must not overwrite the benchmark or its freeze manifest. |
| [Version B retrospective monthly finance estimates](housing_finance_versions.md)<br>`version_b_housing_finance_monthly_hist` | Monthly | Each integrated refresh with eligible inputs | **Derived** via `run_system_refresh.py` | B rebuilds historical estimates using frozen A and supporting indicators. Revised inputs can change earlier estimates. |
| [Version C monthly finance information-cutoff vintages](housing_finance_versions.md)<br>`version_c_housing_finance_monthly_rt` | Monthly estimates by cutoff vintage | Once per eligible cutoff | **Derived** via `run_system_refresh.py` | C appends a cutoff or validates the existing one. Only inputs available by that cutoff are eligible. Prior vintages stay unchanged. |

## Open the working folder and run commands

1. On **Windows**, open the Start menu, search for **PowerShell**, and open it.
   On **macOS**, press **Command+Space**, type **Terminal**, and press **Return**.
   Type commands in that window, not in the Data Browser, Excel, or a Python window.
2. Open the project folder. If you cloned into Downloads as in the README, run:

**Windows PowerShell:**

```powershell
Set-Location -LiteralPath (Join-Path $HOME 'Downloads\la_housing_database')
Get-Location
```

**macOS Terminal:**

```bash
cd "$HOME/Downloads/la_housing_database"
pwd
```

If your copy is elsewhere, replace the folder path in the first command with its
actual location, keeping the quotes. The second command displays the current
folder. It should be the folder containing `run_pipeline.py`, `requirements.txt`,
and `config`. Every relative path in this guide starts at that folder.

3. Check that the project's environment is installed:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --help
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --help
```

You should see the available stages and options. If your terminal cannot find this
interpreter or Python reports a missing package, return to the README setup
before continuing. All examples below call `.venv` directly; activation is not
required.

4. Run **one command at a time**, without the surrounding code fences. Wait for
   the terminal prompt to return before typing the next command: on Windows it may
   look like `PS C:\…\la_housing_database>`; on macOS it usually ends in `%` or `$`.
   The prompt itself is not a command. A build can take
   time and may be quiet while reading a large file.
5. Immediately after each Python command, check its exit code:

**Windows PowerShell:**

```powershell
$LASTEXITCODE
```

**macOS Terminal:**

```bash
echo $?
```

`0` means that command ended without a fatal error; any other number means stop
and investigate. It does **not** prove that all sources or expected rows are
present. Use the stage checks below as well. Pipeline runs append to
`metadata/pipeline_run_log.csv`; check the latest row's `requested_stage`,
`completed_at`, `status`, and `error`. Detailed pipeline messages are appended to
`output/pipeline.log`, so match their timestamps to this run. A setup failure
before a run starts may have only a terminal error and no new log row.

If the prompt is `>>>`, you are inside Python; type `exit()` to return to your
terminal shell. If PowerShell shows `>>`, or macOS shows a continuation prompt
such as `dquote>`, press **Ctrl+C** and re-enter the complete command. Ctrl+C also
interrupts a running build; an interrupted build is not a
successful result. Read the error and logs before retrying or starting another
stage. Do not run two builders at once.

## What a rebuild requires

A Git clone includes configuration, code, metadata, reference documents, and the
exact frozen Version A benchmark. It excludes other observation files, raw
archives, `.venv`, and `database/housing.duckdb`.
The inventory describes the maintained research database, not data
automatically installed by cloning.

To reproduce the maintained build, provision its complete permitted raw archives,
manual and supporting inputs, and matching manifests from the maintainer,
preserving relative paths and checksums. The actual DuckDB file alone does not
contain all inputs required to rebuild itself. Follow
[full working-project provisioning](#provision-the-full-working-project).
Licensed HUD-USPS detail has source-specific access and export rules described
in [source methodology](source_definitions_and_methods.md#hud-usps-vacancy).

The four Zillow cleaners require the prior accepted DuckDB facts, geography
registry and an intact release for each feed. Coverage validation also applies
during offline rebuilds. Restore missing working inputs before rebuilding.

Never edit, overwrite, or delete an archived raw vintage to make a build pass.
Keep its source filename, geography, provider vintage, retrieval time, and checksum.
Use the source's importer for a newly obtained official release so it receives its
own archive and provenance record. Keep frozen finance inputs and their matching
manifests intact; the [finance guide](housing_finance_versions.md) explains which
products may be rebuilt.

A new online build depends on current provider availability, manual files, and
source-specific access. See the [source inventory](../metadata/system_source_inventory.csv)
and [data limitations](data_inventory_and_limitations.md). It need not reproduce the maintained build's
values or coverage because providers revise releases. Never treat skipped sources
or a successful download as proof of a complete database.

Ordinary bulk acquisition and cleaning can log some source failures and continue;
read their source-level reports as well as the process exit code. Sparse one-source
builds are not a supported starter workflow: downstream builders expect inputs
across panels, and structural QA requires the complete macro contract. Provision
the complete working inputs before rebuilding. Strict refresh adds stronger
failure gates but retains the documented manual-source and Redfin review requirements.

## Pipeline stages

The `--help` command above lists the choices. The stage names and options in the
tables below are reference information, not commands to paste on their own.

| Stage | Purpose |
|---|---|
| `discover` | Check configured source endpoints, unless offline; record discovery metadata. |
| `download` | Archive provider payloads and their provenance. |
| `clean` | Normalize selected archived vintages using source-specific rules. |
| `harmonize` | Build facts, derived measures, and geography/frequency-specific panels. |
| `build-database` | Register local metadata, source tables, and analytical products in DuckDB. |
| `validate` | Run structural checks and write QA/coverage reports. |
| `catalog` | Generate source, variable, gap, and storage inventories and workbooks. |
| `export` | Write permitted CSV exports from final analytical files. |
| `variable-metadata` | Refresh unit/temporal labels and labeled views without changing observations. |
| `nine-constructions` | Combine the five accepted county/ZIP analytical products into one table, register it in DuckDB, reconcile it against those inputs, and export its CSV and definitions. No provider download or finance rebuild. |
| `all` | Run discovery through export in the order above, excluding `variable-metadata`. |
| `refresh` | Verify newest eligible releases and strictly clean sources before rebuilding. |

`--source SOURCE_ID` filters source-aware discovery, download, and clean stages.
`SOURCE_ID` is a placeholder: use an exact configured ID, such as `bls_laus_la_county`.
It does **not** isolate harmonization, database building, validation, or exports.
`--start-date` and `--end-date` constrain supported downloads or harmonized dates.
`--vintage` selects archived retrieval dates where implemented; it is not allowed
with strict refresh. `--offline` reuses local raw archives without network retrieval.
`--force-download` requests a new payload instead of reusing the day's archive.
`--local-file` imports an official manually acquired file. For troubleshooting,
use `--log-level DEBUG`. These options must follow a complete command with a stage;
do not paste an option such as `--offline` by itself.

| Stage or group | Prerequisite and result to check before continuing |
|---|---|
| `discover` | Requires source configuration and online access unless offline. Review `metadata/source_discovery.csv` immediately after this stage; a reachable endpoint does not confirm a usable or current payload. The later catalog stage rewrites this report. |
| `download` | Requires provider access or the supported official local file. Confirm the selected source's new or reused archive and checksum in `metadata/raw_file_manifest.csv`; review terminal errors and any `metadata/manual_downloads.csv` entries, including their recorded dates. |
| `clean` | Requires matching archives/manifests and the source-specific parser. Check the selected source's observation count in the log, its cleaned output, and the current transformation record. A bulk run may continue after a source fails. |
| `harmonize` | Requires the complete set of cleaned inputs for the intended panels. Inspect regenerated products in `data/final/`; run validation to check their structure and coverage. |
| `build-database` | Requires the intended source, final, and metadata products. Look for the `Built` database message and table counts; confirm the database is readable after the command exits. This stage alone does not validate every product. |
| `validate` | Requires the local products being checked. Expect `QA completed: 0 errors`; review warnings and the QA/coverage files described below. |
| `catalog` | Requires the local products whose availability it reports. Inspect updated inventories and `output/qa/raw_repository_completeness.csv`; generating a catalog does not fill missing data. |
| `export` | Requires validated final products. Check the `Exported CSV outputs` counts and the expected files in `output/exports/`; absent inputs may be skipped, and an old CSV's presence is not proof it was regenerated. |
| `variable-metadata` | Requires complete, consistent variable definitions and the registry. Check `metadata/data_dictionary.csv`, `output/exports/variable_dictionary.csv`, and the new transformation-log entry. It updates SQL labels only when a database already exists. |

Open reports in File Explorer (Windows) or Finder (macOS), starting from the project folder. CSV reports can be
viewed in Excel, but close them without saving changes to identifiers or dates.
Close generated workbooks before regenerating them so Windows does not lock them.

## Rebuild from existing archives

First confirm the required archives, manifests, supporting inputs, and installed
environment are present. Stop the Data Browser with **Ctrl+C in its terminal
window**; closing its browser tab alone does not stop the server. Close any other
application holding the database open. In Windows PowerShell or macOS Terminal, inside the project folder, run:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage all --offline
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage all --offline
```

Wait for the prompt, check the exit code (`$LASTEXITCODE` on Windows; `echo $?` on macOS), then review the run log, QA, coverage,
and export counts. This is not an initial-download command: offline mode does not
supply missing sources or complete the finance layers. If a stage fails, later
stages in this run do not execute; existing downstream files may still be from
an earlier build.

The following is a separate workflow after adding a source contract and successfully
acquiring and cleaning its inputs. It starts from cleaned data, not raw files.
Register the catalog before validating its new metadata. Run each line separately,
checking its exit code and the relevant result above; export only after validation
succeeds:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage harmonize
.\.venv\Scripts\python.exe run_pipeline.py --stage build-database
.\.venv\Scripts\python.exe run_pipeline.py --stage catalog
.\.venv\Scripts\python.exe run_pipeline.py --stage variable-metadata
.\.venv\Scripts\python.exe run_pipeline.py --stage validate
.\.venv\Scripts\python.exe run_pipeline.py --stage export
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage harmonize
.venv/bin/python run_pipeline.py --stage build-database
.venv/bin/python run_pipeline.py --stage catalog
.venv/bin/python run_pipeline.py --stage variable-metadata
.venv/bin/python run_pipeline.py --stage validate
.venv/bin/python run_pipeline.py --stage export
```

## Retrieve source updates

The database is a local working file. Opening it does not contact providers.
On an already provisioned workspace, stop database readers as above and confirm
provider access and the manual-source requirements. The commands in this section
are **alternative scopes or maintenance stages**, not a checklist to run together.

### Refresh all general sources

In Windows PowerShell or macOS Terminal, inside the project folder, run:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage refresh
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage refresh
```

Omitting `--source` selects all enabled general sources. This command
downloads, cleans, rebuilds, validates, and exports in one run, applying each
source's own rules. Zillow replaces the current history with one complete
release for each county and ZIP measure. The general command leaves finance
B/C unchanged. The [whole-project command](#refresh-everything-before-modeling)
also updates finance B/C by default. Fixed-edition and manual sources retain the exceptions
in the dataset schedule.

Acquisition or cleaning failures retain a source's accepted generated products
and record the reason, while eligible other sources continue. The all-source
workflow stops if there is no valid accepted fallback or restoration fails.
Structural candidate QA must pass before the live database is replaced. Manual,
licensed, held, and failed sources remain intervention items in
`metadata/source_refresh_status.csv`; retaining their previous data does not make
them newest releases. These unresolved actions yield exit code 2 after validated
eligible updates. Targeted `--source` refreshes still stop on selected-source failures.
After the prompt returns, check the exit code and run log, then inspect the current
refresh report's `refresh_status`, `is_blocking`, `action_required`, and
`clean_refresh_status` for every requested source. A retained archive or manual
intervention item needs review even when eligible updates were published. Check QA
and exports only after the downstream stages have completed. The
[Redfin successor method](#county-download-method-and-history-policy)
uses a reviewed full-history replacement and frozen normalization v2.

### Refresh one source

For example, to update LAUS and carry its new observations into DuckDB, run:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source bls_laus_la_county
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage refresh --source bls_laus_la_county
```

This is a complete individual-source refresh. Do not follow it with another
download or clean step. Use the exact source ID and command in the
[dataset schedule](#dataset-update-schedule) for another source, or the
[combined Redfin command](#redfin-downloads) for both Redfin levels.

### Download and clean separately for maintenance

Use separate stages when inspecting a provider file before processing it or
diagnosing a failed stage. They are not additional steps in the normal refresh
workflow. For example, acquisition alone is:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage download --source bls_laus_la_county --force-download
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage download --source bls_laus_la_county --force-download
```

`download` preserves the provider's original response in the raw archive and
records its provenance. It does not convert that response into analytical
observations. After a successful download, the next maintenance stage is:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage clean --source bls_laus_la_county
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage clean --source bls_laus_la_county
```

`clean` reads the archived response, parses source dates and values, preserves
geographic identifiers, applies the source's documented transformations, and
writes standardized observations with lineage. **Cleaning alone still does not
update the analytical tables in DuckDB.** Check its observations and transformation
record, then follow the downstream sequence from `harmonize` through `export` in
[Rebuild from existing archives](#rebuild-from-existing-archives). That section
also gives an offline rebuild which includes cleaning without downloading again.

Check the exit code (`$LASTEXITCODE` on Windows; `echo $?` on macOS) immediately after each maintenance command and stop on
failure. The complete `refresh` workflow already performs these stages in order.
Every retrieval preserves endpoint/request metadata, original filename, source
vintage, exact retrieval time, size, and SHA-256 checksum.

### BLS bulk files

The regular refresh downloads the four public files for the two labor sources
automatically. It uses zero BLS Public Data API requests and requires no key.
To update only these sources on macOS, close other DuckDB readers and run
`.venv/bin/python run_system_refresh.py --source bls_labor --skip-version-b --skip-version-c`.
This rebuilds and validates the general database while preserving finance B and C.
Check the exit code before using `.venv/bin/python run_system_refresh.py --report`.
The report shows source checks separately from database publication.

* [California LAUS](https://download.bls.gov/pub/time.series/la/) supplies
  `la.data.11.California`. Exact county series IDs identify unemployment rate,
  unemployment, employment and labor force for each of eight counties from 1990.
  The December 2026 file includes a preliminary November for Los Angeles while
  the other seven counties end in October. The checker permits this one-month
  lead only when all four Los Angeles measures are preliminary and the 28 peer
  series agree on the preceding endpoint. Peer values stay missing until BLS
  publishes them. A missing period inside a series still fails verification.
* [California CES](https://download.bls.gov/pub/time.series/sm/) supplies
  `sm.data.5a.California` through 1995, `5b` for 1996–2004 and `5c` from 2005.
  The twelve series cover five industries from 1990 and hourly earnings from
  2007 for California and the Los Angeles–Long Beach–Glendale division.
  Year-over-year changes use the exact prior-year month across file boundaries.

Each ZIP preserves the original BLS bytes and a manifest with the file URLs,
checksums and requested years. Existing API archives remain readable. Only
M01–M12 enter monthly data. Published missing values and footnotes are retained.
Duplicate months, gaps, inconsistent series endpoints or invalid files block
the affected source. On a full refresh its accepted data can be retained while
other sources continue. A targeted run requires both selected sources to pass.

The [API comparison](../output/qa/bls_bulk_api_comparison.csv) covers all 44
series through October 2026. To repeat the comparison with local API archives,
run `python scripts/verify_bls_bulk.py --bulk-dir PATH` with a directory of the
four original files. This optional check compares months, values, missingness
and footnote codes. Later BLS revisions can change historical estimates.

## Redfin downloads

### Refresh county and ZIP data together

In **Windows PowerShell** or **macOS Terminal**, inside the project folder, after closing DuckDB and
other database readers, the combined command is:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source redfin
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage refresh --source redfin
```

`redfin` is a source group defined in `config/pipeline.yaml`: it selects
`redfin_county_monthly` and `redfin_zip_monthly`. It acquires and cleans both
sources, then runs the shared harmonization, database build, validation, catalog,
and export stages once. Other providers are not downloaded by this command.

The county review hold is resolved by the versioned successor importer and v2
normalization. Both selected sources must succeed; otherwise this targeted command
stops before publishing a replacement database. To list known requirements without
downloading, use:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_system_refresh.py --check --source redfin
```

**macOS Terminal:**

```bash
.venv/bin/python run_system_refresh.py --check --source redfin
```

For an individual Redfin level, choose **one** of these commands:

**County only:**

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source redfin_county_monthly
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage refresh --source redfin_county_monthly
```

**ZIP only:**

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source redfin_zip_monthly
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage refresh --source redfin_zip_monthly
```

Use `run_system_refresh.py` without a source filter for all configured sources
and integrated B/C updates. It retains held sources and reports their coverage.
You do not need to run the separate Redfin commands first.

### County download method and history policy

County acquisition follows `housing_market.monthly.county.all` and
`price_drops.monthly.county.all` in the official public index. The archive is a ZIP
container with unchanged national CSV bytes, unchanged index JSON, and a manifest
containing each member's original filename, URL, retrieval timestamp, size and
SHA-256. It is a container of provider files, not a manufactured provider file.
Old raw archives are never overwritten. The bundle vintage is the latest member
update date; each observation retains its own member's actual `provider_last_updated`,
and the bundle manifest preserves separate member acquisition times.

The cleaner selects the eight configured counties, explicit non-seasonally-adjusted
rows and exact calendar months. Inventory is the `INVENTORY` month-end stock;
`ACTIVE LISTINGS` is a different measure. Price-drop share is
`PERCENT ACTIVE WITH PRICE DROPS (%) / 100` from the price-drop file, and
sale-to-list ratio is `AVERAGE SALE TO LIST RATIO (%) / 100`. Numeric errors,
invalid dates, duplicate county-months, missing counties and checksum failures stop
acceptance. A live-DuckDB coverage guard also rejects loss of any previously
nonmissing county/variable/month observation, including a formerly reported value
becoming null. Revised values are allowed; missing older values are never filled
from another vintage. Null observations remain null.

Each successful refresh replaces the full active county history using that
release. Appending newer months to legacy levels would create artificial changes
when provider revisions shift the historical series. The new `la_comparable_county_analytics_v2`
normalization is fitted once on February 2012–December 2019 with the same eight-county
pool and population standard deviation, then frozen in
[`metadata/comparable_county_reference_parameters_v2.json`](../metadata/comparable_county_reference_parameters_v2.json).
Ordinary refreshes keep these parameters frozen. The
[original v1 parameters](../metadata/comparable_county_reference_parameters_v1.json)
remain in the repository for reproducing dated work with its matching methodology.
Earlier forecast reports retain the inputs of their recorded runs.

The provider methodology and definitions are documented in the
[Redfin methodology](https://www.redfin.com/news/data-center/methodology/) and
[2026 pipeline announcement](https://www.redfin.com/news/new-redfin-data-center/).
The source metadata and clean/fact tables, not this guide, provide each run's actual
latest nonmissing observation. A new market-tracker month does not guarantee that
the price-drop release is available for that month.

### ZIP download method and source formats

The ZIP downloader uses Redfin's official public files directly. It reads the
[provider file index](https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center/index.json)
and follows its `housing_market.monthly.zip.all` entry. That index and file path
are published in the [official download page](https://www.redfin.com/news/data-center/downloads/).
No browser, API key, or manual download is needed for this route. Install the
project requirements as described in the README; a separate Chromium installation
is no longer required.

For acquisition only, use this maintenance command in Windows PowerShell or macOS Terminal,
inside the project folder. The refresh commands above already include this work:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage download --source redfin_zip_monthly --force-download
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage download --source redfin_zip_monthly --force-download
```

The downloader streams the full national CSV. The ZIP file has a one-hour
transfer limit (`redfin_zip_download_timeout_seconds` in `config/pipeline.yaml`).
The county transfer limit and the ZIP read timeout remain 15 minutes. A partial
transfer never qualifies as an archive. The downloader archives the CSV unchanged,
checks its complete schema, postal ZIP identifiers, overlapping three-month windows,
duplicate keys, and date coverage, and records its checksum and source metadata.
The exact provider index is also archived so the URL selection can be reproduced.

The September 25, 2026 verification downloaded 4,960,669 national rows, with
provider update date September 3 and observations through August 31. Applying
the configured January 2019 window-start bound and LA County ZIP reference
produced 27,538 ZIP-period rows across 330 ZIPs, ending March 2019 through August
2026. These are dated verification results; later releases can revise them.

Downloading alone does not update analytical observations. Use one of the
refresh workflows above to complete cleaning, rebuilding, validation, and exports.

**Versioned formats and units:** the cleaner accepts the exact legacy 20-column
Key Metrics export, the successor 22-column export, and the official full
50-column CSV. The national file stays raw-only. Only the reviewed measures,
selected dates, and ZIPs in the versioned LA County ZIP reference enter clean data.
Other columns in the full provider file remain raw-only, including its separate
`INVENTORY` field. Active listings are never renamed inventory.

Query `clean.redfin_zip_monthly` or filter `analytics.fact_housing_observation`
by `source_id = 'redfin_zip_monthly'` for the complete accepted LA subset. The
combined `analytics.zip_monthly_panel` retains its existing Zillow ZIP-month
keys; Redfin rows outside those keys remain available in the source and fact
tables and appear as a coverage warning in QA.

The newer files publish median days-on-market YoY as a change in **days**. This is
stored under the separate variable
`redfin_zip_median_days_on_market_yoy_days_provider_rolling_3m`. The existing
provider percentage variable retains its definition and is missing in vintages
that do not supply it. Its old values remain in the immutable historical archives.
The ZIP panel's calculated calendar-year percentage change is another independent
measure; it is not relabeled as the provider's days change.

**If you saw HTTP 429:** that error came from the earlier browser-page method.
Update the project code using the README's update instructions, then use the
ZIP refresh command above. `--force-download` bypasses the local cache; it does not override
provider access limits. If the direct file itself refuses access, stop repeated
attempts and read the reported failure. Existing database observations remain
available for queries; a failed acquisition is never reported as a data refresh.

Manual import is still available for an unchanged official file matching a
supported versioned format. Replace the example path with the actual path:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage download --source redfin_zip_monthly --local-file "C:\path\to\official_redfin.csv"
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage download --source redfin_zip_monthly --local-file "/path/to/official_redfin.csv"
```

The same structural checks apply to direct and manual acquisition. Do not rename
columns or edit the provider file to force a match. Source releases with a new,
unrecognized format stop ingestion until their definitions are reviewed.

## Finance layers and integrated refresh

Version A is frozen separately. Git supplies its exact benchmark and matching
freeze manifest. Versions B and C also require eligible supporting archives;
a fresh general build alone does not create them. Follow the [finance guide](housing_finance_versions.md)
for preflight, build, validation, lineage, and cutoff rules.

Close database readers. After the general refresh passes validation, the
integrated runner rebuilds retrospective B, appends a new C cutoff or validates
an existing one, then runs integrated checks before publishing finance changes.
For the usual current update, use the no-argument
command under [Refresh everything before modeling](#refresh-everything-before-modeling).
The following is a **template**: replace `YYYY-MM-DD` with the intended information
cutoff in year-month-day form, following the finance guide's availability rules.
Do not paste the placeholder literally:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_system_refresh.py --information-cutoff YYYY-MM-DD
```

**macOS Terminal:**

```bash
.venv/bin/python run_system_refresh.py --information-cutoff YYYY-MM-DD
```

After the prompt returns, check the exit code (`$LASTEXITCODE` on Windows; `echo $?` on macOS) and the newest row of
`metadata/system_refresh_run_log.csv`: match the cutoff and inspect `status`,
`integrated_completed`, `version_c_action`, and `error`. A
`completed_with_action_required` result exits with code 2 and retains the pending
source and finance actions. Review the source refresh and QA reports too;
the log alone does not establish current releases for retained sources. A failed run can leave
partially updated products, so do not describe it as a completed integrated refresh.
The runner verifies, but does not rebuild, frozen Version A. Do not change its
benchmark or freeze manifest to bypass a verification failure. The runner does
not install a recurring schedule.

To update a single general source, use `python run_pipeline.py --stage refresh --source SOURCE_ID`
with an ID from [sources.yaml](../config/sources.yaml). This path checks the
combined database before publication. For the status of a whole-project update,
use `python run_system_refresh.py --report`.

## Files, provenance, and validation

| Location | Role |
|---|---|
| `data/raw/` | Immutable permitted provider payloads. |
| `data/benchmark/` | Benchmark archives and prepared inputs; preserve raw vintages and the frozen version's manifest-protected files. |
| `data/restricted/hud_usps/` | Licensed archive and detailed derivatives; outside public exports and Git. |
| `data/archive/deprecated_zori_nsa/` | Historical NSA ZORI archive; excluded from active ingestion. |
| `data/interim/`, `data/clean/`, `data/final/` | Rebuildable intermediate, normalized, and analytical files. |
| `database/housing.duckdb` | Local query database with metadata, raw, clean, analytics, and quality schemas. |
| `metadata/raw_file_manifest.csv` | Local raw-file lineage, endpoints, requests, timestamps, and checksums. |
| `metadata/transformation_log.csv` | Execution record linking inputs and outputs. |
| `output/exports/` | Generated data CSVs and definitions. |
| `output/qa/`, `output/coverage/` | Structural failures, review warnings, missingness, vintages, and coverage. |

The `raw` schema stores manifest/provenance records and selected provider-native
tables. Original provider files remain in their immutable raw archives.
The `clean` schema registers active sources; old files on disk do not necessarily
belong to active tables. Current generated inventories are linked from the
[data reference](data_inventory_and_limitations.md).

Before sharing an implementation or describing a build as validated, run these
two commands separately from Windows PowerShell or macOS Terminal, inside the project folder. They assume the
environment and required local products already exist. Wait for the prompt and
check the exit code (`$LASTEXITCODE` on Windows; `echo $?` on macOS) after each:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests
.\.venv\Scripts\python.exe run_pipeline.py --stage validate
```

**macOS Terminal:**

```bash
.venv/bin/python -m pytest -q tests
.venv/bin/python run_pipeline.py --stage validate
```

The first should finish with no failed tests; review skips because they are not
evidence that an unavailable fixture was tested. The second should report
`QA completed: 0 errors` and exit with `0`. Integration tests require the
corresponding local data products; a code-only clone does not contain their fixtures.
Structural failures stop validation. Plausible economic outliers, freshness, and
expected gaps remain review warnings. Check
`output/qa/qa_summary.csv`, `qa_failures.csv`, `raw_repository_completeness.csv`,
and the source/time/ZIP/missingness reports under `output/coverage/`.

## Commit and push a validated refresh

This sequence follows a successful refresh and both validation commands above.
It applies to `main` when direct pushes are permitted; use a contribution branch
and pull request when review is required.
Database applications remain closed. A failed or partial refresh is not presented
as a complete update; the actual source coverage and unresolved actions are reviewed.

**1. Review the resulting tracked changes.** These commands work in Windows
PowerShell and macOS/Linux Terminal, inside the project folder:

```text
git status --short
git diff
```

Validation regenerates `metadata/source_coverage.csv` and may update the database's
QA tables. Resulting tracked changes are reviewed and retained when appropriate;
they are not reverted merely to get an empty Git status.

**2. Stage and commit the intended files.** The following path and commit message
are examples. Replace or extend the path list with the actual
reviewed files, including relevant configuration, dictionary, and transformation
log changes. New files are inspected before staging. Raw archives, credentials,
and `.duckdb` files remain outside Git.

```text
git add -- metadata/source_coverage.csv
git diff --cached
```

After the staged diff contains only the intended changes:

```text
git commit -m "Update database build and source coverage"
```

If there are no intended code or metadata changes to commit, staging and
committing are skipped.
Unrelated or untracked local work is preserved and resolved before pushing.

**3. Push the code and metadata to GitHub.**

```text
git push origin main
git status --short
```

The push must succeed and the status must be empty. `Everything up-to-date` means
that commit is already on GitHub. After a rejected push, preserve the existing
local commit and reconcile the issue with the maintainer before retrying.
A force push is not used. The [pull-request sequence](../README.md#contributing-changes-to-the-shared-database)
is chosen before editing or building when review is required. Its new branch
starts from remote `main` and does not transfer an unpublished local `main`
commit. After a reviewed request is merged, the
[post-merge commands](../README.md#review-a-pull-request-and-receive-the-merged-code)
retrieve the accepted code for each local working project.

**4. Update each complete working project.** Others pull the accepted code using
the [normal Git sequence](#pull-the-current-code-before-refreshing). A Git push
does not upload `housing.duckdb`, and a pull does not replace anyone's working
database. New required archives or manual/frozen inputs must be provisioned
separately with their matching manifests before rebuilding.

Choose the local action from the actual change: documentation-only changes need
no data refresh; changes to methods can require an offline rebuild from complete
archives; new provider observations require the appropriate source refresh.
Finance products retain their separate input, freeze and cutoff requirements.
Run the validation commands above for the rebuilt database, then open it directly
in the writable CLI as described under
[Provision the full working project](#provision-the-full-working-project).
SQL edits made only inside one person's database remain local. Reproducible
shared changes belong in committed code or SQL, and each person applies the
accepted changes to their own fully provisioned working project. Previously
downloaded CSV files must be downloaded again after the data changes.

## Change a source or method

To rebuild the county quarterly-report archive, run these commands using the
project Python environment, then run the full test and validation checks:

```text
python run_pipeline.py --stage download --source hsh_county_quarterly_reports
python run_pipeline.py --stage clean --source hsh_county_quarterly_reports
python run_pipeline.py --stage build-database
python run_pipeline.py --stage catalog
python run_pipeline.py --stage validate
```

The download discovers the complete published archive and fails if a discovered
report is missing or a PDF failure remains unexplained. Obsolete cover links
returning 404/410 are retained as warnings only with a verified working full report
on the same page. Cleaning selects only newly engaged unsheltered people,
interim-housing entries/enrollment and permanent-housing exits/placements.
Building materializes selected flows, a minimal report provenance index and
their field dictionary, and removes the former broad text/cell/OCR tables.
Internal parser evidence is not an active database output. This native source
bypasses analytical fact construction, so no harmonization or new variable IDs
are needed. Refresh coverage checks count selected records without treating
publication dates as observation dates. Check selected_flow_qa.json for
historical coverage gaps and retain original source period/geography labels.

1. Use an official download, documented API, or provider-published file.
2. Update source configuration, variable definitions, and explicit unit/temporal labels.
3. Preserve raw archives, original identifiers, vintage, retrieval time, and checksum.
4. Implement source-specific geography, frequency, missingness, and uncertainty rules.
5. Update the dictionary, transformation log, methodology, and relevant QA/tests.
6. Run the checks above. Never silently interpolate, fill another geography, or
   replace an unavailable canonical target with a differently defined proxy.

After editing `config/variable_metadata.csv`, stop database readers and run:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage variable-metadata
```

**macOS Terminal:**

```bash
.venv/bin/python run_pipeline.py --stage variable-metadata
```

Check the exit code and metadata-stage results in the stage table, then run the
validation command above. This refreshes the dictionary, SQL labels in an existing
database, export dictionary, and transformation entry without changing observation
values. It does not build a missing database. After running `catalog`, repeat this
metadata stage to enrich generated estimates.

## Historical records

Superseded narrative audits remain available through Git history rather than
parallel current guides. The [August 3 HUD-USPS summary](../metadata/history/hud_usps_official_rebuild_summary_20260803.csv)
describes an earlier build, not the active database. The
[quarantine manifest](../metadata/hud_usps_quarantine_manifest.csv) likewise records
superseded provenance; do not rewrite historical entries to describe current data.
The dated workbooks and previews from the former `outputs/` folder are preserved
locally under `output/archive/legacy_reports/`. Previously published workbooks also
remain in Git history. Their useful explanations are consolidated in the data and
finance guides; current CSV/JSON inventories take precedence for present availability.
Use `output/` for all new exports, QA, and reports.
