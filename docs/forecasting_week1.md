# Univariate regression harness

The maintained `run_forecasting.py` command runs the original univariate exercise
harness and its numerical regression checks. It is not the current BVAR selection
or future-forecast entry point. For current results use [forecasting results](forecasting_results.md),
[finalization](forecasting_finalization.md), and the [assumptions and failures](forecasting_assumptions_and_failures.md).

```powershell
.\.venv\Scripts\python.exe run_forecasting.py
```

The command reads the provisioned live DuckDB and writes a new local
`output/forecasting/week1/` run. Its configuration is
`config/forecasting_week1.yaml`. The old published Week 1 results have been
removed from the current Git tree and preserved in Git history and the
maintainer's ignored `output/archive/retired_week1_2026_12_10/` folder.
A fresh clone does not contain those local fixtures.

The univariate implementation and tests remain for regression coverage and
teaching. They do not drive the accepted M1-M4/M8 BVAR choices. The optional
`scripts/report_authoring/build_week1_answers.py` can render a newly generated
exercise report when its separate Word/PDF dependencies are installed; it is
not required by the current forecasting or data-refresh commands.
