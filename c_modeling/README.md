# Forecasting workflow

[Prepare the project](../docs/forecasting_walkthrough.md#2-prepare-the-project-once)
and activate its Python environment. From the project root, start the full
workflow with one command.

```bash
python c_modeling/c0_one_click.py
```

## Read the code in order

| File | Responsibility |
|---|---|
| [C0 · One click](c0_one_click.py) | Resolves the project root, sets the run options, calls C1 → C2 → C3 and records completion. This is the only forecasting entry point. |
| [C1 · Prepare inputs](c1_prepare_inputs.py) | Checks nonmissing observations, macro anchors, finance coverage and lineage in the working DuckDB. Runs project validation before fitting. |
| [C2 · Train models](c2_model_train.py) | Runs the historical exercises, fixed county and postal ZIP models, payment and debt comparisons, operational forecasts, macro extension, recent windows and tuning. |
| [C3 · Summarize models](c3_model_summaries.py) | Reconciles errors with forecasts, compares training periods with available data and ranks model/window combinations on matching locations. |

C1–C3 are imported by C0. Within C2, [tuning.py](tuning.py) sets up the
reviewed grid for this run and calls [tuning_run.py](../src/forecasting/tuning_run.py)
for inputs, counties, ZIPs, finance and summaries. Follow the
[model walkthrough](../docs/forecasting_walkthrough.md#4-follow-model-selection-from-observations-to-forecasts)
to trace an observation through selection and backtesting.

## Run settings

All settings are optional arguments to C0. They leave the sequence unchanged.

| Setting | Default | Effect |
|---|---|---|
| `--workers` | `4` | Number of parallel tuning workers. Use fewer on a machine with limited memory. |
| `--tuned-as-of` | Reviewed tuning date | Sets the tuning observation cutoff in `YYYY-MM-DD` format. Fixed studies keep their configured dates. |
| `--run-root` | `output/forecasting/Forecast YYYY-MM-DD HH-MM` (local start time) | Names a fresh directory directly under `output/forecasting/`. Existing files are never overwritten. |

## Check the result

After C1 passes, C0 prints the run directory and records the UTC start in
`request.json`. Runs in the same minute get separate folders ending in ` (2)`, ` (3)`, and so on.
Wait for `completed.json` before using the results. Start with
`tuned/summary/best_bvar_by_location.csv` and the
[ZIP 90001 example](../docs/forecasting_walkthrough.md#5-read-one-forecast-and-its-errors).
See the [output map](../output/README.md) for the other studies.

For ZIP rent forecasts, `rent_join_review_flag` indicates that two consecutive
observed rent months within the training window came from different sources
or different file contents. The check uses the live DuckDB source IDs and
checksums. Downloading the same file twice leaves the flag clear. Earlier
forecast folders retain the flags recorded when those studies ran.

If a stage fails, correct the reported issue and launch C0 again in a fresh
folder. Each launch runs from the beginning. Source refreshes and the optional
[native Stata comparison](../stata/README.md#stata-and-python-file-map) are
separate from Python estimation.
