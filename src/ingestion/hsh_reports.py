"""Discover and immutably archive the County's published quarterly-report PDFs.

Only links actually present on official index/detail pages are followed.  Report
publication dates describe the publication, never the observation period.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin, urlparse

import pandas as pd
import requests
from pypdf import PdfReader

from src.common.config import ProjectConfig, SourceConfig
from src.common.io import append_csv, atomic_json, sha256_file

SOURCE_ID = "hsh_county_quarterly_reports"
INDEX_URL = "https://homeless.lacounty.gov/quarterly-reports/"
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
}
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


@dataclass
class _Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    parent: _Node | None = None
    children: list = field(default_factory=list)

    def text(self) -> str:
        return " ".join(child.text() if isinstance(child, _Node) else child for child in self.children).strip()

    def nodes(self):
        yield self
        for child in self.children:
            if isinstance(child, _Node):
                yield from child.nodes()


class _HTML(HTMLParser):
    def __init__(self, content: bytes):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root")
        self.current = self.root
        self.feed(content.decode("utf-8-sig"))

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, dict(attrs), self.current)
        self.current.children.append(node)
        if tag not in VOID_TAGS:
            self.current = node

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        node = self.current
        while node.parent is not None:
            if node.tag == tag:
                self.current = node.parent
                break
            node = node.parent

    def handle_data(self, data):
        self.current.children.append(data)


def _official(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and (
        parsed.hostname == "lacounty.gov" or parsed.hostname.endswith(".lacounty.gov")
    )


def _url(base: str, href: str) -> str:
    return urldefrag(urljoin(base, href))[0]


def _dates(node: _Node) -> list[str]:
    """Collect published dates only; never mistake dateModified for publication."""
    values = []
    for child in node.nodes():
        attrs = child.attrs
        if attrs.get("itemprop") == "datePublished" or (
            child.tag == "time" and "published" in attrs.get("class", "").split()
        ) or attrs.get("property") == "article:published_time":
            value = attrs.get("datetime") or attrs.get("content") or child.text()
            if re.match(r"^\d{4}-\d{2}-\d{2}(?:T|$)", value):
                # datetime rejects invalid calendar dates rather than inventing a date.
                datetime.fromisoformat(value.replace("Z", "+00:00"))
                values.append(value[:10])
    return sorted(set(values))


def parse_index(content: bytes, page_url: str) -> tuple[list[dict], list[str]]:
    """Extract bookmark report links and observed pagination links from HTML."""
    tree = _HTML(content).root
    reports = {}
    pagination = set()
    for node in tree.nodes():
        if node.tag != "a" or not node.attrs.get("href"):
            continue
        href = _url(page_url, node.attrs["href"])
        if "page-numbers" in node.attrs.get("class", "").split():
            if not _official(href) or urlparse(href).hostname != urlparse(INDEX_URL).hostname:
                raise ValueError(f"Unexpected quarterly-report pagination host: {href}")
            if re.fullmatch(r"/quarterly-reports/(?:page/\d+/)?", urlparse(href).path):
                pagination.add(href)
        title = " ".join(node.text().split())
        match = re.match(r"^Quarterly\s+Report\s*#?\s*(\d+)\b", title, flags=re.I)
        if not match:
            continue
        if not _official(href):
            raise ValueError(f"Quarterly report links outside official County site: {href}")
        article = node
        while article.parent is not None and article.tag != "article":
            article = article.parent
        number = int(match[1])
        if number < 1:
            raise ValueError("Quarterly report number must be positive")
        previous = reports.get(number)
        if previous and previous["source_report_page_url"] != href:
            raise ValueError(f"Ambiguous detail pages for quarterly report {number}")
        reports[number] = {
            "report_number": number, "source_report_title": title,
            "source_report_page_url": href, "index_page_url": page_url,
            "publication_date_candidates": _dates(article),
        }
    if not reports:
        raise ValueError(f"No report links on published quarterly index: {page_url}")
    return list(reports.values()), sorted(pagination)


def parse_report_page(content: bytes, page_url: str) -> tuple[list[str], list[str]]:
    tree = _HTML(content).root
    pdfs = set()
    for node in tree.nodes():
        if node.tag != "a" or not node.attrs.get("href"):
            continue
        href = _url(page_url, node.attrs["href"])
        if unquote(urlparse(href).path).lower().endswith(".pdf"):
            if not _official(href):
                raise ValueError(f"Report page links to non-County PDF: {href}")
            pdfs.add(href)
    return sorted(pdfs), _dates(tree)


def _pdf_link_evidence(content: bytes, page_url: str) -> dict[str, dict]:
    evidence = {}
    for node in _HTML(content).root.nodes():
        if node.tag != "a" or not node.attrs.get("href"):
            continue
        url = _url(page_url, node.attrs["href"])
        if not unquote(urlparse(url).path).lower().endswith(".pdf"):
            continue
        text = " ".join(node.text().split())
        has_image = any(child.tag == "img" for child in node.nodes())
        item = evidence.setdefault(url, {"anchor_texts": [], "anchor_contains_image": False})
        if text and text not in item["anchor_texts"]:
            item["anchor_texts"].append(text)
        item["anchor_contains_image"] |= has_image
    for item in evidence.values():
        item["anchor_text"] = " | ".join(item["anchor_texts"])
        item["anchor_role"] = "text_link" if item["anchor_texts"] else "image_only" if item["anchor_contains_image"] else "unlabeled_link"
    return evidence


def _verified_full_report(config, report: dict) -> dict | None:
    """Narrow verified exceptions for two obsolete cover links, not arbitrary PDFs."""
    expected_pages = {20: 53, 21: 54}.get(report["report_number"])
    if expected_pages is None:
        return None
    title = re.compile(r"quarterly\s*report\s*(?:no\.?|number|#)?\s*" + str(report["report_number"]) + r"\b", re.I)
    for pdf in report["pdfs"]:
        if pdf.get("anchor_role") != "text_link":
            continue
        path = config.root / pdf["relative_path"]
        if sha256_file(path) != pdf["checksum_sha256"]:
            raise ValueError("Full-report checksum changed during cover-link verification")
        reader = PdfReader(path)
        if len(reader.pages) != expected_pages:
            continue
        for page_number, page in enumerate(reader.pages[:8], 1):
            match = title.search(page.extract_text() or "")
            if match:
                pdf.update(verified_full_report=True, verified_report_number=report["report_number"],
                           verified_pdf_page_count=len(reader.pages), checksum_verified=True,
                           report_title_evidence_page_number=page_number,
                           report_title_evidence_text=match.group())
                return pdf
    return None


def _resolve_cover_failure(config, report: dict, failure: dict) -> dict | None:
    if failure["http_status"] != 404 or failure["anchor_role"] != "image_only":
        return None
    return _verified_full_report(config, report)


def _fetch(url: str, role: str) -> tuple[bytes, dict]:
    if not _official(url):
        raise ValueError(f"Refusing nonofficial URL: {url}")
    response = requests.get(url, headers=HEADERS, timeout=(10, 90))
    response.raise_for_status()
    if not _official(response.url):
        raise ValueError(f"County URL redirected outside official hosts: {response.url}")
    content = response.content
    content_type = response.headers.get("Content-Type", "").lower()
    if role == "quarterly_report_pdf":
        if not content.startswith(b"%PDF-") or "text/html" in content_type:
            raise ValueError(f"PDF URL returned non-PDF content: {url}")
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted or not len(reader.pages):
            raise ValueError(f"Quarterly PDF is encrypted or empty: {url}")
        page_count = len(reader.pages)
    else:
        if "html" not in content_type or not re.search(rb"<(?:!doctype\s+html|html)\b", content[:3000], re.I):
            raise ValueError(f"Index/detail URL returned non-HTML content: {url}")
        page_count = None
    return content, {
        "download_url": url, "response_url": response.url,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "http_status": response.status_code, "content_type": content_type,
        "http_last_modified": response.headers.get("Last-Modified"),
        "pdf_page_count": page_count,
    }


def _archive(config, source, content: bytes, role: str, meta: dict, extra: dict) -> dict:
    checksum = hashlib.sha256(content).hexdigest()
    moment = datetime.fromisoformat(meta["retrieved_at"].replace("Z", "+00:00"))
    suffix = ".pdf" if role == "quarterly_report_pdf" else ".json" if role == "archive_inventory_json" else ".html"
    report = f"r{extra['report_number']:02d}_" if "report_number" in extra else ""
    name = f"{report}{role}_{moment:%Y%m%dT%H%M%S%fZ}_{checksum[:12]}{suffix}"
    destination = config.root / "data" / "raw" / (source.raw_subdir or "hsh_quarterly_reports") / name
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("xb") as handle:
        handle.write(content)
    published = extra.get("source_publication_date")
    record = {
        "source_id": SOURCE_ID, "provider": source.provider, "dataset_name": source.dataset_name,
        "source_page_url": source.source_page_url, "native_frequency": source.native_frequency,
        "geography_levels": "|".join(source.geography_levels),
        "artifact_role": role, **meta, **extra,
        "source_filename": name, "stored_filename": name,
        "original_filename": unquote(Path(urlparse(meta.get("response_url", "")).path).name),
        "relative_path": destination.relative_to(config.root).as_posix(),
        "byte_size": len(content), "checksum_sha256": checksum,
        "data_vintage": published or moment.date().isoformat(),
        "data_vintage_basis": "source_publication_date" if published else "retrieval_date_publication_unknown",
        "retrieval_method": "derived_discovery_inventory" if role == "archive_inventory_json" else "official_public_download",
        "ingestion_status": "downloaded",
        "license_or_use_notes": source.license_or_use_notes, "revision_notes": source.revision_notes,
    }
    append_csv(config.root / "metadata" / "raw_file_manifest.csv", [record])
    return record


def _same_day_cache(config, url: str, role: str, report_number: int | None = None) -> dict | None:
    manifest = config.root / "metadata" / "raw_file_manifest.csv"
    if not manifest.exists():
        return None
    rows = pd.read_csv(manifest, dtype=str, keep_default_na=False)
    if not {"artifact_role", "download_url"}.issubset(rows.columns):
        return None
    rows = rows.loc[rows["source_id"].eq(SOURCE_ID) & rows["download_url"].eq(url) & rows["artifact_role"].eq(role)]
    if rows.empty:
        return None
    if report_number is not None:
        if "report_number" not in rows.columns:
            return None
        rows = rows.loc[pd.to_numeric(rows.get("report_number"), errors="coerce").eq(report_number)]
    today = datetime.now(timezone.utc).date()
    for record in reversed(rows.to_dict("records")):
        try:
            stamp = datetime.fromisoformat(record["retrieved_at"].replace("Z", "+00:00"))
            path = config.root / record["relative_path"]
            if stamp.tzinfo is not None and stamp.astimezone(timezone.utc).date() == today and path.is_file() and sha256_file(path) == record["checksum_sha256"]:
                return record
        except (ValueError, KeyError, OSError):
            continue
    return None


def _get_archive(config, source, url, role, extra, force=False):
    record = None if force else _same_day_cache(config, url, role, extra.get("report_number"))
    if record is not None:
        return (config.root / record["relative_path"]).read_bytes(), record
    content, meta = _fetch(url, role)
    return content, _archive(config, source, content, role, meta, extra)


def _write_inventory(directory: Path, inventory: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    latest = directory / "inventory.json"
    if latest.exists():
        prior = json.loads(latest.read_text(encoding="utf-8"))
        history = directory / f"inventory_{prior['run_id']}.json"
        if not history.exists():
            with history.open("x", encoding="utf-8") as handle:
                json.dump(prior, handle, indent=2)
    atomic_json(directory / "inventory.json", inventory)
    rows = []
    for report in inventory["reports"]:
        parent = {key: value for key, value in report.items() if key != "pdfs"}
        parent["publication_date_candidates"] = json.dumps(parent.get("publication_date_candidates", []))
        for pdf in report.get("pdfs") or [{}]:
            row = {**parent, **pdf}
            rows.append({key: json.dumps(value) if isinstance(value, (dict, list)) else value for key, value in row.items()})
    pd.DataFrame(rows).to_csv(directory / "inventory.csv", index=False)


def download_hsh_reports(config: ProjectConfig, source: SourceConfig, force: bool = False) -> dict:
    """Fetch every PDF discovered through all published archive pagination pages.

    Successful responses are registered immediately. A failed run retains those
    immutable files and a failed inventory; a retry reuses verified same-day files.
    """
    if source.source_id != SOURCE_ID:
        raise ValueError(f"County quarterly downloader only accepts {SOURCE_ID}")
    started = datetime.now(timezone.utc)
    inventory = {"source_id": SOURCE_ID, "run_id": started.strftime("%Y%m%dT%H%M%S%fZ"),
                 "started_at": started.isoformat(), "status": "running", "index_pages": [], "reports": [], "errors": [], "warnings": []}
    directory = config.root / "output" / "qa" / "hsh_quarterly_reports"
    discovered = {}
    queue = [source.source_page_url or INDEX_URL]
    try:
        while queue:
            url = queue.pop(0)
            if url in inventory["index_pages"]:
                continue
            content, _ = _get_archive(config, source, url, "index_html", {}, force)
            reports, pagination = parse_index(content, url)
            inventory["index_pages"].append(url)
            for report in reports:
                number = report["report_number"]
                if number in discovered and discovered[number]["source_report_page_url"] != report["source_report_page_url"]:
                    raise ValueError(f"Conflicting published links for quarterly report {number}")
                if number in discovered:
                    report["publication_date_candidates"] = sorted(set(report["publication_date_candidates"] + discovered[number]["publication_date_candidates"]))
                discovered[number] = report
            queue.extend(link for link in pagination if link not in inventory["index_pages"] and link not in queue)
        inventory["reports"] = [discovered[number] for number in sorted(discovered)]
        numbers = sorted(discovered)
        if numbers != list(range(1, max(numbers) + 1)):
            raise ValueError(f"Published report sequence has gaps: {numbers}")
        jobs = []
        for report in inventory["reports"]:
            report["pdfs"] = []
            report["failed_pdf_urls"] = []
            try:
                content, _ = _get_archive(config, source, report["source_report_page_url"], "report_page_html", report, force)
                urls, dates = parse_report_page(content, report["source_report_page_url"])
                report["pdf_link_evidence"] = _pdf_link_evidence(content, report["source_report_page_url"])
                candidates = sorted(set(report["publication_date_candidates"] + dates))
                report.update(publication_date_candidates=candidates,
                              source_publication_date=candidates[0] if len(candidates) == 1 else None,
                              publication_date_status="observed" if len(candidates) == 1 else "ambiguous" if candidates else "missing",
                              discovered_pdf_urls=urls)
                if not urls:
                    raise ValueError("No published PDF link on report detail page")
                for url in urls:
                    jobs.append((report, url))
            except Exception as exc:
                report.update(status="failed", error=str(exc))
                inventory["errors"].append(f"Report {report['report_number']}: {exc}")
        # Fetch in parallel, but archive/manifest writes remain sequential.
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {}
            failed_downloads = []
            for report, url in jobs:
                cached = None if force else _same_day_cache(config, url, "quarterly_report_pdf", report["report_number"])
                if cached:
                    cached.update(report["pdf_link_evidence"][url])
                    report["pdfs"].append(cached)
                else:
                    futures[pool.submit(_fetch, url, "quarterly_report_pdf")] = (report, url)
            for future in as_completed(futures):
                report, url = futures[future]
                try:
                    content, meta = future.result()
                    extra = {key: report.get(key) for key in ("report_number", "source_report_title", "source_report_page_url", "source_publication_date", "publication_date_status")}
                    extra.update(report["pdf_link_evidence"][url])
                    report["pdfs"].append(_archive(config, source, content, "quarterly_report_pdf", meta, extra))
                except Exception as exc:
                    response = getattr(exc, "response", None)
                    failure = {"download_url": url, "response_url": getattr(response, "url", url),
                               "http_status": getattr(response, "status_code", None),
                               "retrieved_at": datetime.now(timezone.utc).isoformat(),
                               "error": str(exc), **report["pdf_link_evidence"][url]}
                    failed_downloads.append((report, failure))
        for report, failure in failed_downloads:
            full = _resolve_cover_failure(config, report, failure)
            if full:
                failure.update(artifact_role="obsolete_cover_pdf_link", resolved_by_download_url=full["download_url"])
                inventory["warnings"].append({"report_number": report["report_number"], "warning_type": "obsolete_cover_link_unavailable", **failure})
            else:
                failure["artifact_role"] = "failed_pdf_link"
                report.update(status="failed", error=failure["error"])
                inventory["errors"].append(f"Report {report['report_number']} PDF {failure['download_url']}: {failure['error']}")
            report["failed_pdf_urls"].append(failure)
        for report in inventory["reports"]:
            report["pdfs"] = sorted(report["pdfs"], key=lambda item: item["download_url"])
            if report.get("status") != "failed":
                report["status"] = "complete"
        if inventory["errors"]:
            raise ValueError("County quarterly archive incomplete: " + "; ".join(inventory["errors"]))
        inventory["status"] = "complete"
    except Exception as exc:
        inventory["status"] = "failed"
        if not inventory["reports"]:
            inventory["reports"] = [discovered[number] for number in sorted(discovered)]
        if str(exc) not in inventory["errors"]:
            inventory["errors"].append(str(exc))
        raise
    finally:
        inventory["completed_at"] = datetime.now(timezone.utc).isoformat()
        inventory["report_count"] = len(inventory["reports"])
        inventory["pdf_count"] = sum(len(report.get("pdfs", [])) for report in inventory["reports"])
        inventory["discovered_pdf_url_association_count"] = sum(len(report.get("discovered_pdf_urls", [])) for report in inventory["reports"])
        inventory["unique_pdf_url_count"] = len({pdf["download_url"] for report in inventory["reports"] for pdf in report.get("pdfs", [])})
        inventory["unique_pdf_checksum_count"] = len({pdf["checksum_sha256"] for report in inventory["reports"] for pdf in report.get("pdfs", [])})
        inventory["report_number_definition"] = "Number of the source webpage; linked PDFs can be cross-referenced from other report pages."
        _write_inventory(directory, inventory)
    content = json.dumps(inventory, indent=2).encode("utf-8")
    result = _archive(config, source, content, "archive_inventory_json", {
        "retrieved_at": inventory["completed_at"], "download_url": source.source_page_url,
        "response_url": source.source_page_url, "content_type": "application/json",
    }, {"report_count": inventory["report_count"], "pdf_count": inventory["pdf_count"],
        "inventory_path": (directory / "inventory.json").relative_to(config.root).as_posix()})
    result["download_status"] = "complete"
    return result
