"""Offline checks for the independent BLS flat-file comparison."""

import csv
from datetime import date
import hashlib
import json
import sys

import pytest

from scripts import verify_bls_bulk as bls


LAUS = "LAUCN060370000000003"
AHE = "SMU06310840500000003"
HEADER = "series_id  \tyear\tperiod\t  value\tfootnote_codes\n"


def test_command_checks_archive_and_compares_padded_rows(tmp_path, monkeypatch):
    for name in ("metadata", "data/raw/bls", "config", "input"):
        (tmp_path / name).mkdir(parents=True)
    records, sources = [], []
    for (source, names), sid, year in zip(bls.FILES.items(), (LAUS, AHE), (1990, 2007)):
        sources.append({"source_id": source, "series_ids": [sid]})
        data = [
            {"year": str(year), "period": "M01", "value": "4.50", "footnotes": [{"code": "P"}]},
            {"year": str(year), "period": "M02", "value": "-", "footnotes": [{"code": "X"}]},
        ]
        archive = tmp_path / f"data/raw/bls/{source}.json"
        archive.write_text(json.dumps({
            "series_ids": [sid],
            "responses": [{
                "status": "REQUEST_SUCCEEDED", "Results": {"series": [{"seriesID": sid, "data": data}]},
            }],
        }), encoding="utf-8")
        records.append({
            "source_id": source, "retrieval_method": "official_api", "ingestion_status": "downloaded",
            "request_start_year": "1990", "retrieved_at": "2026-12-14T21:16:42+00:00",
            "relative_path": archive.relative_to(tmp_path).as_posix(), "source_filename": archive.name,
            "checksum_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "response_latest_observation": f"{year}-02-28",
        })
        for name in names:
            (tmp_path / "input" / name).write_text(HEADER, encoding="utf-8")
        (tmp_path / "input" / names[-1]).write_text(
            HEADER + f"{sid}  \t{year}\tM02\t  -\tX\n{sid}\t{year}\tM01\t 4.5\tP\n"
            f"{sid}\t{year}\tM13\t9\t\n{sid}\t{year}\tM03\t6\t\n", encoding="utf-8",
        )
    with (tmp_path / "metadata/raw_file_manifest.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    (tmp_path / "config/sources.yaml").write_text(json.dumps({"sources": sources}), encoding="utf-8")
    monkeypatch.setattr(bls, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["verify_bls_bulk.py", "--bulk-dir", str(tmp_path / "input")])
    assert bls.main() == 0
    with (tmp_path / "output/qa/bls_bulk_api_comparison.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert [r["series_id"] for r in rows] == [LAUS, AHE]
    for row in rows:
        assert row["compared_cells"] == "2"
        assert row["matched_nulls"] == row["later_bulk_cells"] == "1"
        assert row["mismatches"] == "0"
        assert len(row["bulk_sha256"].split("|")) == len(bls.FILES[row["source_id"]])
    archive.write_bytes(b"{}")
    with pytest.raises(ValueError, match="checksum"):
        bls.verify(tmp_path, tmp_path / "input")


def test_distinct_mismatch_counts_and_absent_keys():
    api, bulk = {}, {}
    for month in range(1, 5):
        bls.add(api, "1990", f"M{month:02}", "3", [])
    bls.add(bulk, "1990", "M01", "3.0000000000000001", ["P"])
    bls.add(bulk, "1990", "M02", "-", [])
    bls.add(bulk, "1990", "M03", "3", ["X"])
    result = bls.compare(LAUS, api, bulk, date(1990, 4, 30))
    assert result["status"] == "mismatch"
    assert result["numeric_mismatches"] == result["missingness_mismatches"] == 1
    assert result["footnote_mismatches"] == 2
    assert result["missing_keys"] == 1
    assert result["mismatches"] == 4


def test_cannot_pass_if_both_sources_omit_the_same_month():
    cells = {}
    bls.add(cells, "1990", "M02", "-", ["X"])
    with pytest.raises(ValueError, match="Incomplete"):
        bls.compare(LAUS, cells, cells, date(1990, 2, 28))


def test_duplicate_across_two_files_fails(tmp_path):
    path = tmp_path / "part"
    path.write_text(HEADER + f"{LAUS}\t1990\tM02\t5\t\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate"):
        bls.bulk_cells([path, path], {LAUS})


@pytest.mark.parametrize("period,value", [("M14", "2"), ("M01", "NaN"), ("M01", "")])
def test_invalid_values_never_match_as_null(period, value):
    with pytest.raises(ValueError, match="Invalid BLS"):
        bls.add({}, "1990", period, value, [])
