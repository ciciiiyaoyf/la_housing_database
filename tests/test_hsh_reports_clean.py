"""Native PDF archive tests use explicit synthetic fixtures, not production data."""

import hashlib
import json
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from pypdf import PdfWriter

from src.cleaning.hsh_reports import (
    BBOX_COLUMNS, CELL_KEY, OUTPUT_FILENAMES, QR32_GEOGRAPHIES, QR32_HEADERS,
    SCHEMAS, SOURCE_ID, TEXT_ALIGNMENT_METHOD, TEXT_TABLE_SETTINGS,
    _find_native_tables, _native_table, _qr32_sample, _validate_frames, clean_hsh_reports,
)


class FakeTable:
    def __init__(self, matrix):
        self.matrix = matrix
        self.rows = [SimpleNamespace(cells=[None if value is None else (column * 50, row * 20, (column + 1) * 50, (row + 1) * 20)
                                           for column, value in enumerate(values)])
                     for row, values in enumerate(matrix)]
        self.bbox = (0, 0, len(matrix[0]) * 50, len(matrix) * 20)
        self.columns = [None] * len(matrix[0])

    def extract(self):
        return self.matrix


class FakePage:
    width, height = 300, 400

    def __init__(self, text="Source label 001\nCount 4,876\nN/A remains text", tables=None, images=None):
        self.text = text
        self.tables = [FakeTable([["Label", "Number"], ["001", "4,876"], [None, ""]])] if tables is None else tables
        self.images = [] if images is None else images
        self.closed = False

    def extract_text(self):
        return self.text

    def find_tables(self, settings):
        assert settings == {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
        return self.tables

    def close(self):
        self.closed = True

    def extract_words(self):
        return [{"text": token} for token in self.text.split()]


class FakePDF:
    def __init__(self, pages):
        self.pages = pages

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def _archive(tmp_path, *, number=1, filename="report1.pdf", pages=2):
    path = tmp_path / filename
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=300, height=400)
    with path.open("wb") as stream:
        writer.write(stream)
    payload = path.read_bytes()
    record = {
        "source_id": SOURCE_ID, "report_number": number,
        "checksum_sha256": hashlib.sha256(payload).hexdigest(), "byte_size": len(payload),
        "source_filename": path.name, "original_filename": filename,
        "download_url": f"https://file.lacounty.gov/test/{filename}",
        "source_report_page_url": f"https://homeless.lacounty.gov/quarterly-reports/quarterly-report-{number}/",
        "source_publication_date": "2025-09-16", "data_vintage": "2025-09-16",
        "data_vintage_basis": "publication_date", "retrieved_at": "2026-10-01T00:00:00+00:00",
        "source_report_title": f"Synthetic test report {number}",
    }
    return path, record


def _fake_reader(monkeypatch, pages=None):
    pages = [FakePage(), FakePage(text="", tables=[], images=[{"synthetic": True}])] if pages is None else pages
    monkeypatch.setattr("src.cleaning.hsh_reports.pdfplumber.open", lambda _: FakePDF(pages))
    return pages


def test_native_extract_preserves_every_page_empty_grid_cells_and_exact_tokens(tmp_path, monkeypatch):
    archive = _archive(tmp_path)
    pages = _fake_reader(monkeypatch)
    out = tmp_path / "interim" / "hsh"
    frames = clean_hsh_reports([archive], out)
    reports = frames["raw.hsh_quarterly_reports"]
    page_rows = frames["raw.hsh_quarterly_report_pages"]
    cells = frames["raw.hsh_quarterly_report_cells"]
    assert len(reports) == 1 and len(page_rows) == 2 and len(cells) == 6
    assert reports.iloc[0]["page_count"] == 2
    assert reports.iloc[0]["empty_text_page_count"] == 1
    assert reports.iloc[0]["image_page_count"] == 1
    assert page_rows.iloc[0]["source_text"] == pages[0].text
    assert page_rows.iloc[1]["source_text"] == ""
    assert page_rows.iloc[1]["text_status"] == "empty_text_image_present"
    assert page_rows["image_extraction_status"].eq("not_decoded").all()
    assert cells["source_text"].iloc[:4].tolist() == ["Label", "Number", "001", "4,876"]
    assert pd.isna(cells["source_text"].iloc[4]) and cells["source_text"].iloc[5] == ""
    assert cells["numeric_tokens_json"].tolist()[2:4] == ['["001"]', '["4,876"]']
    assert cells["is_empty"].sum() == 2
    assert cells["has_cell_geometry"].tolist() == [True, True, True, True, False, True]
    assert cells.iloc[4][BBOX_COLUMNS].isna().all()
    assert not set(["variable_id", "period_start", "geo_id"]) & set(cells.columns)
    assert all(page.closed for page in pages)
    assert all((out / filename).exists() for filename in OUTPUT_FILENAMES.values())
    qa = json.loads((out / "extraction_qa.json").read_text())
    assert (qa["pdf_count"], qa["page_count"], qa["table_count"], qa["cell_count"]) == (1, 2, 1, 6)
    assert qa["verified_sample_cell_count"] == 0
    assert set(frames) == set(SCHEMAS)
    assert all(list(frame.columns) == SCHEMAS[name] for name, frame in frames.items())


def test_native_extraction_supports_multiple_pdfs_per_report(tmp_path, monkeypatch):
    archives = [_archive(tmp_path, filename=name) for name in ("main.pdf", "appendix.pdf")]
    _fake_reader(monkeypatch)
    frames = clean_hsh_reports(archives, tmp_path / "out")
    assert len(frames["raw.hsh_quarterly_reports"]) == 2
    assert frames["raw.hsh_quarterly_reports"]["report_id"].nunique() == 2
    assert frames["raw.hsh_quarterly_reports"]["report_number"].nunique() == 1


def test_one_page_board_memo_without_ruled_tables_is_retained(tmp_path, monkeypatch):
    archive = _archive(tmp_path, filename="board_memo.pdf", pages=1)
    _fake_reader(monkeypatch, [FakePage(text="Complete board memo text", tables=[])])
    frames = clean_hsh_reports([archive], tmp_path / "out")
    assert frames["raw.hsh_quarterly_reports"].iloc[0]["page_count"] == 1
    assert frames["raw.hsh_quarterly_reports"].iloc[0]["table_count"] == 0
    assert frames["raw.hsh_quarterly_report_pages"].iloc[0]["source_text"] == "Complete board memo text"
    assert frames["raw.hsh_quarterly_report_tables"].empty
    assert frames["raw.hsh_quarterly_report_cells"].empty


def test_checksum_mismatch_stops_before_pdf_parse_and_preserves_output(tmp_path, monkeypatch):
    path, record = _archive(tmp_path)
    record["checksum_sha256"] = "0" * 64
    monkeypatch.setattr("src.cleaning.hsh_reports.PdfReader", lambda _: pytest.fail("must reject checksum before parsing"))
    out = tmp_path / "out"; out.mkdir()
    prior = out / "reports.parquet"; prior.write_bytes(b"unchanged prior product")
    with pytest.raises(ValueError, match="checksum mismatch"):
        clean_hsh_reports([(path, record)], out)
    assert prior.read_bytes() == b"unchanged prior product"


@pytest.mark.parametrize("condition", ["missing_pages", "manifest_pages", "duplicate", "empty_input"])
def test_incomplete_archives_fail_without_publishing(tmp_path, monkeypatch, condition):
    path, record = _archive(tmp_path)
    _fake_reader(monkeypatch, [FakePage()] if condition == "missing_pages" else None)
    if condition == "manifest_pages": record["pdf_page_count"] = 3
    archives = [] if condition == "empty_input" else [(path, record)] * (2 if condition == "duplicate" else 1)
    with pytest.raises(ValueError): clean_hsh_reports(archives, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def _sample_cells(page):
    program, headers = QR32_HEADERS[page]
    matrix = [["Synthetic exhibit", *([None] * len(headers))], [program, *headers]]
    for index, geography in enumerate(QR32_GEOGRAPHIES):
        values = [str(100 + index + column) for column in range(len(headers))]
        if page == 36:
            values[-1] = "N/A" if index == 9 else "36%"
        if index == 0: values[0] = "2,791" if page == 36 else "6,480"
        matrix.append([geography, *values])
    base = dict.fromkeys(SCHEMAS["raw.hsh_quarterly_reports"][:12], "synthetic")
    base.update(source_id=SOURCE_ID, report_id="synthetic_qr32", report_number=32)
    return _native_table(FakeTable(matrix), base, page, 1)[1]


def test_qr32_explicit_headers_period_people_percent_and_na():
    rows = []
    for page in (35, 36):
        rows.extend(_qr32_sample(page, "Selected performance data for Quarter 2 Fiscal Year 2024-25", _sample_cells(page)))
    frame = pd.DataFrame(rows)
    assert len(frame) == 110 and not frame.duplicated(CELL_KEY).any()
    assert set(frame["period_start"]) == {"2024-10-01"}
    assert set(frame["period_end"]) == {"2024-12-31"}
    assert set(frame["unit"]) == {"people", "percent"}
    assert frame.loc[frame["reported_value"].eq("36%"), "value"].eq(36).all()
    assert frame.loc[frame["reported_value"].eq("N/A"), "value"].isna().all()
    assert frame["value"].isna().sum() == 1
    assert frame["extraction_status"].eq("verified_layout_sample").all()
    assert "variable_id" not in frame


@pytest.mark.parametrize("change", ["period", "header", "geography", "value", "cell_missing"])
def test_qr32_refuses_changed_period_header_grid_or_numeric_unit(change):
    cells = _sample_cells(36)
    text = "for Quarter 2 Fiscal Year 2024-25"
    if change == "period": text = "for Quarter 3 Fiscal Year 2024-25"
    if change == "header": cells[7]["source_text"] = "Different metric"
    if change == "geography": cells[12]["source_text"] = "Postal ZIP 90001"
    if change == "value": cells[17]["source_text"] = "36"
    if change == "cell_missing": cells.pop(17)
    with pytest.raises(ValueError, match="QR32"):
        _qr32_sample(36, text, cells)


def test_validation_detects_missing_page_and_missing_empty_cell(tmp_path, monkeypatch):
    _fake_reader(monkeypatch)
    frames = clean_hsh_reports([_archive(tmp_path)], tmp_path / "out")
    missing_page = {name: frame.copy() for name, frame in frames.items()}
    missing_page["raw.hsh_quarterly_report_pages"] = missing_page["raw.hsh_quarterly_report_pages"].iloc[:1]
    with pytest.raises(ValueError, match="page extraction is incomplete"):
        _validate_frames(missing_page)
    missing_cell = {name: frame.copy() for name, frame in frames.items()}
    missing_cell["raw.hsh_quarterly_report_cells"] = missing_cell["raw.hsh_quarterly_report_cells"].iloc[:-1]
    with pytest.raises(ValueError, match="counts disagree"):
        _validate_frames(missing_cell)


def test_output_staging_failure_does_not_replace_prior_products(tmp_path, monkeypatch):
    _fake_reader(monkeypatch)
    out = tmp_path / "out"; out.mkdir()
    sentinel = out / "reports.parquet"; sentinel.write_bytes(b"prior products")
    real_write = pd.DataFrame.to_parquet
    def failing_write(self, path, **kwargs):
        if Path(path).name == "pages.parquet": raise OSError("simulated output failure")
        return real_write(self, path, **kwargs)
    monkeypatch.setattr(pd.DataFrame, "to_parquet", failing_write)
    with pytest.raises(OSError, match="simulated output failure"):
        clean_hsh_reports([_archive(tmp_path)], out)
    assert sentinel.read_bytes() == b"prior products"
    assert not list(tmp_path.glob(".hsh-stage-*"))


def test_idempotent_native_output_content(tmp_path, monkeypatch):
    archive = _archive(tmp_path)
    _fake_reader(monkeypatch)
    out = tmp_path / "out"
    first = clean_hsh_reports([archive], out)
    before = {filename: hashlib.sha256((out / filename).read_bytes()).hexdigest() for filename in OUTPUT_FILENAMES.values()}
    second = clean_hsh_reports([archive], out)
    after = {filename: hashlib.sha256((out / filename).read_bytes()).hexdigest() for filename in OUTPUT_FILENAMES.values()}
    assert before == after
    for name in first: pd.testing.assert_frame_equal(first[name], second[name])


def test_output_directory_promotion_failure_restores_prior_products(tmp_path, monkeypatch):
    _fake_reader(monkeypatch)
    out = tmp_path / "out"; out.mkdir()
    sentinel = out / "reports.parquet"; sentinel.write_bytes(b"prior products")
    import os
    original_replace = os.replace
    def fail_promotion(source, destination):
        if Path(source).name.startswith(".hsh-stage-") and Path(destination) == out.resolve():
            raise PermissionError("simulated destination lock")
        return original_replace(source, destination)
    monkeypatch.setattr("src.cleaning.hsh_reports.os.replace", fail_promotion)
    with pytest.raises(PermissionError, match="destination lock"):
        clean_hsh_reports([_archive(tmp_path)], out)
    assert sentinel.read_bytes() == b"prior products"
    assert not list(tmp_path.glob(".hsh-previous-*"))


def test_actual_archived_qr32_two_page_layout_if_available():
    """Optional real-source layout check reads the local PDF; no network or outputs."""
    candidates = sorted(Path("output/qa/quarterly_pdf_extraction").glob("QR32_*.pdf"))
    if not candidates: pytest.skip("Optional previously inspected QR32 PDF absent")
    import pdfplumber
    observations = []
    base = dict.fromkeys(SCHEMAS["raw.hsh_quarterly_reports"][:12], "local_validation")
    base.update(report_id="local_qr32", report_number=32)
    with pdfplumber.open(candidates[0]) as pdf:
        for page_number in (35, 36):
            page = pdf.pages[page_number - 1]
            cells = []
            for table_number, table in enumerate(page.find_tables({"vertical_strategy": "lines", "horizontal_strategy": "lines"}), 1):
                cells.extend(_native_table(table, base, page_number, table_number)[1])
            observations.extend(_qr32_sample(page_number, page.extract_text(), cells))
    assert len(observations) == 110
    assert sum(item["reported_value"] == "N/A" for item in observations) == 1


def test_text_alignment_fallback_is_distinct_and_preserves_unreviewed_cells(tmp_path, monkeypatch):
    class AlignedPage(FakePage):
        def find_tables(self, settings):
            if settings == TEXT_TABLE_SETTINGS:
                return [FakeTable([["Metric", "Number"], ["Clients", "001"], ["Other", "N/A"]])]
            return []
    page = AlignedPage(text=" ".join(["source"] * 25), tables=[])
    _fake_reader(monkeypatch, [page])
    archive = _archive(tmp_path, pages=1)
    frames = clean_hsh_reports([archive], tmp_path / "out")
    cells = frames["raw.hsh_quarterly_report_cells"]
    assert len(cells) == 6
    assert cells["extraction_method"].eq(TEXT_ALIGNMENT_METHOD).all()
    assert cells["extraction_status"].eq("machine_extracted_unreviewed").all()
    assert cells["source_text"].tolist() == ["Metric", "Number", "Clients", "001", "Other", "N/A"]
    qa = json.loads((tmp_path / "out" / "extraction_qa.json").read_text())
    assert qa["text_alignment_table_count"] == 1 and qa["ruled_table_count"] == 0


def test_text_alignment_fallback_rejects_one_column_prose():
    class ProsePage(FakePage):
        def find_tables(self, settings):
            return [FakeTable([["A"], ["B"], ["C"]])] if settings == TEXT_TABLE_SETTINGS else []
    tables, method = _find_native_tables(ProsePage(text="word " * 25))
    assert not tables and method == TEXT_ALIGNMENT_METHOD


def test_parallel_worker_error_keeps_prior_output_and_bounds_workers(tmp_path, monkeypatch):
    archives = [_archive(tmp_path, number=n, filename=f"r{n}.pdf", pages=1) for n in range(1, 5)]
    submitted = []
    class FakeExecutor:
        def __init__(self, max_workers): assert max_workers == 3
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def submit(self, function, path, record):
            future = Future()
            future.set_exception(ValueError("controlled worker extraction failure"))
            submitted.append(future)
            return future
    monkeypatch.setattr("src.cleaning.hsh_reports.ProcessPoolExecutor", FakeExecutor)
    out = tmp_path / "out"; out.mkdir()
    sentinel = out / "reports.parquet"; sentinel.write_bytes(b"prior")
    with pytest.raises(ValueError, match="worker extraction failure"):
        clean_hsh_reports(archives, out)
    assert len(submitted) == 4 and sentinel.read_bytes() == b"prior"


def test_parallel_completion_order_does_not_change_published_rows(tmp_path, monkeypatch):
    archives = [_archive(tmp_path, number=n, filename=f"r{n}.pdf", pages=1) for n in (4, 1, 3, 2)]
    _fake_reader(monkeypatch, [FakePage()])
    class ImmediateExecutor:
        def __init__(self, max_workers): assert max_workers == 3
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def submit(self, function, path, record):
            future = Future()
            future.set_result(function(path, record))
            return future
    monkeypatch.setattr("src.cleaning.hsh_reports.ProcessPoolExecutor", ImmediateExecutor)
    monkeypatch.setattr("src.cleaning.hsh_reports.as_completed", lambda futures: reversed(list(futures)))
    out = tmp_path / "out"
    first = clean_hsh_reports(archives, out)
    second = clean_hsh_reports(list(reversed(archives)), out)
    assert first["raw.hsh_quarterly_reports"]["report_number"].tolist() == [1, 2, 3, 4]
    for name in first: pd.testing.assert_frame_equal(first[name], second[name])
