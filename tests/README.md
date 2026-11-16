# Verification tests

The Week 1 forecasting tests verify calendar and provenance checks, recursive
forecasts, common evaluation samples, validation-only selection, and agreement
with an independent calculation on the provisioned database.

Checks acquisition, source cleaning, identifiers, formulas, missingness, geography,
frequency, provenance, finance vintages, query/export behavior, and structural QA.
Combined nine-construction checks also cover source-row reconciliation, retained
nulls and diagnostics, row-type keys, variable applicability, and filtered exports
without geographic copying or quarterly-to-monthly expansion.
Browser category checks cover subject labels, finance/scenario/regime families,
and unchanged variable choices and metadata when the picker is grouped.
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

[Project tutorial](../README.md) · [Build and refresh guide](../docs/database_build_and_refresh.md)
