"""Summarize fixed and recent-window forecasts without refitting the models."""
from __future__ import annotations

import csv
from pathlib import Path

from src.forecasting import model_freshness, model_scorecard, recent_evidence


def run(root: Path, destination: Path) -> None:
    """Build the scorecard and matched comparison from this run's completed stages."""
    root = root.resolve()
    destination = (root / destination).resolve()
    out = destination / "scorecard"
    recent = destination / "recent"
    accuracy = model_scorecard.build(root, out, run_dir=destination)
    freshness = model_freshness.build(root, out, run_dir=destination)
    if not freshness["saved_run_matches_live_canonical_facts"]:
        raise ValueError("Live DuckDB facts differ from this run's interpolation evidence.")
    transformations = [
        ("saved_accuracy", "Fixed forecast ledgers and scores, plus current interpolation choices",
         "Reconcile RMSE=sqrt(mean((predicted-actual)^2)) and MAE=mean(abs(predicted-actual))",
         "Match geography, target, horizon, phase, training start and origins without refitting"),
        ("paired_postgap_accuracy", "Original and fallback forecasts",
         "Compute both error measures on matching finite forecasts for the same origins and targets",
         "Preserve pending outcomes and instability flags. Post-gap scores never select models"),
        ("completed_input_coverage", "Read-only live DuckDB tables and the saved fits from this run",
         "Intersect required nonmissing completed months and compare with each fitted period",
         "Missing inputs yield no joint endpoint. Endpoints alone cannot establish continuity"),
        ("source_release_calendar", "Provider calendar and live source provenance",
         "Match provider schedules by source ID and preserve separate retrieval and release dates",
         "A scheduled publication does not prove local ingestion"),
    ]
    with (out / "scorecard_transformation_log.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["transformation_id", "inputs", "method", "limitations"])
        writer.writerows(transformations)

    review = recent_evidence.export_joint_review(recent, recent / "joint_review")
    print(f"Scorecard rows: {accuracy['output_rows']}", flush=True)
    print(f"Matched training-window comparisons: {review['cohort_rows']}", flush=True)
