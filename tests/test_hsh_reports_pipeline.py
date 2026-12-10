from __future__ import annotations

import pandas as pd
import pytest

from src.cleaning import runner
from src.common.config import ProjectConfig, SourceConfig
from src.database.hsh_reports import SOURCE_ID
from src.harmonization.build import _read_clean_files
from src.ingestion.refresh import _clean_signature
from src.reporting.catalog import _catalog_frame, _data_catalog, _source_stats


def _config(root):
    source = SourceConfig(
        source_id=SOURCE_ID, provider="Fixture county provider", dataset_name="Fixture reports",
        source_page_url="https://example.gov/reports", download_url="https://example.gov/reports",
        native_frequency="mixed_reported_periods", geography_levels=("provider_native",),
        file_format="pdf", key_variables=(), destination_clean_table="raw.hsh_quarterly_flows",
        destination_analytical_table="",
    )
    return ProjectConfig(root=root, verified_at="2026-10-01", sources=(source,), pipeline={"database_path": "database/housing.duckdb"},
                         variables=(), geographies=(), crosswalk_version="fixture")


def _archive(root, *, filename, url, retrieved, report_number=32, role="quarterly_report_pdf"):
    path = root / "data/raw/hsh_reports" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\nFixture only")
    return {
        "source_id": SOURCE_ID, "report_number": report_number, "artifact_role": role,
        "download_url": url, "relative_path": path.relative_to(root).as_posix(),
        "source_filename": path.name, "original_filename": path.name,
        "retrieved_at": retrieved, "data_vintage": retrieved[:10],
        "checksum_sha256": "a" * 64,
    }


def _manifest(root, rows):
    path = root / "metadata/raw_file_manifest.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(path, index=False)


def test_hsh_archive_selection_preserves_multiple_pdfs_and_latest_per_link(tmp_path):
    config = _config(tmp_path)
    first = _archive(tmp_path, filename="old.pdf", url="https://example.gov/report32.pdf", retrieved="2026-09-30T12:00:00Z")
    latest = _archive(tmp_path, filename="latest.pdf", url=first["download_url"], retrieved="2026-10-01T12:00:00Z")
    attachment = _archive(tmp_path, filename="attachment.pdf", url="https://example.gov/report32-exhibit.pdf", retrieved="2026-09-30T13:00:00Z")
    html = _archive(tmp_path, filename="index.html", url="https://example.gov/reports", retrieved="2026-10-01T13:00:00Z", role="index_html")
    _manifest(tmp_path, [first, latest, attachment, html])
    selected = runner._hsh_archive_files(config)
    assert {path.name for path, _ in selected} == {"latest.pdf", "attachment.pdf"}
    previous = runner._hsh_archive_files(config, vintage="2026-09-30")
    assert {path.name for path, _ in previous} == {"old.pdf", "attachment.pdf"}


def test_hsh_archive_selection_fails_for_missing_selected_pdf(tmp_path):
    config = _config(tmp_path)
    row = _archive(tmp_path, filename="missing.pdf", url="https://example.gov/report32.pdf", retrieved="2026-10-01T12:00:00Z")
    _manifest(tmp_path, [row])
    (tmp_path / row["relative_path"]).unlink()
    with pytest.raises(FileNotFoundError, match="report PDF is missing"):
        runner._hsh_archive_files(config)


def test_hsh_clean_dispatch_logs_only_selected_flows_without_returning_fact_frames(tmp_path, monkeypatch):
    config = _config(tmp_path)
    row = _archive(tmp_path, filename="report32.pdf", url="https://example.gov/report32.pdf", retrieved="2026-10-01T12:00:00Z")
    _manifest(tmp_path, [row])
    native = {
        "raw.hsh_quarterly_reports": pd.DataFrame({"report_number": [32]}),
        "raw.hsh_quarterly_report_pages": pd.DataFrame({"source_text": ["Original page"]}),
        "raw.hsh_quarterly_report_tables": pd.DataFrame({"table_number": [1, 2]}),
        "raw.hsh_quarterly_report_cells": pd.DataFrame({"source_text": ["10", "N/A", "Source heading"]}),
        "raw.hsh_qr32_verified_metrics": pd.DataFrame({"reported_value": ["10"]}),
    }
    filenames = ["reports", "pages", "tables", "cells", "qr32_verified_sample"]

    def extract(archives, output_dir):
        assert len(archives) == 1
        assert archives[0][1]["source_filename"] == "report32.pdf"
        assert output_dir == tmp_path / "data/interim/hsh_quarterly_reports"
        output_dir.mkdir(parents=True)
        for (table, frame), filename in zip(native.items(), filenames, strict=True):
            frame.to_parquet(output_dir / f"{filename}.parquet", index=False)
        return native

    monkeypatch.setattr(runner, "clean_hsh_reports", extract)
    def select(cache_dir, output_path):
        assert cache_dir == tmp_path / "data/interim/hsh_quarterly_reports"
        assert (cache_dir / "cells.parquet").is_file()
        selected = pd.DataFrame({"selection_category": ["interim_housing_entries"], "reported_value": ["10"]})
        selected.to_parquet(output_path, index=False)
        return selected
    monkeypatch.setattr(runner, "clean_hsh_selected_flows", select)
    cleaned, logs = runner.clean_sources(config, source_filter=SOURCE_ID, strict=True)
    assert cleaned == []
    assert len(logs) == 1
    assert logs[0]["output_rows"] == 1
    assert logs[0]["code_module"] == "src.cleaning.hsh_selected_flows"
    assert logs[0]["output_file"].endswith("selected_flows.parquet")
    assert all("no canonical fact rows" in record["description"] for record in logs)
    log = pd.read_csv(tmp_path / "metadata/transformation_log.csv")
    assert set(log["source_id"]) == {SOURCE_ID}
    assert log["checksum_sha256"].eq("a" * 64).all()
    assert not (tmp_path / f"data/clean/{SOURCE_ID}.parquet").exists()
    assert _read_clean_files(config).empty


def test_hsh_catalog_counts_selected_flows_without_analytical_ids_or_inferred_periods(tmp_path):
    config = _config(tmp_path)
    native = tmp_path / "data/interim/hsh_quarterly_reports"
    native.mkdir(parents=True)
    pd.DataFrame({"reported_value": ["10", "N/A"]}).to_parquet(native / "selected_flows.parquet", index=False)
    source = config.sources[0]
    stats = _source_stats(config, source)
    assert stats["row_count"] == 2
    assert stats["start_date"] is None and stats["end_date"] is None
    assert "selected" in stats["missingness_summary"]
    for catalog in (_data_catalog(config, pd.DataFrame()), _catalog_frame(config)):
        row = catalog.loc[catalog["source_id"].eq(SOURCE_ID)].iloc[0]
        assert row["row_count"] == 2
        assert row["variable_ids"] == ""
        assert row["observed_constructed_proxy_or_scenario"] == "selected_source_native_flows"
        assert row["destination_analytical_table"] == ""
        assert row["destination_clean_table"] == "raw.hsh_quarterly_flows"
        assert pd.isna(row["start_date"]) or row["start_date"] == ""
        assert pd.isna(row["end_date"]) or row["end_date"] == ""


def test_hsh_refresh_signature_counts_selected_flows_without_using_publication_dates(tmp_path):
    native = tmp_path / "data/interim/hsh_quarterly_reports"
    native.mkdir(parents=True)
    pd.DataFrame({"report_number": [31, 32], "source_publication_date": ["2025-01-01", "2025-07-01"]}).to_parquet(native / "selected_flows.parquet", index=False)
    signature = _clean_signature(tmp_path, SOURCE_ID)
    assert signature["exists"] and signature["row_count"] == 2
    assert signature["first_observation"] == signature["latest_observation"] == ""
    assert signature["path"] == "data/interim/hsh_quarterly_reports/selected_flows.parquet"
    assert signature["error"] == ""
