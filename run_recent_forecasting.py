"""Refit live-DuckDB families and a predeclared recent-window comparison."""
from __future__ import annotations
import os
for name in ('OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'OMP_NUM_THREADS'):
    os.environ[name] = '1'
import argparse
from pathlib import Path
from src.forecasting.recent_run import run

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', choices=['all', 'inputs', 'county', 'zip', 'finance', 'summarize'], default='all')
    parser.add_argument('--config', type=Path, default=Path('config/forecasting_recent_windows.json'))
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    run(Path(__file__).resolve().parent, args.config, args.output, args.stage)
