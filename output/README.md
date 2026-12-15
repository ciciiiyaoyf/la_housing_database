# Generated results and published evidence

## Find a new forecast run

From the repository root in the activated project environment, run
`python c_modeling/c0_one_click.py`. Use the printed
`output/forecasting/run_<timestamp>/` path. Check `completed.json` before
using the results. A directory with only `request.json` or unfinished stages
can belong to an interrupted run. Start with
`tuned/summary/best_bvar_by_location.csv` for the selected specifications.
The [forecasting walkthrough](../docs/forecasting_walkthrough.md) explains
the inputs and comparisons.

| Inside `run_EXAMPLE/` | Contents |
|---|---|
| `historical/week1/` and `historical/payment/` | Univariate exercises and the separate 10%/20% down-payment comparison. |
| `fixed/` and `payment20/` | Observed-data forecasts, frozen rankings, retained M5 comparison, failures and native inputs. |
| `interpolation/` | Nine approved macro estimates, paired fallback comparisons, current projections and Stata inputs. |
| `recent/` and `recent/joint_review/` | Full, 60-month and 48-month histories and joint model/window rankings. |
| `tuned/` | Applied `config.json`, county/ZIP and finance results and `summary/` with local choices and paired accuracy. |
| `scorecard/` | Accuracy, input coverage and source dates for the fixed study. |
| `BVAR_Stata_Delivery_*.zip` and `BVAR_Interpolation_Delivery_*.zip` | Fixed and interpolation inputs, code and provenance for native verification. Their filenames describe the study date. Use the enclosing run folder to identify the calculation. |

## Reviewed evidence

The [model/window Word report](docx/LA_Housing_Training_Window_Comparison_2026_12_10.docx)
describes the December 10, 2026 comparison. Its reviewed
[evidence bundle](forecasting/recent_window_review/) contains joint winners,
candidate metrics, exact cohort membership, transformation rules, source hashes
and QA. Each row pairs one model and window with its own validation/later
RMSE and MAE. The later-best column is retrospective, not a replacement for
validation selection. See [rebuild and scope](../docs/forecasting_recent_windows.md).
The [tuning review](forecasting/tuned_review/) records the separate December 11
experiment. Keep dated reviews distinct from newly computed results.

The files below belong to [the December 10 fixed-model publication](forecasting/current/).
Read the [interpolation report](pdf/BVAR_Interpolation_2026_12_10.pdf),
[results guide](../docs/forecasting_results.md) and
[assumption and failure register](../docs/forecasting_assumptions_and_failures.md)
for scope and limitations.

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

## Local working data and publication

New runs leave the reviewed evidence unchanged. The
[publication configuration](../config/forecasting_publication.json) identifies
the original sources for that release. Any new publication requires review of
the intended files, methods, coverage and checksums. The workflow produces
numerical evidence. Finished reports are stored separately from authoring code.

Archived examples include `forecasting/finalization_2026_12_10/` and
`forecasting/interpolation_2026_12_10/`. Use the new run's own inputs for
[Stata verification](../stata/README.md). Git does not provision the writable
database, raw archives or native input panels. Follow the [local rebuild and
refresh guide](../docs/database_build_and_refresh.md) with the full working data.

| Local generated folder | Purpose |
|---|---|
| `exports/` | Query exports and definitions; only the reviewed variable dictionary is tracked by default. |
| `coverage/`, `qa/` | Source/geography/date coverage, structural checks, warnings and source-specific QA. |
| `refresh/`, `system_refresh/` | Acquisition attempts, retained-source actions and build evidence; not a guarantee every source refreshed. |
| `public_browser/` | Generated static viewer builds; deployment is a separate operation. |
| `archive/` | Superseded reports and presentation artifacts, excluded from Git. Earlier published versions remain in Git history. |

The former published Week 1 artifacts are retired to ignored
`archive/retired_week1_2026_12_10/`. Each run produces a new local
`historical/week1/` comparison. Preserve immutable raw vintages in `data/raw/`
and the QA and provenance records needed for reproducibility.
