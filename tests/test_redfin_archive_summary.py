"""Archive coverage reductions remain exact when national files are streamed."""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from src.validation import qa


def _small_chunks(monkeypatch):
    read_csv = pd.read_csv
    requests = []

    def read(*args, **kwargs):
        requests.append(kwargs.copy())
        if "chunksize" in kwargs:
            kwargs["chunksize"] = 2
        return read_csv(*args, **kwargs)

    monkeypatch.setattr(qa.pd, "read_csv", read)
    return requests


@pytest.mark.parametrize("county", [False, True])
def test_streamed_archive_dates_count_all_geographies_and_property_types(tmp_path, monkeypatch, county):
    # Synthetic fixture deliberately places extrema and invalid tokens across
    # chunks. Geographic/property fields must not narrow this raw-only report.
    rows = pd.DataFrame({
        "PERIOD BEGIN": [None, None, "2026-01-01", "2026-03-01", "2026-02-01", "not-a-date", "2025-12-01"],
        "Period End": ["2026-01-31", "2026-03-31", "bad", "2026-04-30", "2026-02-28", None, "2025-12-31"],
        "LAST_UPDATED": ["2026-04-01", None, "2026-04-03", "invalid", "2026-04-02", "2026-04-09", None],
        "COUNTY FIPS": ["06037", "06059", "36061", "06037", "00123", "06059", "06037"],
        "PROPERTY TYPE": ["All Residential", "Condo", "Single Family", "All Residential", "Townhouse", "Condo", "All Residential"],
    })
    name = "county.tsv.gz" if county else "zip.csv"
    rows.to_csv(tmp_path / name, index=False, sep="\t" if county else ",", compression="gzip" if county else None)
    requests = _small_chunks(monkeypatch)
    actual = qa._redfin_archive_summary(SimpleNamespace(root=tmp_path), pd.Series({
        "relative_path": name,
        "source_id": "redfin_county_monthly" if county else "redfin_zip_monthly",
    }))
    assert actual == {
        "row_count": 7,
        "note": None,
        "first_period_begin": "2025-12-01",
        "latest_period_begin": "2026-03-01",
        "first_period_end": "2025-12-31",
        "latest_period_end": "2026-04-30",
        "provider_last_updated": "2026-04-09",
    }
    assert requests[1]["chunksize"] == 100_000
    assert requests[1]["usecols"] == ["PERIOD BEGIN", "Period End", "LAST_UPDATED"]
    if county:
        assert requests[1]["compression"] == "gzip"
        assert requests[1]["sep"] == "\t"


def test_streaming_preserves_full_column_date_format_inference(tmp_path, monkeypatch):
    values = [None, "2026-01-01", "12/31/2030", "2026-02-01", "01/01/1900", "invalid"]
    pd.DataFrame({"period_begin": values}).to_csv(tmp_path / "mixed.csv", index=False)
    # Compare the legacy whole-column result: later differently formatted
    # dates are coerced rather than gaining acceptance at a chunk boundary.
    whole = pd.to_datetime(pd.Series(values), errors="coerce")
    _small_chunks(monkeypatch)
    actual = qa._redfin_archive_summary(SimpleNamespace(root=tmp_path), pd.Series({"relative_path": "mixed.csv"}))
    assert actual["row_count"] == len(values)
    assert actual["first_period_begin"] == whole.min().date().isoformat()
    assert actual["latest_period_begin"] == whole.max().date().isoformat()
    assert actual["first_period_end"] is None
    assert actual["provider_last_updated"] is None


@pytest.mark.parametrize("content,count", [("place,value\n00501,3\n06037,4\n", 2), ("period_begin,period_end\n", 0)])
def test_archive_without_dates_or_rows_retains_report_shape(tmp_path, monkeypatch, content, count):
    (tmp_path / "archive.csv").write_text(content, encoding="utf-8")
    _small_chunks(monkeypatch)
    result = qa._redfin_archive_summary(SimpleNamespace(root=tmp_path), pd.Series({"relative_path": "archive.csv"}))
    assert result["row_count"] == count
    assert result["note"] is None
    assert all(result[key] is None for key in ("first_period_begin", "latest_period_begin", "first_period_end", "latest_period_end", "provider_last_updated"))


def test_corrupt_stream_does_not_return_partial_success(tmp_path, monkeypatch):
    path = tmp_path / "broken.csv"
    path.write_text('period_begin\n2026-01-01\n2026-02-01\n"unterminated\n', encoding="utf-8")
    _small_chunks(monkeypatch)
    result = qa._redfin_archive_summary(SimpleNamespace(root=tmp_path), pd.Series({"relative_path": path.name}))
    assert "row_count" not in result
    assert result["note"].startswith("ParserError:")


def test_county_invalid_gzip_retains_error_note(tmp_path):
    path = tmp_path / "not-gzip.tsv.gz"
    path.write_bytes(b"PERIOD_BEGIN\tPERIOD_END\n")
    result = qa._redfin_archive_summary(SimpleNamespace(root=tmp_path), pd.Series({"relative_path": path.name, "source_id": "redfin_county_monthly"}))
    assert set(result) == {"note"}
    assert "BadGzipFile" in result["note"]


def test_missing_archive_retains_error_note(tmp_path):
    result = qa._redfin_archive_summary(SimpleNamespace(root=tmp_path), pd.Series({"relative_path": "absent.csv"}))
    assert set(result) == {"note"}
    assert result["note"].startswith("Archived file not found:")
