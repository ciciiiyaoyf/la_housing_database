"""Refresh summaries must identify actionable sources without replaying tracebacks."""

import pandas as pd
import pytest

from src.common.refresh_summary import source_issue_lines


def test_quiet_for_successes_and_missing_report():
    assert source_issue_lines(None) == source_issue_lines(pd.DataFrame()) == []
    report = pd.DataFrame([
        dict(source_id="a", refresh_status="new_archive_acquired", is_blocking=False,
             clean_refresh_status="new_clean_output_verified"),
        dict(source_id="b", refresh_status="latest_archive_verified_or_period_archive_reused",
             is_blocking="False", clean_refresh_status="verified_no_endpoint_regression",
             action_required=pd.NA, detail="Existing data verified."),
    ])
    assert source_issue_lines(report) == []


def test_provider_failure_beats_controller_exception_and_hides_requests(monkeypatch):
    monkeypatch.setenv("CENSUS_API_KEY", "actual-key-value")
    report = pd.DataFrame([dict(
        source_id="census_acs", dataset_name="Historical ACS table", is_blocking="True",
        refresh_status="automatic_refresh_failed", clean_refresh_status="failed_retained_previous",
        action_required="Check the source report.",
        detail="Historical table rejected actual-key-value.\nSet CENSUS_API_KEY and retry. "
               "Request URL: https://example.test/path?key=private Authorization: Bearer sensitive",
        clean_refresh_detail="acquisition failed; previous accepted products retained: "
                             "SourceRefreshBlocked: See metadata/source_refresh_status.csv",
    )])
    line, = source_issue_lines(report)
    for expected in ("Failed", "census_acs", "Historical ACS table", "Set CENSUS_API_KEY"):
        assert expected in line
    for excluded in ("actual-key-value", "\n", "private", "https:", "sensitive", "SourceRefreshBlocked"):
        assert excluded not in line


@pytest.mark.parametrize("root", ["/Users/example/project/", "C:\\Users\\example\\project\\"])
def test_missing_product_keeps_both_causes_and_counts_unreached(root):
    path = root + ("data/clean/hdis.parquet" if root.startswith("/") else "data\\clean\\hdis.parquet")
    report = pd.DataFrame([
        dict(source_id="hdis", dataset_name="System performance", refresh_status="automatic_refresh_failed",
             clean_refresh_status="accepted_data_unavailable", is_blocking=True,
             detail="ValueError: HDIS service unavailable. No readable accepted source product "
                    "is available; publication must stop.",
             clean_refresh_detail=f"Cannot retain accepted data for hdis: {path}. "
                                  "Restore/provision the accepted project state before a partial refresh."),
        dict(source_id="next", refresh_status="not_started", clean_refresh_status="not_started"),
        dict(source_id="last", refresh_status="not_started", is_blocking=True),
    ])
    line, stopped = source_issue_lines(report)
    assert "HDIS service unavailable" in line and "hdis.parquet" in line and root not in line
    assert "2 more sources" in stopped


def test_clean_reason_manual_held_historical_and_legacy_reports():
    report = pd.DataFrame([
        dict(source_id="zhvi", refresh_status="clean_endpoint_regression_or_truncation",
             clean_refresh_status="endpoint_regression_or_truncation_blocked", is_blocking="True",
             action_required="Inspect the new provider vintage and cleaner output.",
             clean_refresh_detail="earliest observation advanced from 2000-01-31 to 2000-03-31"),
        dict(source_id="cdc", refresh_status="manual_release_check_required", is_blocking=True,
             clean_refresh_status="retained_previous_not_refreshed", action_required="Closed historical edition.",
             detail="No acquisition or cleaning attempted; existing accepted products retained."),
        dict(source_id="hud", refresh_status="provider_release_review_required",
             action_required="HUDUSER_API_TOKEN unavailable."),
        dict(source_id="legacy", action_required="Check the release.", dataset_name=None),
    ])
    clean, manual, held, legacy = source_issue_lines(report)
    assert "2000-03-31" in clean and "Inspect the new" not in clean
    assert "Skipped" in manual and "Closed historical edition" in manual
    assert "HUDUSER_API_TOKEN unavailable" in held and "hud" in held
    assert "legacy" in legacy and "Check the release." in legacy and "None" not in legacy


def test_clean_failure_after_successful_download_and_legacy_generic_message():
    report = pd.DataFrame([
        dict(source_id="redfin", refresh_status="new_archive_acquired",
             clean_refresh_status="failed_retained_previous", action_required="Check the source report.",
             clean_refresh_detail="cleaning failed; previous accepted products retained: "
                                  "FileNotFoundError: Missing geography.parquet"),
        dict(source_id="archive", refresh_status="archive_missing_or_checksum_failed",
             action_required="Retry or inspect the provider.", detail="Checksum mismatch."),
    ])
    redfin, archive = source_issue_lines(report)
    assert "Missing geography.parquet" in redfin and "Check the source" not in redfin
    assert "Failed" in archive and "Checksum mismatch" in archive
