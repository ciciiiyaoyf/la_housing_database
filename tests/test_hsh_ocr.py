"""Local OCR preserves source evidence and reports unsupported/error states honestly."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

import pandas as pd
import pytest

from src.cleaning import hsh_ocr as ocr


def _config(tmp_path, *, invalid_checksum=False):
    # Keep generated OCR evidence names under Windows' legacy path-length limit.
    tmp_path = tmp_path.parent / f"o{uuid.uuid4().hex[:7]}"
    directory = tmp_path / "data/interim/hsh_quarterly_reports"
    directory.mkdir(parents=True)
    raw = tmp_path / "data/raw/hsh_quarterly_reports"
    raw.mkdir(parents=True)
    data = b"Synthetic PDF bytes; rendering is replaced with a controlled fixture."
    checksum = "0" * 64 if invalid_checksum else hashlib.sha256(data).hexdigest()
    manifest = []
    for name in ("first.pdf", "second.pdf"):
        path = raw / name
        path.write_bytes(data)
        manifest.append({"source_id": ocr.SOURCE_ID, "artifact_role": "quarterly_report_pdf",
                         "source_filename": name, "checksum_sha256": checksum,
                         "relative_path": path.relative_to(tmp_path).as_posix()})
    rows = []
    for report, page, status, text in (
        (1, 1, "empty_text_image_present", ""),
        (2, 1, "empty_text_image_present", ""),
        (1, 2, "embedded_text_present", "Original embedded text, never replaced by OCR."),
        (1, 3, "empty_text_image_present", ""),
    ):
        row = {column: None for column in ocr.BASE_COLUMNS}
        row.update(source_id=ocr.SOURCE_ID, report_id=f"source_page_{report}", report_number=report,
                   page_number=page, checksum_sha256=checksum,
                   source_filename="first.pdf" if report == 1 else "second.pdf",
                   original_filename="published.pdf", source_vintage="2025-01-01",
                   retrieved_at="2026-10-01T00:00:00+00:00", source_url="https://file.lacounty.gov/report.pdf",
                   source_report_page_url=f"https://homeless.lacounty.gov/quarterly-reports/{report}/",
                   source_publication_date="2025-01-01", data_vintage_basis="source_publication_date",
                   text_status=status, text=text)
        rows.append(row)
    pages_path = directory / "pages.parquet"
    pd.DataFrame(rows).to_parquet(pages_path, index=False)
    (tmp_path / "metadata").mkdir()
    pd.DataFrame(manifest).to_csv(tmp_path / "metadata/raw_file_manifest.csv", index=False)
    script = tmp_path / "scripts/hsh_ocr.ps1"
    script.parent.mkdir()
    script.write_text("# Controlled test fixture; subprocess invocation is mocked.\n", encoding="utf-8")
    return SimpleNamespace(root=tmp_path, sources=[SimpleNamespace(source_id=ocr.SOURCE_ID, enabled=True)])


def _render_fixture(monkeypatch):
    calls = []
    def render(pdf, page, png):
        calls.append((pdf, page))
        png.write_bytes(f"Synthetic rendered page {page}".encode())
        return {"render_width": 1200, "render_height": 1600, "render_dpi": 150.0,
                "render_method": "fixture", "rendered_at": "2026-10-01T00:01:00Z"}
    monkeypatch.setattr(ocr, "_render_page", render)
    return calls


def _successful_payload(checksum):
    return {"status": "success", "input_png_sha256": checksum,
            "text": "Quarterly Report 9\n123", "recognizer_language": "en-US", "engine_version": "fixture",
            "started_at_utc": "2026-10-01T00:01:01Z", "completed_at_utc": "2026-10-01T00:01:02Z",
            "lines": [{"words": [{"text": "Quarterly", "x": 10.5, "y": 20.0, "width": 70.25, "height": 14.0},
                                  {"text": "Report", "x": 85.0, "y": 20.0, "width": 40.0, "height": 14.0}]},
                      {"words": [{"text": "123", "x": 11.0, "y": 50.0, "width": 25.0, "height": 15.0}]}]}


def _subprocess_fixture(monkeypatch, *, wrong_checksum=False, status="success", write_result=True):
    calls = []
    monkeypatch.setattr(ocr.sys, "platform", "win32")
    monkeypatch.setattr(ocr.shutil, "which", lambda _: "powershell.exe")
    def run(args, **kwargs):
        calls.append((args, kwargs))
        env = kwargs["env"]
        checksum = hashlib.sha256(Path(env["HSH_OCR_INPUT_PATH"]).read_bytes()).hexdigest()
        payload = _successful_payload("bad-checksum" if wrong_checksum else checksum)
        payload["status"] = status
        if write_result:
            Path(env["HSH_OCR_OUTPUT_PATH"]).write_text(json.dumps(payload), encoding="utf-8")
        return SimpleNamespace(returncode=0 if write_result else 1, stderr="fixture failure" if not write_result else "", stdout="")
    monkeypatch.setattr(ocr.subprocess, "run", run)
    return calls


def test_ocr_unique_checksum_page_once_retains_associations_and_original_text(tmp_path, monkeypatch):
    config = _config(tmp_path)
    pages_path = config.root / "data/interim/hsh_quarterly_reports/pages.parquet"
    before_bytes = pages_path.read_bytes()
    before = pd.read_parquet(pages_path)
    render_calls = _render_fixture(monkeypatch)
    calls = _subprocess_fixture(monkeypatch)
    result = ocr.enrich_hsh_ocr(config)
    assert len(render_calls) == len(calls) == 2
    assert {page for _, page in render_calls} == {1, 3}
    assert len(result) == 3
    assert set(zip(result.report_number, result.page_number)) == {(1, 1), (2, 1), (1, 3)}
    assert result.ocr_status.eq("success").all()
    assert result.ocr_review_status.eq("machine_ocr_unreviewed").all()
    assert result.embedded_text_status.eq("empty_text_image_present").all()
    assert result.loc[result.page_number.eq(1), "rendered_png_sha256"].nunique() == 1
    assert pages_path.read_bytes() == before_bytes
    pd.testing.assert_frame_equal(pd.read_parquet(pages_path), before)
    assert list(result.columns) == ocr.OCR_COLUMNS
    saved = pd.read_parquet(config.root / ocr.OCR_PATH)
    pd.testing.assert_frame_equal(saved, result)
    words = json.loads(result.iloc[0].ocr_words_json)
    assert words[0] == {"text": "Quarterly", "x": 10.5, "y": 20.0, "width": 70.25, "height": 14.0,
                        "line_number": 1, "word_number": 1}
    assert words[1]["line_number"] == 1 and words[1]["word_number"] == 2
    assert words[2]["line_number"] == 2 and words[2]["word_number"] == 1
    assert "variable_id" not in result.columns


def test_non_windows_records_unavailable_without_rendering(tmp_path, monkeypatch):
    config = _config(tmp_path)
    monkeypatch.setattr(ocr.sys, "platform", "linux")
    monkeypatch.setattr(ocr, "_render_page", lambda *args: pytest.fail("Unsupported host must not render OCR input"))
    result = ocr.enrich_hsh_ocr(config)
    assert len(result) == 3
    assert result.ocr_status.eq("unavailable").all()
    assert result.ocr_text.isna().all()
    assert result.ocr_error.str.contains("unavailable").all()
    assert result.ocr_review_status.eq("machine_ocr_unreviewed").all()


@pytest.mark.parametrize("problem", ["checksum", "render_failure", "render_checksum"])
def test_invalid_input_or_render_evidence_is_explicit_failure(tmp_path, monkeypatch, problem):
    config = _config(tmp_path, invalid_checksum=problem == "checksum")
    _subprocess_fixture(monkeypatch, wrong_checksum=problem == "render_checksum")
    render_calls = _render_fixture(monkeypatch)
    if problem == "render_failure":
        def fail(*args):
            raise ValueError("Cannot render input PDF")
        monkeypatch.setattr(ocr, "_render_page", fail)
    result = ocr.enrich_hsh_ocr(config)
    assert result.ocr_status.eq("failed").all()
    assert result.ocr_text.isna().all()
    assert result.ocr_error.notna().all()
    assert result.ocr_review_status.eq("machine_ocr_unreviewed").all()
    if problem == "checksum":
        assert not render_calls
        assert result.ocr_error.str.contains("path/checksum is invalid").all()
    elif problem == "render_checksum":
        assert result.ocr_error.str.contains("rendered PNG checksum").all()


@pytest.mark.parametrize("missing", ["powershell", "helper"])
def test_missing_windows_capability_returns_unavailable(tmp_path, monkeypatch, missing):
    monkeypatch.setattr(ocr.sys, "platform", "win32")
    monkeypatch.setattr(ocr.shutil, "which", lambda _: None if missing == "powershell" else "powershell.exe")
    result = ocr._windows_ocr(tmp_path / "input.png", tmp_path / "output.json", tmp_path / "missing.ps1")
    assert result["status"] == "unavailable"
    assert result.get("error")
    assert not result.get("text")


def test_stale_previous_result_cannot_impersonate_current_success(tmp_path, monkeypatch):
    png = tmp_path / "input.png"
    png.write_bytes(b"current input")
    result_path = tmp_path / "result.json"
    previous = json.dumps(_successful_payload(hashlib.sha256(png.read_bytes()).hexdigest()))
    result_path.write_text(previous, encoding="utf-8")
    script = tmp_path / "ocr.ps1"
    script.write_text("# fixture", encoding="utf-8")
    _subprocess_fixture(monkeypatch, write_result=False)
    result = ocr._windows_ocr(png, result_path, script)
    assert result["status"] == "failed"
    assert not result.get("text")
    assert result_path.read_text(encoding="utf-8") == previous


def test_long_evidence_filename_uses_short_unique_staging_path(tmp_path, monkeypatch):
    # A valid 245-character destination used to become >260 characters after
    # _windows_ocr repeated its full provenance stem plus a UUID for staging.
    png = tmp_path / "input.png"
    png.write_bytes(b"current rendered evidence")
    script = tmp_path / "ocr.ps1"
    script.write_text("# controlled fixture", encoding="utf-8")
    stem_length = 245 - len(str(tmp_path.resolve())) - len("/.json")
    assert stem_length > 40
    result_path = tmp_path / ("r" * stem_length + ".json")
    calls = _subprocess_fixture(monkeypatch)
    for _ in range(2):
        result = ocr._windows_ocr(png, result_path, script)
        assert result['status'] == 'success'
        assert result['input_png_sha256'] == hashlib.sha256(png.read_bytes()).hexdigest()
        assert json.loads(result_path.read_text(encoding='utf-8')) == result
    staging_paths = [Path(kwargs['env']['HSH_OCR_OUTPUT_PATH']) for _, kwargs in calls]
    assert len(set(staging_paths)) == 2
    assert all(path.parent == result_path.parent for path in staging_paths)
    assert all(len(str(path.resolve())) < 260 for path in staging_paths)
    assert all(not path.exists() for path in staging_paths)


@pytest.mark.parametrize("status", ["unavailable", "failed"])
def test_failed_or_unavailable_host_cannot_supply_trusted_ocr_text(tmp_path, monkeypatch, status):
    png = tmp_path / "input.png"
    png.write_bytes(b"input")
    script = tmp_path / "ocr.ps1"
    script.write_text("# fixture", encoding="utf-8")
    _subprocess_fixture(monkeypatch, status=status)
    result = ocr._windows_ocr(png, tmp_path / "result.json", script)
    assert result["status"] == status
    assert not result.get("text")
    assert not result.get("lines")


def test_duplicate_source_association_stops_before_ocr(tmp_path, monkeypatch):
    config = _config(tmp_path)
    path = config.root / "data/interim/hsh_quarterly_reports/pages.parquet"
    pages = pd.read_parquet(path)
    pd.concat([pages, pages.iloc[[0]]], ignore_index=True).to_parquet(path, index=False)
    with pytest.raises(ValueError, match="duplicate association keys"):
        ocr.enrich_hsh_ocr(config)


def test_disabled_source_produces_no_ocr_files(tmp_path):
    result = ocr.enrich_hsh_ocr(SimpleNamespace(root=tmp_path, sources=[]))
    assert result.empty and list(result.columns) == ocr.OCR_COLUMNS
    assert not (tmp_path / ocr.OCR_PATH).exists()
