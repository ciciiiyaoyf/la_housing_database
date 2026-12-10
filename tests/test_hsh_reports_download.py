"""County archive discovery, immutable provenance, and fail-closed acquisition."""

import io
import json
from types import SimpleNamespace

import pandas as pd
import pytest
import requests
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from src.common.config import SourceConfig
from src.common.io import sha256_file
from src.ingestion import hsh_reports as hsh


def _source():
    return SourceConfig(source_id=hsh.SOURCE_ID, provider="Los Angeles County",
                        dataset_name="Quarterly reports", source_page_url=hsh.INDEX_URL,
                        download_url=hsh.INDEX_URL, native_frequency="mixed_reported_periods",
                        geography_levels=("county", "service_planning_area"), file_format="pdf",
                        raw_subdir="hsh_quarterly_reports")


def _html(body):
    return f"<!doctype html><html><body>{body}</body></html>".encode()


def _index(number, detail, pagination="", date="2024-05-01"):
    stamp = f'<time class="published" datetime="{date}T10:00:00-07:00">{date}</time>' if date else ""
    return _html(f'<article>{stamp}<a href="{detail}" rel="bookmark"><h5>Quarterly Report {number}</h5></a></article>{pagination}')


def _pdf():
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class Response:
    def __init__(self, url, body, status=200, content_type="text/html"):
        self.url, self.content, self.status_code = url, body, status
        self.headers = {"Content-Type": content_type}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code} for {self.url}")


def _fixtures(monkeypatch, *, broken=False, conflicting_date=False):
    detail1 = "https://homeless.lacounty.gov/quarterly-reports/old-first-report-slug/"
    detail2 = "https://homeless.lacounty.gov/quarterly-reports/report-two-different-slug/"
    page2 = hsh.INDEX_URL + "page/2/"
    pdf1 = "https://file.lacounty.gov/reports/one.pdf"
    pdf2 = "https://ceo.lacounty.gov/reports/two.pdf"
    route = {
        hsh.INDEX_URL: _index(2, detail2, f'<a class="next page-numbers" href="{page2}">Next</a>'),
        page2: _index(1, detail1, f'<a class="page-numbers" href="{hsh.INDEX_URL}">1</a>', date=""),
        detail1: _html(f'<a href="{pdf1}">Complete report</a><a href="{pdf1}#page=2">Same PDF</a>'),
        detail2: _html(f'<meta property="article:published_time" content="2024-05-{"02" if conflicting_date else "01"}T00:00:00-07:00"><a href="{pdf2}">Report</a>'),
        pdf1: _pdf(), pdf2: _pdf(),
    }
    calls = []
    def get(url, **kwargs):
        calls.append(url)
        assert kwargs["headers"]["User-Agent"]
        assert url in route, "Downloader guessed an endpoint absent from published links"
        status = 403 if broken and url == pdf2 else 200
        return Response(url, route[url], status, "application/pdf" if url.endswith(".pdf") else "text/html")
    monkeypatch.setattr(hsh.requests, "get", get)
    return route, calls, (detail1, detail2, pdf1, pdf2)


def test_complete_discovery_follows_pagination_and_real_slugs_preserving_dates(tmp_path, monkeypatch):
    _, calls, urls = _fixtures(monkeypatch, conflicting_date=True)
    result = hsh.download_hsh_reports(SimpleNamespace(root=tmp_path), _source())
    inventory = json.loads((tmp_path / "output/qa/hsh_quarterly_reports/inventory.json").read_text())
    assert result["artifact_role"] == "archive_inventory_json"
    assert result["report_count"] == 2 and result["pdf_count"] == 2
    assert inventory["status"] == "complete"
    assert len(inventory["index_pages"]) == 2
    assert inventory["reports"][0]["publication_date_status"] == "missing"
    assert inventory["reports"][1]["publication_date_status"] == "ambiguous"
    assert inventory["reports"][1]["publication_date_candidates"] == ["2024-05-01", "2024-05-02"]
    assert inventory["reports"][1]["source_publication_date"] is None
    assert calls.count(urls[2]) == 1
    manifest = pd.read_csv(tmp_path / "metadata/raw_file_manifest.csv")
    assert len(manifest) == 7  # Two indexes, two detail HTMLs, two PDFs, inventory.
    for row in manifest.to_dict("records"):
        assert sha256_file(tmp_path / row["relative_path"]) == row["checksum_sha256"]
    pdfs = manifest.loc[manifest["artifact_role"].eq("quarterly_report_pdf")]
    assert set(pdfs["original_filename"]) == {"one.pdf", "two.pdf"}
    assert pdfs["source_publication_date"].isna().all()
    assert pdfs["data_vintage_basis"].eq("retrieval_date_publication_unknown").all()


def test_verified_same_day_cache_and_force_preserve_archived_bytes(tmp_path, monkeypatch):
    _, calls, _ = _fixtures(monkeypatch)
    config = SimpleNamespace(root=tmp_path)
    hsh.download_hsh_reports(config, _source())
    before = {p: p.read_bytes() for p in (tmp_path / "data/raw/hsh_quarterly_reports").iterdir()}
    count = len(calls)
    hsh.download_hsh_reports(config, _source())
    assert len(calls) == count
    hsh.download_hsh_reports(config, _source(), force=True)
    assert len(calls) == count * 2
    for path, content in before.items():
        assert path.read_bytes() == content
    manifest = pd.read_csv(tmp_path / "metadata/raw_file_manifest.csv")
    assert manifest["relative_path"].is_unique
    assert len(manifest.loc[manifest["artifact_role"].eq("quarterly_report_pdf")]) == 4


def test_partial_failure_keeps_successes_and_is_retriable(tmp_path, monkeypatch):
    _fixtures(monkeypatch, broken=True)
    config = SimpleNamespace(root=tmp_path)
    with pytest.raises(ValueError, match="archive incomplete"):
        hsh.download_hsh_reports(config, _source())
    inventory = json.loads((tmp_path / "output/qa/hsh_quarterly_reports/inventory.json").read_text())
    assert inventory["status"] == "failed" and inventory["pdf_count"] == 1
    manifest = pd.read_csv(tmp_path / "metadata/raw_file_manifest.csv")
    assert len(manifest.loc[manifest["artifact_role"].eq("quarterly_report_pdf")]) == 1
    _, calls, urls = _fixtures(monkeypatch)
    hsh.download_hsh_reports(config, _source())
    assert calls == [urls[3]]  # All successful responses were verified and reused.
    assert json.loads((tmp_path / "output/qa/hsh_quarterly_reports/inventory.json").read_text())["status"] == "complete"


def test_index_failure_is_audited_without_claiming_success(tmp_path, monkeypatch):
    monkeypatch.setattr(hsh.requests, "get", lambda url, **kw: Response(url, b"Denied", 403))
    with pytest.raises(requests.HTTPError, match="403"):
        hsh.download_hsh_reports(SimpleNamespace(root=tmp_path), _source())
    inventory = json.loads((tmp_path / "output/qa/hsh_quarterly_reports/inventory.json").read_text())
    assert inventory["status"] == "failed" and inventory["pdf_count"] == 0
    assert not (tmp_path / "metadata/raw_file_manifest.csv").exists()


@pytest.mark.parametrize("body,content_type,match", [
    (b"<html>Access instruction</html>", "text/html", "non-PDF"),
    (b"%PDF-invalid", "application/pdf", ".*"),
])
def test_pdf_http_200_does_not_prove_valid_pdf(monkeypatch, body, content_type, match):
    monkeypatch.setattr(hsh.requests, "get", lambda url, **kw: Response(url, body, content_type=content_type))
    with pytest.raises(Exception, match=match):
        hsh._fetch("https://file.lacounty.gov/report.pdf", "quarterly_report_pdf")


def test_ambiguous_detail_pages_and_external_pdfs_fail_closed():
    body = _html('<article><a href="/a/">Quarterly Report 1</a><a href="/b/">Quarterly Report 1</a></article>')
    with pytest.raises(ValueError, match="Ambiguous"):
        hsh.parse_index(body, hsh.INDEX_URL)
    with pytest.raises(ValueError, match="non-County"):
        hsh.parse_report_page(_html('<a href="https://example.com/report.pdf">PDF</a>'), hsh.INDEX_URL)


def test_modified_date_is_not_publication_date():
    html = _html('<meta property="article:published_time" content="2024-01-01T00:00:00Z"><span itemprop="dateModified">2025-01-01T00:00:00Z</span><a href="https://file.lacounty.gov/x.pdf">PDF</a>')
    urls, dates = hsh.parse_report_page(html, hsh.INDEX_URL)
    assert dates == ["2024-01-01"]
    assert len(urls) == 1


def test_missing_report_pdf_does_not_count_as_complete(tmp_path, monkeypatch):
    route, _, urls = _fixtures(monkeypatch)
    route[urls[0]] = _html("No download published")
    with pytest.raises(ValueError, match="No published PDF"):
        hsh.download_hsh_reports(SimpleNamespace(root=tmp_path), _source())
    inventory = json.loads((tmp_path / "output/qa/hsh_quarterly_reports/inventory.json").read_text())
    assert inventory["reports"][0]["status"] == "failed"
    assert inventory["status"] == "failed"


def _title_pdf(path, number, pages):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    writer.pages[0][NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 20 50 Td (QUARTERLY REPORT NO. {number}) Tj ET".encode())
    writer.pages[0][NameObject("/Contents")] = stream
    writer.write(path)


@pytest.mark.parametrize("number,pages,title_number,http_status,anchor_role,allowed", [
    (20, 53, 20, 404, "image_only", True),
    (21, 54, 21, 404, "image_only", True),
    (20, 53, 19, 404, "image_only", False),
    (20, 1, 20, 404, "image_only", False),
    (19, 53, 19, 404, "image_only", False),
    (20, 53, 20, 403, "image_only", False),
    (20, 53, 20, 404, "text_link", False),
])
def test_only_verified_full_report_resolves_obsolete_cover(tmp_path, number, pages, title_number, http_status, anchor_role, allowed):
    path = tmp_path / "report.pdf"
    _title_pdf(path, title_number, pages)
    pdf = {"relative_path": "report.pdf", "checksum_sha256": sha256_file(path), "anchor_role": "text_link"}
    report = {"report_number": number, "pdfs": [pdf]}
    result = hsh._resolve_cover_failure(SimpleNamespace(root=tmp_path), report, {"http_status": http_status, "anchor_role": anchor_role})
    assert bool(result) is allowed
    if result:
        assert result["verified_report_number"] == number
        assert result["verified_full_report"] and result["checksum_verified"]
        assert result["verified_pdf_page_count"] == pages
        assert str(number) in result["report_title_evidence_text"]


def test_pdf_anchor_roles_distinguish_cover_and_text_links():
    html = _html('<a href="https://file.lacounty.gov/old.pdf"><img src="cover.png"></a><a href="https://file.lacounty.gov/new.pdf">Complete Report 20</a>')
    links = hsh._pdf_link_evidence(html, hsh.INDEX_URL)
    assert links["https://file.lacounty.gov/old.pdf"] == {"anchor_texts": [], "anchor_text": "", "anchor_contains_image": True, "anchor_role": "image_only"}
    assert links["https://file.lacounty.gov/new.pdf"]["anchor_text"] == "Complete Report 20"
