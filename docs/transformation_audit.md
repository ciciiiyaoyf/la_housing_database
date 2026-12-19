# Transformation history and validated publication

The refresh workflow preserves each recorded transformation event. Cleaning a
source cannot remove the records written by a later modeling or harmonization
stage. The accepted data and their authoritative audit snapshot are stored in
the same DuckDB file and published together after validation.

## What caused the earlier gap

The former cleaner removed every current log row sharing the refreshed source
ID. Both building-permit cleaning and the construction proxies used
`census_bps_county`, so cleaning temporarily removed the proxy-method records.
The subsequent harmonization recreated them. The December 10 source refresh
completed at 18:40:33 UTC (10:40:33 a.m. Pacific), restoring both entries. The
earlier failed test accurately described the intermediate local state.

The replacement design preserves earlier events even after a later successful
build. It also separates a recorded computation from successful publication.
Neither a downloaded file nor a recorded cleaning event proves that a new
database passed validation.

## History, current pointers, and acceptance

| Record | Purpose |
|---|---|
| `metadata.transformation_history` in DuckDB | Immutable logical transformation events, including original source vintage, filename, checksum, retrieval timestamp, execution timestamp, stage, and run ID where known. |
| `metadata.transformation_log` in DuckDB | Current event pointers for the accepted snapshot. Ownership is by stage, method, source, and output, so cleaning cannot overwrite harmonization records. Finance C cutoffs have separate stage identities. |
| `metadata.transformation_publications` | Every audit publication recorded since migration, including its accepted event IDs and validation information. |
| `metadata.transformation_publication` | The one current accepted publication. |
| `metadata.transformation_audit_files` | Exact CSV bytes and checksums for recovering the accepted audit mirrors. |
| `metadata/transformation_history.csv` and `metadata/transformation_log.csv` | Files mirroring the accepted database snapshot after refresh. Use the publication marker and checksum verification to establish that they match. |
| `metadata/transformation_publication.json` | Current mirror publication ID and checksums. Written after both mirrors. |

`event_status=recorded` means a transformation ran and produced an audit event;
it does not mean that candidate data were accepted. A failed source attempt
can remain in history while its current pointer returns to the previous event.
Publication acceptance is established by the accepted event IDs in the database.
Earlier accepted publication records remain available after newer publications.

An exact replay of the same event is idempotent. A genuinely new execution has
its own recorded timestamp and event identity. Altering an existing event or
removing previously accepted history prevents candidate publication. Historical
payloads are not rewritten to add a later success flag.

## How a refresh works now

1. Acquire the publication lock and check access to the current database, exact
   audit mirrors, and unresolved source/finance checkpoints.
2. Create a run-specific audit staging directory under `output/refresh/`.
3. Record source cleaning and downstream transformations in that directory.
   The accepted audit mirrors remain available throughout this work.
4. If one source fails, restore that source's working products and current
   audit pointers. Preserve its recorded attempt history and the failure report.
5. Build a candidate DuckDB and run the required structural checks. An explicit
   selected-source failure or a combined structural failure prevents acceptance.
6. Embed the matching current/history tables, publication record, and recoverable
   CSV bytes in the candidate. Check event integrity and construction-method
   coverage before publication.
7. Replace the live database with that candidate. This single file replacement
   commits the data and authoritative audit together.
8. Write the recoverable CSV mirrors and their marker. If this last step fails,
   the database remains accepted and the publication receipt explicitly reports
   that mirror recovery is required.

An operating-system lock prevents concurrent project refresh publications and
releases on process termination. Staged evidence and failure receipts remain in
the ignored output tree for diagnosis. Raw archives are never rolled back,
rewritten, or removed.

Each source writes a durable checkpoint receipt before replacing generated
working files. Successful cleaning remains pending until the database's accepted
publication history proves that the whole refresh committed. A stopped process
or rejected combined build therefore cannot make an unverified replacement file
eligible for a later "retain previous data" fallback. The next refresh stops for
recovery. This matters even when a replacement has the same row count and dates:
those checks alone cannot establish that its values were previously accepted.

This guarantee applies to the supported refresh workflows. Intermediate clean,
Parquet, catalog, and export products are preparation artifacts; they are not
the database publication authority and are not a multi-file atomic bundle.
Standalone low-level cleaning/build functions are developer preparation tools.
After using those functions, their logs must not be described as accepted
database lineage until the validated publication workflow completes. The database
builder preserves immutable history and previous publication mappings during its
schema reset, but removes the current acceptance pointer until new QA and audit
publication complete. The migration command refuses to treat such an unvalidated
rebuild as an already accepted legacy database. Forecasts
continue to read the live DuckDB as their input authority.

## Commands

The existing commands remain the normal entry points:

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --stage refresh
.\.venv\Scripts\python.exe run_pipeline.py --stage refresh --source zillow
.\.venv\Scripts\python.exe run_system_refresh.py
```

After a complete Zillow replacement, only the new cleaning method is current
for that feed. Earlier events and published audit records remain available.
The general build checkpoints the analytical Parquets as well as each source's
generated files. A failed candidate restores this run's files in reverse order
before releasing the publication lock. If the process exits abruptly, inspect
the pending checkpoint and use the documented recovery workflow. Recovery
never rolls back a committed publication or an archived raw file.

The integrated runner retains the validated general snapshot when finance B/C
are held or skipped; it no longer rewrites audit mirrors through an unnecessary
second metadata pass. If a finance product is rebuilt, its integrated database
and audit are validated and published as another candidate snapshot. If that
candidate fails, accepted generated finance inputs are restored from checkpoints;
new unaccepted products are retained under the ignored run directory for review.
Once the database commit succeeds, a later mirror-writing failure does not roll
back the finance inputs that match the accepted database.

A checkpoint receipt is written before those finance files change. If the process
is killed before it can restore or commit them, the next refresh stops before
acquisition. It proceeds only when the accepted database's publication history
proves that the interrupted run committed, or after an operator restores the
recorded accepted backups and records completed recovery. Pending or corrupt
receipts cannot be cleared merely by claiming success in a filesystem flag.
Checkpoint backups and their checksums are retained in that run's ignored output
directory; automatic checkpoint replay is deliberately not performed. This
finance-file recovery is separate from the audit-mirror recovery command below.

For the one-time migration, first inspect the plan, then apply it:

```powershell
.\.venv\Scripts\python.exe scripts/repair_transformation_audit.py
.\.venv\Scripts\python.exe scripts/repair_transformation_audit.py --apply
```

The repair uses the actual completed refresh receipt, current local log, live
database, and historical log files available in Git. It preserves original
source and execution fields. Historical events with unknown original run IDs
are labeled `legacy_import_unverified`; they are never presented as newly
executed transformations or independently proven historical successes.

For duplicate legacy current keys, choose the most recent original execution
timestamp when all candidates have valid timestamps. Otherwise retain the last
legacy CSV entry and disclose the ambiguity in the migration receipt. Every
original record remains in history. Finance C information cutoffs remain distinct.

The repair copies the accepted DuckDB, adds audit metadata, verifies unchanged
canonical observations, and publishes the candidate. It does not download new
sources, recompute housing values, or refit forecasts. Backups and Git recovery
receipts are kept under its `output/refresh/audit_repair_.../` directory.

The December 10 repair recovered **545 historical events** from 13 Git versions
and the current local log. It selected **139 current pointers** from 173 legacy
rows, retaining all displaced rows in history. All 19 duplicate-key groups were
resolved using original execution timestamps; none required an ambiguous choice.
Canonical observations remained **2,767,318 rows**, with the same whole-fact
hash before and after. The [migration receipt](../metadata/transformation_audit_migration.json)
records the checks and accepted source-run identity. Historical run IDs and
publication status remain explicitly unknown for the recovered legacy events.
The [verification record](../output/qa/transformation_audit_validation_2026_12_10.json)
records the full-suite and focused regression results, database QA, exact audit
mirror agreement, and unchanged canonical data identity after the repair.

If the database was accepted but CSV mirror writing was interrupted:

```powershell
.\.venv\Scripts\python.exe scripts/repair_transformation_audit.py --recover-mirrors
```

This restores the exact embedded audit files. It does not manufacture a new
transformation or report a new source refresh. Divergent local mirrors are
preserved as recovery evidence before replacement.

For an interrupted **source** refresh, inspect the recorded run before restoring
its generated inputs (replace `RUN_ID` with the ID in the blocking message):

```powershell
.\.venv\Scripts\python.exe scripts/repair_transformation_audit.py --recover-source-run RUN_ID
.\.venv\Scripts\python.exe scripts/repair_transformation_audit.py --recover-source-run RUN_ID --apply
```

Recovery handles the whole uncommitted run in reverse checkpoint order because
sources share the coverage baseline and staged current log. It verifies recorded
backups, retains rejected products for diagnosis, and refuses to roll back a run
proven committed by the accepted database. Historical audit events and raw source
archives are preserved. The first command is read-only; the second restores
generated working inputs and records recovery. It does not refresh providers or
change the accepted database's observations.

## Reading the audit in SQL

```sql
SELECT publication_id, source_run_id, validated_at_utc, validation_json
FROM metadata.transformation_publication;

SELECT transformation_id, source_id, stage, run_id, executed_at, event_status
FROM metadata.transformation_log
WHERE source_id = 'census_bps_county';

SELECT transformation_id, source_vintage, executed_at, event_status
FROM metadata.transformation_history
WHERE transformation_id IN (
    'bps_5_plus_distributed_completion_lag_v1',
    'bps_5_plus_stock_flow_pipeline_v1'
)
ORDER BY executed_at;
```

The [audit dictionary](../metadata/transformation_audit_dictionary.csv) defines
the fields and acceptance rules. The normal [refresh guide](database_build_and_refresh.md)
explains provider acquisition, source holds, and history policies. A Git pull
transfers code and reviewed metadata; collaborators still need their separately
provisioned writable database and source archives, then their own validated
local migration/refresh. Do not copy another computer's audit CSV onto an
unrelated local database and assume it describes that database.
