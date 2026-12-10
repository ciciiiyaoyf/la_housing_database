"""Synthetic protocol fixtures; no provider PDF or real observations are embedded."""

from dataclasses import replace
from types import SimpleNamespace

import pandas as pd
import pytest

from src.cleaning import lahsa as cleaner
from src.cleaning.common import OBSERVATION_COLUMNS
from src.common.config import SourceConfig
from src.common.io import sha256_file
from src.ingestion import lahsa as ingestion


SYNTHETIC_TEXT = """Population Total Sheltered Unsheltered Precision Scale
All Persons 30 10 20 ± 2 VP 100%
2026 Greater Los Angeles Homeless Count
Los Angeles Continuum of Care
The Los Angeles Continuum of Care covers all of LA County except Pasadena, Glendale, and Long Beach.
The population was observed on a single night in Jan 2026.
Data as of 4/30/2026
PDF created 7/17/2026
"""
SYNTHETIC_PDF = b"%PDF-1.5\nSynthetic test bytes, not an actual provider PDF.\n%%EOF"


def _source():
    return SourceConfig(
        source_id=cleaner.SOURCE_ID, provider=cleaner.PROVIDER,
        dataset_name="Synthetic LAHSA test source",
        source_page_url=ingestion.SOURCE_PAGE_URL,
        download_url=ingestion.PDF_URL,
        native_frequency="annual_point_in_time",
        geography_levels=("continuum_of_care",), file_format="pdf", raw_subdir="lahsa",
    )


def _mock_public_session(monkeypatch, *, payload=SYNTHETIC_PDF, content_type="application/pdf", page_text=None):
    requests = []

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def get(self, url, **kwargs):
            requests.append((url, kwargs))
            if url == ingestion.SOURCE_PAGE_URL:
                return SimpleNamespace(
                    status_code=200,
                    text=page_text if page_text is not None else ingestion.PDF_URL,
                )
            assert url == ingestion.PDF_URL
            assert kwargs["headers"]["Referer"] == ingestion.SOURCE_PAGE_URL
            return SimpleNamespace(
                status_code=200, content=payload,
                headers={
                    "Content-Type": content_type,
                    "Content-Disposition": f"inline; filename={ingestion.SOURCE_FILENAME}",
                },
            )

    monkeypatch.setattr(ingestion.requests, "Session", Session)
    monkeypatch.setattr(cleaner, "extract_pdf_text", lambda _: SYNTHETIC_TEXT)
    return requests


def test_parse_complete_native_coc_and_source_dates():
    summary = cleaner.parse_lahsa_text(SYNTHETIC_TEXT)
    assert (summary.total, summary.sheltered, summary.unsheltered) == (30, 10, 20)
    assert summary.year == 2026
    assert summary.data_as_of == "2026-04-30"
    assert summary.pdf_created == "2026-07-17"


@pytest.mark.parametrize("old,new", [
    ("All Persons 30 10 20", "All Persons 31 10 20"),
    ("All Persons 30 10 20", "All Persons 30 -10 40"),
    ("All Persons 30 10 20", "All Persons 30 10.0 20"),
    ("All Persons 30 10 20", "All Persons 3,0 10 20"),
    ("All Persons 30 10 20", "All Persons 30  20"),
    ("Population Total Sheltered Unsheltered", "Population Sheltered Unsheltered Total"),
    ("Los Angeles Continuum of Care\n", "Los Angeles County\n"),
    ("except Pasadena, Glendale, and Long Beach.", "including every city."),
    ("2026 Greater", "2025 Greater"),
    ("night in Jan 2026.", "night in Jan 2025."),
    ("4/30/2026", "9/19/2025"),
    ("4/30/2026", "4/31/2026"),
    ("7/17/2026", "4/1/2026"),
])
def test_rejects_wrong_or_ambiguous_population_period_and_counts(old, new):
    with pytest.raises(ValueError):
        cleaner.parse_lahsa_text(SYNTHETIC_TEXT.replace(old, new))


@pytest.mark.parametrize("extra", [
    "All Persons 30 10 20 ± 2 VP 100%\n",
    "Data as of 5/1/2026\n",
    "PDF created 7/18/2026\n",
    "Counted on a single night in Jan 2025.\n",
])
def test_rejects_duplicate_count_row_or_conflicting_dates(extra):
    with pytest.raises(ValueError):
        cleaner.parse_lahsa_text(SYNTHETIC_TEXT + extra)


def test_http_success_text_is_not_a_pdf():
    with pytest.raises(ValueError, match="not a PDF"):
        cleaner.read_lahsa_summary(b"Direct URL access is not allowed")


def test_download_archives_exact_bytes_and_preserves_provider_provenance(tmp_path, monkeypatch):
    calls = _mock_public_session(monkeypatch)
    config = SimpleNamespace(root=tmp_path, pipeline={})
    record = ingestion.download_lahsa(config, _source())
    raw = tmp_path / record["relative_path"]
    assert raw.read_bytes() == SYNTHETIC_PDF
    assert record["checksum_sha256"] == sha256_file(raw)
    assert record["source_filename"] == ingestion.SOURCE_FILENAME
    assert record["stored_filename"] == raw.name
    assert record["provider_last_updated"] == record["data_vintage"] == "2026-07-17"
    assert record["source_data_as_of"] == "2026-04-30"
    assert record["source_observation_period"] == "2026-01"
    assert record["native_geography"] == "COC_CA-600"
    assert record["ingestion_status"] == "downloaded"
    assert [url for url, _ in calls] == [ingestion.SOURCE_PAGE_URL, ingestion.PDF_URL]
    manifest = pd.read_csv(tmp_path / "metadata/raw_file_manifest.csv")
    assert len(manifest) == 1
    assert manifest.iloc[0]["checksum_sha256"] == record["checksum_sha256"]


def test_cached_and_forced_retrieval_never_replace_raw_vintage(tmp_path, monkeypatch):
    calls = _mock_public_session(monkeypatch)
    config = SimpleNamespace(root=tmp_path, pipeline={})
    first = ingestion.download_lahsa(config, _source())
    first_raw = tmp_path / first["relative_path"]
    cached = ingestion.download_lahsa(config, _source())
    assert cached["download_status"] == "reused_today"
    assert len(calls) == 2
    second = ingestion.download_lahsa(config, _source(), force=True)
    assert second["relative_path"] != first["relative_path"]
    assert first_raw.read_bytes() == SYNTHETIC_PDF
    assert len(list((tmp_path / "data/raw/lahsa").glob("*.pdf"))) == 2
    assert len(pd.read_csv(tmp_path / "metadata/raw_file_manifest.csv")) == 2


@pytest.mark.parametrize("kind", ["http200_text", "wrong_magic", "unpublished_url", "wrong_counts"])
def test_invalid_download_creates_no_success_manifest_or_archive(tmp_path, monkeypatch, kind):
    _mock_public_session(
        monkeypatch,
        payload=b"not a PDF" if kind == "wrong_magic" else SYNTHETIC_PDF,
        content_type="text/plain" if kind == "http200_text" else "application/pdf",
        page_text="No file published" if kind == "unpublished_url" else None,
    )
    if kind == "wrong_counts":
        monkeypatch.setattr(cleaner, "extract_pdf_text", lambda _: SYNTHETIC_TEXT.replace("30 10 20", "99 10 20"))
    with pytest.raises(ValueError):
        ingestion.download_lahsa(SimpleNamespace(root=tmp_path, pipeline={}), _source())
    assert not (tmp_path / "metadata/raw_file_manifest.csv").exists()
    assert not list((tmp_path / "data/raw").rglob("*.pdf"))


def test_different_product_configuration_is_rejected(tmp_path):
    source = replace(_source(), download_url="https://www.lahsa.org/unverified.pdf")
    with pytest.raises(ValueError, match="configured URLs"):
        ingestion.download_lahsa(SimpleNamespace(root=tmp_path, pipeline={}), source)


def test_clean_preserves_three_existing_ids_native_geography_and_january_period(tmp_path, monkeypatch):
    _mock_public_session(monkeypatch)
    record = ingestion.download_lahsa(SimpleNamespace(root=tmp_path, pipeline={}), _source())
    raw = tmp_path / record["relative_path"]
    result = cleaner.clean_lahsa(raw, record, tmp_path / "clean.parquet")
    assert list(result.columns) == OBSERVATION_COLUMNS
    assert result.set_index("variable_id")["value"].to_dict() == {
        "hud_pit_overall_homeless_annual": 30,
        "hud_pit_sheltered_homeless_annual": 10,
        "hud_pit_unsheltered_homeless_annual": 20,
    }
    assert set(result.geo_id) == {"COC_CA-600"}
    assert set(result.state_fips) == {"06"}
    assert result.county_fips.isna().all()
    assert result.source_observation_date.isna().all()
    assert result.observation_date.eq(pd.Timestamp("2026-12-31")).all()
    assert result.period_start.eq(pd.Timestamp("2026-01-01")).all()
    assert result.period_end.eq(pd.Timestamp("2026-01-31")).all()
    assert result.reported_value.eq(result.value).all()
    assert result.checksum_sha256.eq(record["checksum_sha256"]).all()
    assert result.source_filename.eq(ingestion.SOURCE_FILENAME).all()
    assert result.source_vintage.eq("2026-07-17").all()
    assert result.quality_flag.str.contains("dec31_is_annual_index").all()
    assert not result.is_imputed.any()
    assert not result.is_interpolated.any()
    assert raw.read_bytes() == SYNTHETIC_PDF


@pytest.mark.parametrize("field,value", [
    ("source_id", "other_source"),
    ("checksum_sha256", "incorrect"),
    ("data_vintage", "2025-09-19"),
    ("source_data_as_of", "2025-09-19"),
])
def test_clean_rejects_provenance_mismatch(tmp_path, monkeypatch, field, value):
    _mock_public_session(monkeypatch)
    record = ingestion.download_lahsa(SimpleNamespace(root=tmp_path, pipeline={}), _source())
    raw = tmp_path / record["relative_path"]
    record[field] = value
    output = tmp_path / "clean.parquet"
    with pytest.raises(ValueError):
        cleaner.clean_lahsa(raw, record, output)
    assert not output.exists()
