"""Internal full-grid search for one C2 run, bound to the live database."""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path

from src.forecasting import tuning_run
from src.forecasting.recent_run import identity


def settings(root: Path, as_of: date | None) -> dict:
    grid = json.loads((root / "config/forecasting_tuning.json").read_text(encoding="utf-8"))
    reviewed = root / "output/forecasting/tuned_review/resolved_config.json"
    if grid != json.loads(reviewed.read_text(encoding="utf-8")):
        raise ValueError("The tuning grid differs from the reviewed configuration.")
    tuning_run.validate_config(grid)
    if as_of:
        grid["as_of"] = as_of.isoformat()
    return grid


def run(root: Path, output: Path, *, workers: int, as_of: date | None) -> None:
    grid = settings(root, as_of)
    grid["output_directory"] = output.relative_to(root).as_posix()
    output.mkdir()
    config_file = output / "config.json"
    config_file.write_text(json.dumps(grid, indent=2) + "\n", encoding="utf-8")
    live = identity(root / "database/housing.duckdb")
    for stage in ("inputs", "county", "zip", "finance", "summarize"):
        print(f"C2 tuning / {stage}", flush=True)
        tuning_run.run(root, config_file, stage, workers=workers)
    receipt = json.loads((output / "summarize_verification.json").read_text(encoding="utf-8"))
    if receipt["canonical_after"] != live or not receipt["canonical_facts_unchanged"]:
        raise ValueError("Live data changed during tuning.")
