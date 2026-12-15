# Week 1 univariate forecasts

The [forecasting workflow](forecasting_walkthrough.md) includes the original
univariate exercise and its numerical regression checks. Run it once from
the repository root with the project environment activated.

```text
python c_modeling/c0_one_click.py
```

Inside the printed `output/forecasting/run_<timestamp>/` directory, open
`historical/week1/` for observations, forecasts, model choices, accuracy and
audit tables. [week1.py](../src/forecasting/week1.py) reads the provisioned
live DuckDB using [forecasting_week1.yaml](../config/forecasting_week1.yaml).
The univariate exercise supports teaching and regression testing. Its
rankings do not enter the [fixed BVAR selections](forecasting_finalization.md)
or tuned forecasts.

The old `output/forecasting/week1/` is an archived example. Previous
published results remain in Git history and the maintainer's ignored
`output/archive/retired_week1_2026_12_10/`. A fresh checkout requires the
[working data](database_build_and_refresh.md) separately.
