"""Refresh summaries must identify actionable sources without replaying tracebacks."""

import pandas as pd
import pytest

from src.common.refresh_summary import source_issue_lines
from src.system_refresh import _show_source_report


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


def _acs_failure(table, through="2024-12-31T00:00:00"):
    return dict(
        source_id=f"census_acs_5year_{table}", dataset_name=f"ACS table {table}",
        refresh_status="automatic_refresh_failed", clean_refresh_status="failed_retained_previous",
        detail=f"Set CENSUS_API_KEY and retry. Request URL: https://example.test/{table}?key=private",
        refreshed_clean_latest_observation=through,
    )


def test_report_counts_sources_before_grouping_and_shows_retained_dates(tmp_path, capsys):
    report = pd.DataFrame([
        dict(source_id="one", clean_refresh_status="verified_no_endpoint_regression"),
        dict(source_id="two", clean_refresh_status="new_clean_output_verified"),
        _acs_failure("b05002"), _acs_failure("b25032"),
        dict(source_id="bps", dataset_name="County permits", refresh_status="automatic_refresh_failed",
             clean_refresh_status="failed_retained_previous", detail="Missing published period.",
             prior_clean_latest_observation="2026-10-31", refreshed_clean_latest_observation="2026-06-30"),
        dict(source_id="cdc", refresh_status="manual_release_check_required",
             clean_refresh_status="retained_previous_not_refreshed", action_required="Manual release check.",
             refreshed_clean_latest_observation="2017-12-31"),
    ]).assign(attempted_at="2026-12-14T21:20:13+00:00")
    path = tmp_path / "metadata/source_refresh_status.csv"
    path.parent.mkdir()
    report.to_csv(path, index=False)
    before = path.read_bytes()
    assert _show_source_report(tmp_path) == 0
    out = capsys.readouterr().out
    assert "Previous refresh attempt 2026-12-14" in out and "No downloads" in out
    assert "2 of 6 verified | 3 retained after failure | 1 skipped and retained" in out
    assert "census_acs_5year_{b05002, b25032}" in out
    assert out.count("CENSUS_API_KEY") == out.count("Retained through 2024-12-31") == 1
    assert "Failed - bps (County permits) - Missing published period. | Retained through 2026-06-30" in out
    assert "Skipped - cdc - Manual release check. | Retained through 2017-12-31" in out
    assert "2026-10-31" not in out and "private" not in out and path.read_bytes() == before
    actions = source_issue_lines(report)
    assert len(actions) == 4 and "census_acs_5year_b05002" in actions[0] and "census_acs_5year_b25032" in actions[1]
    assert all("Retained through" not in action for action in actions)


def test_report_keeps_distinct_acs_dates_errors_and_outcomes_separate():
    rows = [
        _acs_failure("b05002"), _acs_failure("b07001", "2023-12-31"), _acs_failure("b25081", ""),
        {**_acs_failure("b25127"), "detail": "Missing table."},
        {**_acs_failure("b25077"), "clean_refresh_status": "accepted_data_unavailable"},
    ]
    lines = source_issue_lines(pd.DataFrame(rows), report_only=True)
    assert len(lines) == len(rows)
    assert all(row["source_id"] in line for row, line in zip(rows, lines, strict=True))
    assert "Retained through" not in lines[2] and "Retained through" not in lines[4]
    assert "Missing table." in lines[3] and "No readable accepted copy." in lines[4]


def test_old_bps_report_only_shows_errors_within_the_matching_attempt(tmp_path, capsys):
    from src.system_refresh import _show_source_report

    sid = "census_bps_county"
    path = tmp_path / "metadata/source_refresh_status.csv"
    path.parent.mkdir()
    pd.DataFrame([dict(
        source_id=sid, attempted_at="2026-12-14T21:20:13+00:00",
        refresh_status="automatic_refresh_failed", clean_refresh_status="failed_retained_previous",
        detail="Required published BPS periods could not be acquired for census_bps_county",
        latest_raw_path="raw/oct.txt", latest_checksum_sha256="a"*64,
        latest_retrieved_at="2026-12-14T21:29:18+00:00",
    )]).to_csv(path, index=False)
    coverage = tmp_path / "output/coverage/bps_archive_download.csv"
    coverage.parent.mkdir(parents=True)
    batch = pd.DataFrame([
        dict(archive_period="2026-05", retrieved_at="2026-12-13T21:25:00Z", download_status="failed"),
        dict(archive_period="2026-06", retrieved_at="2026-12-14T21:26:00Z", download_status="failed", http_status=503),
        dict(archive_period="2026-07", retrieved_at="2026-12-14T21:27:00Z", download_status="failed", detail="ReadTimeout: private"),
        dict(archive_period="2026-08", retrieved_at="2026-12-14T21:30:00Z", download_status="failed"),
        dict(archive_period="2026-10", retrieved_at="2026-12-14T21:29:18Z", download_status="downloaded",
             relative_path="raw/oct.txt", checksum_sha256="a"*64),
    ]).assign(source_id=sid)
    batch.to_csv(coverage, index=False)
    assert _show_source_report(tmp_path) == 0
    out = capsys.readouterr().out
    assert "2026-06 (HTTP 503), 2026-07 (ReadTimeout)" in out
    assert "2026-05" not in out and "2026-08" not in out and "private" not in out
    batch.assign(checksum_sha256="b"*64).to_csv(coverage, index=False)
    assert _show_source_report(tmp_path) == 0
    assert "Required published BPS periods could not be acquired" in capsys.readouterr().out
