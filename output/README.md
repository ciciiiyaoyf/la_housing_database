# Generated results and published evidence

The concise [final model/window Word report](docx/LA_Housing_Training_Window_Comparison_2026_12_10.docx)
uses the fresh live-DuckDB experiment. Its compact, reviewed
[evidence bundle](forecasting/recent_window_review/) contains joint winners,
candidate metrics, exact cohort membership, transformation rules, source hashes
and QA. Each row pairs one model and window with its own validation/later
RMSE and MAE. The later-best column is retrospective, not a replacement for
validation selection. See [rebuild and scope](../docs/forecasting_recent_windows.md).
Finished documents are retained as deliverables; their generation/rendering code
is excluded from the repository. Rebuild commands reproduce the numerical evidence.

The current GitHub-visible forecasting results are in
[`forecasting/current/`](forecasting/current/), with the reviewed
[interpolation report](pdf/BVAR_Interpolation_2026_12_10.pdf). Read the
[current-results guide](../docs/forecasting_results.md) and the
[assumption and failure register](../docs/forecasting_assumptions_and_failures.md)
before interpreting the tables. These are research outputs dated December 10,
2026, not a continuously updated prediction service.

| Published evidence | Meaning |
|---|---|
| `selected_model_accuracy.csv`, `model_candidate_accuracy.csv` | Every adopted choice and all saved candidate scores, with RMSE and MAE, matching groups, sample counts, and eligibility. |
| `postgap_paired_accuracy.csv`, `financing_model_accuracy.csv` | Both error measures for paired interpolation/fallback comparisons and separately scoped M5/M7 experiments. |
| `selected_model_data_periods.csv`, `model_input_freshness.csv` | Saved fitted periods and actual input-by-input live DuckDB coverage; completed endpoints and benchmark-parent constraints remain explicit. |
| `source_freshness.csv`, `financing_data_freshness.csv` | Accepted source coverage/provenance, official release calendars, and underlying finance reference periods. |
| `accuracy_manifest.json`, `model_freshness_manifest.json`, `scorecard_transformation_log.csv` | Source/output hashes, audit timestamps, read-only database identity, formulas, and limitations for the scorecard. |
| `scorecard_validation.json` | Historical scorecard verification, including the then-active local refresh-lineage failure. The later audit repair resolves that failure; this original receipt is preserved without rewriting its result. |
| `current_model_choices.csv` | The active county and LA ZIP selection for each outcome/horizon, with model and interpolation flags. |
| `current_forecasts.csv`, `march_2027_forecasts.csv` | Forecast levels, training periods, information endpoints and target dates; March may have multiple selection policies per ZIP. |
| `postgap_comparison_by_location.csv`, `zip_postgap_summary.csv` | Recent interpolated-original versus complete-data fallback errors; they do not change the frozen validation ranking. |
| `bvar_vs_baselines_by_location.csv`, `bvar_vs_baselines_summary.csv` | Base validation and retrospective comparisons against AR(3) and no-change models. |
| `imputed_inputs.csv`, `interpolation_transformation_log.csv` | All nine constructed macro values, both anchors, method, flags and source lineage. |
| `county_*`, `zip_*` failure/diagnostic/coverage files | Exact exclusions, failed jobs, unstable fitted systems, current decisions, and data availability. Empty failure files mean no recorded failures for that specific scope. |
| `m5_*`, `m7_*` | Retained payment and exploratory mortgage-debt results, distinct from the primary selected-model map. |
| `source_status.csv`, `source_coverage.csv` | Reviewed source-refresh ledger and validated nonmissing coverage. The current ledger is the later completed all-source run; accepted, retained, and failed-source actions remain explicit. Saved forecast calculations retain their original run inputs. |
| `qa_results.json`, `publication_validation.json` | Calculation-delivery checks and the separate pre-push verification, respectively. A check is not native Stata execution. |
| `publication_manifest.json` | Exact source location, role, file size and SHA-256 for each published evidence file. |

The separate [audit-repair verification](qa/transformation_audit_validation_2026_12_10.json)
records the repaired history/current pointers, unchanged canonical observations,
current database QA and regression results. See the
[audit guide](../docs/transformation_audit.md) for publication and recovery rules.

Rebuild current calculations in the fully provisioned working project, then
publish only the declared evidence allowlist:

```powershell
.\.venv\Scripts\python.exe run_final_forecasting.py --stage all
.\.venv\Scripts\python.exe run_model_scorecard.py
.\.venv\Scripts\python.exe scripts/publish_forecasting_evidence.py
```

The latter copies saved reviewed results; it does not refresh data, rerun models,
change observations, or push to GitHub. Its allowlist is
`config/forecasting_publication.json`. Commit the refreshed evidence, the code,
configuration and documentation together after verification. The current dated
experiment is deliberately fixed; adopting a new issue date requires reviewing
its configuration, coverage, assessments and documentation.

The full calculation directories `forecasting/finalization_2026_12_10/` and
`forecasting/interpolation_2026_12_10/` remain local. They contain native input
panels, row-level provenance, coefficients, complete calculations and delivery
packages. Stata instructions are in [`stata/README.md`](../stata/README.md).
Git does not provision the writable database, raw archives, or native input
panels. Collaborators require separately provisioned working data and a local
rebuild; no database snapshot or legacy installer is distributed.

| Local generated folder | Purpose |
|---|---|
| `exports/` | Query exports and definitions; only the reviewed variable dictionary is tracked by default. |
| `coverage/`, `qa/` | Source/geography/date coverage, structural checks, warnings and source-specific QA. |
| `refresh/`, `system_refresh/` | Acquisition attempts, retained-source actions and build evidence; not a guarantee every source refreshed. |
| `public_browser/` | Generated static viewer builds; deployment is a separate operation. |
| `archive/` | Superseded reports and presentation artifacts, excluded from Git. Earlier published versions remain in Git history. |

The former published Week 1 artifacts are retired to ignored
`archive/retired_week1_2026_12_10/`. Their maintained regression harness can still
produce a new local run; old scores are not current model evidence. Raw archived
source vintages remain immutable in `data/raw/`; this cleanup never moves or
edits them. Preserve local QA/provenance needed for reproducibility.
