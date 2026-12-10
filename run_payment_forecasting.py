"""Run the focused LA M5 payment experiment using only the live DuckDB."""

import argparse
from pathlib import Path

from src.forecasting.payment_bvar import run_payment_experiment


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=root / "database/housing.duckdb")
    parser.add_argument("--config", type=Path, default=root / "config/forecasting_m5_payment.yaml")
    parser.add_argument("--output", type=Path, default=root / "output/forecasting/m5_payment_revision_2026_12_08")
    args = parser.parse_args()
    summary = run_payment_experiment(args.database, args.config, args.output)
    print(f"M5 payment experiment: {args.output.resolve()}")
    print(f"Successful model fits: {summary['successful_fits']}; failed fits: {summary['failed_fits']}")
