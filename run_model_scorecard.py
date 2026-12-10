"""Document saved model accuracy and audit current DuckDB input freshness.

This command does not refresh sources, fit models, or change the saved selection.
The accuracy evidence retains its original run date; the live-data audit records
its own timestamp. Run only in a fully provisioned working project.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,
                        default=Path("output/forecasting/model_scorecard_2026_12_10"))
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    out = args.output if args.output.is_absolute() else root / args.output
    from src.forecasting.model_scorecard import build as build_accuracy
    from src.forecasting.model_freshness import build as build_freshness

    accuracy = build_accuracy(root, out)
    print(json.dumps({"accuracy_rows": accuracy["output_rows"]}), flush=True)
    freshness = build_freshness(root, out)
    print(json.dumps({"freshness_rows": {name: info["rows"] for name, info in freshness["files"].items()},
                      "audited_at_utc": freshness["read_transaction_started_at_utc"],
                      "saved_run_matches_live_canonical_facts": freshness["saved_run_matches_live_canonical_facts"]}), flush=True)
    transformations = [
        ("saved_accuracy", "Saved forecast ledgers and saved metrics",
         "Reconcile RMSE=sqrt(mean((predicted-actual)^2)) and MAE=mean(abs(predicted-actual)); join frozen current choices",
         "No refit or new selection; exact geography/target/horizon/phase/start/origin matching"),
        ("paired_postgap_accuracy", "Saved original and fallback forecasts",
         "Inner-pair finite actual/forecast errors by evaluated origin and target; calculate both error measures on the same pairs",
         "Preserve pending outcomes and instability flags; never use post-gap scores for selection"),
        ("completed_input_coverage", "Read-only live DuckDB tables",
         "Retain nonmissing completed calendar months; intersect all required input calendars; compare with saved fitted period",
         "Missing required inputs yield no joint endpoint; endpoint alone does not establish continuity or model eligibility"),
        ("source_release_calendar", "Verified official-source calendar configuration and live provenance",
         "Join documented provider schedules by source ID without converting retrieval/vintage labels into publication dates",
         "Scheduled publication is not local ingestion; unfinished monthly aggregates remain incomplete"),
    ]
    with (out / "scorecard_transformation_log.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["transformation_id", "inputs", "method", "limitations"])
        writer.writerows(transformations)


if __name__ == "__main__":
    main()
