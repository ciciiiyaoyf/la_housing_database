# Configuration

Defines which sources, variables, geographies, and methods the pipeline uses.

`forecasting_week1.yaml` fixes the monthly validation and test origins, horizons,
training windows, county comparison and candidate models for the Week 1 backtest.

| Files | Role |
|---|---|
| `sources.yaml`, `pipeline.yaml` | Provider acquisition contracts, named source groups, output paths, method settings, and refresh holds. |
| `variables.yaml`, `variable_metadata.csv` | General variable definitions and explicit unit/temporal classifications. |
| `variable_metadata_provenance.json` | Origin and review history of those classifications. |
| `geographies.yaml`, `la_zcta_reference.json` | Geography definitions; postal ZIP and Census ZCTA stay distinct. |
| `rent_control_policy_crosswalk.csv` | Policy scaffold; incomplete coverage does not authorize exact exposure estimates. |
| `nine_constructions.yaml` | Explicit source-table projections and row types for the combined nine-construction table; existing variable IDs and frequencies remain unchanged. |
| `version_a_*`, `version_b_*`, `version_c_*` | Separate benchmark and monthly finance contracts. |

These files affect computation, not just display. Version A files are checksum-frozen;
method changes require a documented version update and validation.

`pipeline.yaml` defines the `redfin` source group for `--source redfin`: it selects
both county and ZIP sources. Group selection preserves each source's validation
and refresh holds; it does not change observations or source definitions.

The
[full-project collaboration workflow](../README.md#collaborate-on-the-full-project)
uses Git for code and tracked metadata, separately provisioned working data,
and local builds of the actual DuckDB database. Credentials stay outside YAML
and tracked project files.

[Project tutorial](../README.md) · [Build and refresh guide](../docs/database_build_and_refresh.md)
