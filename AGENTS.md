# Instructions for coding agents

- Raw files are immutable. Never edit, replace, or delete an archived raw vintage.
- Never fabricate observations, endpoints, source metadata, or successful ingestion.
- Use the live DuckDB database as the source of record for forecasting inputs. Check actual nonmissing coverage in its tables, not just geography registrations or existing exports. Do not expand model inputs directly from raw archives or external files; missing source data must first be ingested and validated in DuckDB before being used in a new forecasting run.
- Use only official public downloads, documented APIs, and provider-published files.
- Preserve source vintage, retrieval timestamp, checksum, source filename, and geography.
- Keep postal ZIP codes distinct from Census ZCTAs. Preserve leading zeros in all identifiers.
- Do not interpolate housing data or fill ZIP observations with county observations silently.
- Treat Redfin ZIP Key Metrics as overlapping rolling-three-month observations. Keep the national CSV raw-only, filter with the versioned LA County ZIP reference, and never relabel active listings as inventory.
- The sole active rent index is Zillow ZORI smoothed and seasonally adjusted, all homes plus multifamily. Keep archived NSA vintages out of active ingestion, clean tables, facts, and panels.
- Every transformation must be represented in code, the variable dictionary, and the transformation log.
- Source-specific frequency conversion rules must be explicit; never apply one aggregation rule to all variables.
- Structural QA failures must stop validation. Plausible economic outliers should be warnings for review.
- Run `pytest` and `python run_pipeline.py --stage validate` before declaring work complete.
- Collaborators use the full working project and actual writable DuckDB through Git and CLI workflows. Do not offer or distribute database snapshots or direct collaborators to the legacy release installer. Git does not transfer ignored database/source/build files; document their required separate provisioning and local rebuild or refresh.
- Update `README.md`, configuration, tests, and the data dictionary whenever schemas or methods change.
- Keep the project Python 3.11+ compatible and avoid unnecessary frameworks.
- Keep README.md files at the project root and top-level module folders. Describe nested modules in their parent guide.
- Use output/ for generated exports, QA, and reports. Historical presentation artifacts belong in the ignored output/archive/ tree, not a second outputs/ folder.
