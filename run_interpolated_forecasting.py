"""Reproduce the authorized October 2025 macro-input interpolation experiment."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

for name in ('OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'OMP_NUM_THREADS'):
    os.environ.setdefault(name, '1')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', choices=['all', 'inputs', 'county', 'zip', 'assemble', 'summarize', 'package'], default='all')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    from src.forecasting.interpolation_run import run
    run(Path(__file__).resolve().parent, stage=args.stage, output=args.output)


if __name__ == '__main__':
    main()
