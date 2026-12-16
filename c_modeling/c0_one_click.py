"""Run all housing forecasts from input checks through model summaries."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--run-root", type=Path, help="Fresh folder directly under output/forecasting")
    parser.add_argument("--workers", type=int, default=4, help="Parallel tuning workers (default 4)")
    parser.add_argument("--tuned-as-of", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="Observation cutoff for tuning only (default is the reviewed date)")
    args = parser.parse_args(argv)
    if args.workers < 1 or (sys.platform == "win32" and args.workers > 61):
        parser.error("Use a positive worker count (maximum 61 on Windows).")
    if args.run_root is None:
        return args
    base = PROJECT_ROOT / "output/forecasting"
    target = (PROJECT_ROOT / args.run_root).resolve()
    if target.parent != base.resolve() or target.name in {"current", "tuned_review", "recent_window_review"}:
        parser.error("--run-root must be a new study folder directly under output/forecasting.")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        parser.error(f"Run folder must be empty. Existing files were preserved in {target}.")
    args.run_root = target
    return args


def _reserve_default_folder(root: Path, started_at: datetime) -> Path:
    """Claim a unique folder even when launches share a local start minute."""
    base = root / "output/forecasting"
    base.mkdir(parents=True, exist_ok=True)
    stamp = started_at.astimezone().strftime("Forecast %Y-%m-%d %H-%M")
    target = base / stamp
    suffix = 2
    while True:
        try:
            target.mkdir()
            return target
        except FileExistsError:
            target = base / f"{stamp} ({suffix})"
            suffix += 1


def main(argv=None) -> int:
    args = parse_args(argv)
    started_at = datetime.now(timezone.utc)
    try:
        import duckdb
        from c_modeling import c1_prepare_inputs, c2_model_train, c3_model_summaries
        from src.forecasting.recent_run import identity
    except ImportError as exc:
        print(f"{exc}. Install requirements.txt in the project environment.", file=sys.stderr)
        return 1

    root, output = PROJECT_ROOT, args.run_root
    stage = "C1"
    try:
        print("C1  Validate the working project and live forecasting inputs", flush=True)
        live = c1_prepare_inputs.run(root, tuned_as_of=args.tuned_as_of)
        if output is None:
            output = _reserve_default_folder(root, started_at)
        else:
            output.mkdir(parents=True, exist_ok=True)
        if any(output.iterdir()):
            raise ValueError(f"Run folder is no longer empty. Existing files were preserved in {output}.")
        # Exclusive creation also prevents two launches from sharing a named folder.
        with (output / "request.json").open("x", encoding="utf-8") as stream:
            json.dump(dict(started_at=started_at.isoformat(), live=live,
                           workers=args.workers, tuned_as_of=args.tuned_as_of),
                      stream, indent=2, default=str)
        print(f"Run folder: {output}", flush=True)
        stage = "C2"
        print("C2  Fit and backtest all models", flush=True)
        c2_model_train.run(root, output, workers=args.workers, tuned_as_of=args.tuned_as_of)
        stage = "C3"
        print("C3  Summarize accuracy, freshness and training windows", flush=True)
        c3_model_summaries.run(root, output)
        if identity(root / "database/housing.duckdb") != live:
            raise ValueError("Canonical observations changed during forecasting.")
        # Publish the completion marker only after the entire receipt is on disk.
        pending = output / "completed.json.tmp"
        with pending.open("x", encoding="utf-8") as stream:
            json.dump(dict(completed_at=datetime.now(timezone.utc).isoformat(), live=live,
                           stages=["C1", "C2", "C3"]), stream, indent=2)
        pending.rename(output / "completed.json")
    except KeyboardInterrupt:
        print(f"Interrupted at {stage}. The run did not complete.", file=sys.stderr)
        return 130
    except (OSError, ValueError, KeyError, RuntimeError, duckdb.Error, subprocess.CalledProcessError) as exc:
        print(f"Stopped at {stage}. {exc}\nSee docs/forecasting_walkthrough.md.", file=sys.stderr)
        return exc.returncode if isinstance(exc, subprocess.CalledProcessError) else 1
    print(f"Completed C1-C3. Results: {output}")
    print(f"Start with {output / 'tuned/summary/best_bvar_by_location.csv'}")
    return 0


if __name__ == "__main__":
    # Set before importing NumPy. Spawned tuning workers inherit these limits.
    for name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS"):
        os.environ[name] = "1"
    raise SystemExit(main())
