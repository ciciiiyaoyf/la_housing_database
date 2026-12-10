"""Runner-level lineage checks for preservation of accepted Zillow history."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from src.cleaning.runner import clean_sources
from src.cleaning.zillow import ZILLOW_APPEND_TRANSFORMATION_ID
from src.common.config import ProjectConfig, SourceConfig


SOURCE_ID = "zillow_zip_zhvi"


def _config(root: Path) -> ProjectConfig:
    return ProjectConfig(
        root=root,
        verified_at="2026-12-09",
        sources=(SourceConfig(
            source_id=SOURCE_ID, provider="Zillow Research", dataset_name="ZIP ZHVI",
            source_page_url="https://www.zillow.com/research/data/",
            download_url="https://example.invalid/fixture.csv",
            native_frequency="monthly", geography_levels=("postal_zip",), file_format="csv",
        ),),
        pipeline={"source_history_update_policies": {SOURCE_ID: "append_only"}},
        variables=(), geographies=(), crosswalk_version="test",
    )


@pytest.fixture
def append_runner(tmp_path, monkeypatch):
    record = {
        "source_id": SOURCE_ID, "data_vintage": "2026-12-09",
        "retrieved_at": "2026-12-09T10:00:00+00:00",
        "source_filename": "new.csv", "checksum_sha256": "b" * 64,
    }
    accepted = pd.DataFrame({
        "transformation_id": ["zillow_wide_to_long_v1", ZILLOW_APPEND_TRANSFORMATION_ID],
        "source_filename": ["old.csv", "previous_append.csv"],
        "value": [100.0, None],
    })
    registry = {"ZIP_90001"}
    calls = []
    monkeypatch.setattr("src.cleaning.runner.raw_path_for_vintage",
                        lambda *_args, **_kwargs: (tmp_path / "new.csv", record))

    def load_history(config, source_id):
        calls.append((config, source_id))
        return accepted, registry

    monkeypatch.setattr("src.cleaning.runner.load_accepted_zillow_history", load_history)
    metadata = tmp_path / "metadata"
    metadata.mkdir()
    prior = pd.DataFrame([
        {"transformation_id": "zillow_wide_to_long_v1", "source_id": SOURCE_ID,
         "source_vintage": "2026-08-01", "input_file": "old.csv", "output_rows": 1},
        {"transformation_id": ZILLOW_APPEND_TRANSFORMATION_ID, "source_id": SOURCE_ID,
         "source_vintage": "2026-09-01", "input_file": "previous_append.csv", "output_rows": 1},
    ])
    log_path = metadata / "transformation_log.csv"
    prior.to_csv(log_path, index=False)
    return _config(tmp_path), accepted, registry, calls, record, log_path


def test_runner_logs_only_new_rows_and_retains_prior_lineage(append_runner, monkeypatch):
    config, accepted, registry, calls, record, log_path = append_runner
    before_log = pd.read_csv(log_path, dtype=str)
    additions = pd.DataFrame({
        "transformation_id": [ZILLOW_APPEND_TRANSFORMATION_ID] * 2,
        "source_filename": ["new.csv"] * 2, "value": [120.0, 125.0],
    })
    merged = pd.concat([accepted, additions], ignore_index=True)
    diagnostics = {"accepted_rows_preserved": 2, "appended_rows": 2,
                   "overlapping_value_revisions_ignored": 1}
    merged.attrs["append_diagnostics"] = diagnostics

    def fake_clean(path, received_record, source_id, output_path, **kwargs):
        assert received_record is record
        assert kwargs["accepted_history"] is accepted
        assert kwargs["approved_geo_ids"] is registry
        assert kwargs["update_strategy"] == "append_only"
        return merged

    monkeypatch.setattr("src.cleaning.runner.clean_zillow", fake_clean)
    cleaned, transformations = clean_sources(config, source_filter=SOURCE_ID, strict=True)
    assert calls == [(config, SOURCE_ID)]
    assert cleaned[0] is merged
    assert len(transformations) == 1
    logged = transformations[0]
    assert logged["output_rows"] == 2
    assert logged["input_file"] == "new.csv"
    for column in ("source_filename", "checksum_sha256", "retrieved_at"):
        assert logged[column] == record[column]
    assert logged["source_vintage"] == record["data_vintage"]
    assert "Preserve all accepted DuckDB" in logged["description"]
    after = pd.read_csv(log_path, dtype=str)
    pd.testing.assert_frame_equal(after.iloc[:2][before_log.columns].reset_index(drop=True), before_log)
    assert len(after) == 3
    report = config.root / "output/coverage" / f"{SOURCE_ID}_append_only.json"
    assert json.loads(report.read_text()) == diagnostics


def test_no_op_does_not_relog_accepted_rows_or_change_log(append_runner, monkeypatch):
    config, accepted, _, calls, _, log_path = append_runner
    old_bytes = log_path.read_bytes()
    accepted.attrs["append_diagnostics"] = {"accepted_rows_preserved": len(accepted), "appended_rows": 0}
    monkeypatch.setattr("src.cleaning.runner.clean_zillow", lambda *_args, **_kwargs: accepted)
    cleaned, transformations = clean_sources(config, source_filter=SOURCE_ID, strict=True)
    assert calls == [(config, SOURCE_ID)]
    assert cleaned[0] is accepted
    assert transformations == []
    assert log_path.read_bytes() == old_bytes
    report = config.root / "output/coverage" / f"{SOURCE_ID}_append_only.json"
    assert json.loads(report.read_text())["appended_rows"] == 0


def test_historical_vintage_cannot_replace_append_history(append_runner, monkeypatch):
    config, _, _, calls, _, log_path = append_runner
    old_bytes = log_path.read_bytes()

    def unexpected_clean(*_args, **_kwargs):
        raise AssertionError("Cleaner must not be reached for an historical vintage")

    monkeypatch.setattr("src.cleaning.runner.clean_zillow", unexpected_clean)
    with pytest.raises(ValueError, match="historical-vintage"):
        clean_sources(config, source_filter=SOURCE_ID, vintage="2025-01-01", strict=True)
    assert calls == []
    assert log_path.read_bytes() == old_bytes


@pytest.mark.parametrize("strict", (False, True))
def test_missing_accepted_history_never_falls_back_to_raw(append_runner, monkeypatch, strict):
    config, _, _, _, _, log_path = append_runner
    old_bytes = log_path.read_bytes()

    def missing_history(*_args, **_kwargs):
        raise FileNotFoundError("accepted DuckDB required")

    def unexpected_clean(*_args, **_kwargs):
        raise AssertionError("Must not normalize raw as a replacement baseline")

    monkeypatch.setattr("src.cleaning.runner.load_accepted_zillow_history", missing_history)
    monkeypatch.setattr("src.cleaning.runner.clean_zillow", unexpected_clean)
    with pytest.raises(FileNotFoundError, match="accepted DuckDB required"):
        clean_sources(config, source_filter=SOURCE_ID, strict=strict)
    assert log_path.read_bytes() == old_bytes


def test_append_structural_failure_propagates_without_strict_flag(append_runner, monkeypatch):
    config, _, _, _, _, log_path = append_runner
    old_bytes = log_path.read_bytes()

    def reject_schema(*_args, **_kwargs):
        raise ValueError("Zillow incoming duplicate observation keys")

    monkeypatch.setattr("src.cleaning.runner.clean_zillow", reject_schema)
    with pytest.raises(ValueError, match="duplicate observation keys"):
        clean_sources(config, source_filter=SOURCE_ID)
    assert log_path.read_bytes() == old_bytes


def test_append_logging_failure_propagates_without_strict_flag(append_runner, monkeypatch):
    config, accepted, _, _, _, log_path = append_runner
    old_bytes = log_path.read_bytes()
    accepted.attrs["append_diagnostics"] = {"accepted_rows_preserved": len(accepted), "appended_rows": 0}
    monkeypatch.setattr("src.cleaning.runner.clean_zillow", lambda *_args, **_kwargs: accepted)
    # A file in place of the diagnostics directory simulates an output error.
    (config.root / "output").write_text("not a directory")
    with pytest.raises(OSError):
        clean_sources(config, source_filter=SOURCE_ID)
    assert log_path.read_bytes() == old_bytes


def test_distinct_append_events_with_same_vintage_both_survive(append_runner, monkeypatch):
    config, accepted, _, _, record, log_path = append_runner
    prior = pd.read_csv(log_path, dtype=str)
    prior.loc[1, "source_vintage"] = record["data_vintage"]
    prior.loc[1, "source_filename"] = "earlier_same_day.csv"
    prior.loc[1, "checksum_sha256"] = "c" * 64
    prior.loc[1, "retrieved_at"] = "2026-12-09T09:00:00+00:00"
    prior.to_csv(log_path, index=False)
    additions = pd.DataFrame({
        "transformation_id": [ZILLOW_APPEND_TRANSFORMATION_ID],
        "source_filename": [record["source_filename"]], "value": [123.0],
    })
    merged = pd.concat([accepted, additions], ignore_index=True)
    merged.attrs["append_diagnostics"] = {"accepted_rows_preserved": len(accepted), "appended_rows": 1}
    monkeypatch.setattr("src.cleaning.runner.clean_zillow", lambda *_args, **_kwargs: merged)

    clean_sources(config, source_filter=SOURCE_ID, strict=True)

    after = pd.read_csv(log_path, dtype=str)
    events = after.loc[after["transformation_id"].eq(ZILLOW_APPEND_TRANSFORMATION_ID)]
    assert len(events) == 2
    assert events["source_vintage"].eq(record["data_vintage"]).all()
    assert set(events["source_filename"]) == {"earlier_same_day.csv", "new.csv"}
    assert set(events["checksum_sha256"]) == {"b" * 64, "c" * 64}
