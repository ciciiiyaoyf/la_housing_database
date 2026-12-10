from pathlib import Path
import subprocess
import sys

import pandas as pd
import pytest

from src.common.transformation_log import (
    current_run_id, import_legacy_history, record_transformations,
    transformation_paths, transformation_run, validate_event, _write_lock,
    normalize_current_pointers,
)


def event(identifier="clean_v1", timestamp="2026-12-10T18:00:00+00:00", **extra):
    return dict(transformation_id=identifier, source_id="census_bps_county",
                input_file="original.csv", output_file="data/clean/bps.parquet",
                source_vintage="2026-11", executed_at=timestamp,
                source_filename="original.csv", checksum_sha256="original-checksum",
                retrieved_at="2026-12-10T17:00:00+00:00", **extra)


def read(root, name):
    return pd.read_csv(transformation_paths(root)[name], dtype=str, keep_default_na=False)


def test_cleaning_never_deletes_harmonization_with_same_source(tmp_path):
    proxy = event("bps_5_plus_distributed_completion_lag_v1")
    proxy["output_file"] = "data/final/county_monthly_panel.parquet"
    record_transformations(tmp_path, [proxy], "harmonization")
    before = read(tmp_path, "history").iloc[0].to_dict()
    record_transformations(tmp_path, [event()], "cleaning")
    current, history = read(tmp_path, "current"), read(tmp_path, "history")
    assert set(current.stage) == {"cleaning", "harmonization"}
    assert history.iloc[0].to_dict() == before
    assert len(history) == 2


def test_new_execution_same_vintage_retains_prior_event_and_advances_current(tmp_path):
    with transformation_run(tmp_path, "run-one"):
        record_transformations(tmp_path, [event()], "cleaning")
    old = read(tmp_path, "history").iloc[0].to_dict()
    with transformation_run(tmp_path, "run-two"):
        record_transformations(tmp_path, [event(timestamp="2026-12-10T19:00:00+00:00")], "cleaning")
    history, current = read(tmp_path, "history"), read(tmp_path, "current")
    assert len(history) == 2 and len(current) == 1
    assert history.iloc[0].to_dict() == old
    assert current.iloc[0].run_id == "run-two"
    assert current.iloc[0].event_status == "recorded"


def test_exact_replay_is_idempotent_and_preserves_original_run(tmp_path):
    with transformation_run(tmp_path, "run-one"):
        record_transformations(tmp_path, [event()], "cleaning")
    before = read(tmp_path, "history")
    with transformation_run(tmp_path, "run-two"):
        record_transformations(tmp_path, [event()], "cleaning")
    pd.testing.assert_frame_equal(read(tmp_path, "history"), before)
    assert read(tmp_path, "current").iloc[0].run_id == "run-one"


def test_multiple_executions_in_one_batch_keep_only_last_current_pointer(tmp_path):
    record_transformations(tmp_path, [event(), event(timestamp="2026-12-10T19:00:00+00:00")], "cleaning")
    assert len(read(tmp_path, "history")) == 2
    current = read(tmp_path, "current")
    assert len(current) == 1
    assert current.iloc[0].executed_at == "2026-12-10T19:00:00+00:00"


def test_legacy_import_keeps_unknown_run_and_original_fields(tmp_path):
    path = tmp_path / "metadata/transformation_log.csv"
    path.parent.mkdir()
    original = event("bps_5_plus_stock_flow_pipeline_v1")
    original.pop("executed_at")
    pd.DataFrame([original]).to_csv(path, index=False)
    with transformation_run(tmp_path, "migration"):
        current = read(tmp_path, "current").iloc[0]
        assert current.stage == "harmonization"
        assert current.run_id == current.executed_at == ""
        assert current.event_status == "legacy_import_unverified"
        assert all(current[key] == value for key, value in original.items())


def test_staged_failure_keeps_accepted_files_and_attempt_evidence(tmp_path):
    record_transformations(tmp_path, [event()], "cleaning")
    accepted = {key: path.read_bytes() for key, path in transformation_paths(tmp_path).items()}
    with pytest.raises(RuntimeError, match="fixture failure"):
        with transformation_run(tmp_path, "candidate", tmp_path / "output/run/audit") as paths:
            assert current_run_id(tmp_path) == "candidate"
            record_transformations(tmp_path, [event(timestamp="2026-12-10T20:00:00+00:00")], "cleaning")
            raise RuntimeError("fixture failure")
    assert current_run_id(tmp_path) is None
    assert all(path.read_bytes() == accepted[key] for key, path in transformation_paths(tmp_path).items())
    assert len(pd.read_csv(paths["history"])) == 2


def test_history_recovery_does_not_promote_old_git_event(tmp_path):
    record_transformations(tmp_path, [event(timestamp="2026-12-10T20:00:00+00:00")], "cleaning")
    current = read(tmp_path, "current")
    result = import_legacy_history(tmp_path, [event(timestamp="2026-09-01T20:00:00+00:00")])
    assert result == {"historical_events_added": 1, "history_events": 2, "current_events": 1}
    pd.testing.assert_frame_equal(read(tmp_path, "current"), current)
    recovered = read(tmp_path, "history").iloc[-1]
    assert recovered.run_id == "" and recovered.event_status == "legacy_import_unverified"


def test_retirement_only_affects_own_stage_current_records(tmp_path):
    record_transformations(tmp_path, [event("old_clean")], "cleaning")
    record_transformations(tmp_path, [event("derived")], "harmonization")
    incoming = event("new_clean")
    incoming["source_id"] = "another_source"
    record_transformations(tmp_path, [incoming], "cleaning", active_source_ids={"another_source"})
    assert set(read(tmp_path, "current").transformation_id) == {"derived", "new_clean"}
    assert set(read(tmp_path, "history").transformation_id) == {"old_clean", "derived", "new_clean"}


@pytest.mark.parametrize("column,value", [("executed_at", "invented"), ("checksum_sha256", "changed"), ("run_id", "invented-successful-run")])
def test_mutated_historical_payload_is_rejected(tmp_path, column, value):
    record_transformations(tmp_path, [event()], "cleaning")
    row = read(tmp_path, "history").iloc[0].to_dict()
    row[column] = value
    with pytest.raises(ValueError, match="payload changed"):
        validate_event(row)


def test_finance_legacy_cutoff_preserves_stage_identity(tmp_path):
    legacy = event("version_c_latest_payment_carry_v1")
    legacy["source_vintage"] = "database_version=C|information_cutoff_date=2026-08-17"
    import_legacy_history(tmp_path, [legacy])
    assert read(tmp_path, "history").iloc[0].stage == "finance_C:2026-08-17"


def test_missing_execution_time_cannot_be_fabricated(tmp_path):
    value = event()
    value.pop("executed_at")
    with pytest.raises(ValueError, match="actual execution timestamp"):
        record_transformations(tmp_path, [value], "cleaning")


def test_staging_cannot_escape_project(tmp_path):
    with pytest.raises(ValueError, match="within the project"):
        with transformation_run(tmp_path, "escape", tmp_path.parent / "outside"):
            pass


def test_concurrent_writer_is_rejected_without_replacing_history(tmp_path):
    record_transformations(tmp_path, [event()], "cleaning")
    before = transformation_paths(tmp_path)["history"].read_bytes()
    with _write_lock(tmp_path / "metadata"):
        with pytest.raises(RuntimeError, match="writer is active"):
            record_transformations(tmp_path, [event(timestamp="2026-12-10T21:00:00+00:00")], "cleaning")
    assert transformation_paths(tmp_path)["history"].read_bytes() == before


def test_abrupt_process_exit_releases_os_lock(tmp_path):
    script = ("import os\nfrom pathlib import Path\n"
              "from src.common.transformation_log import _write_lock\n"
              f"with _write_lock(Path({str(tmp_path / 'metadata')!r})):\n    os._exit(0)\n")
    subprocess.run([sys.executable, "-c", script], check=True,
                   cwd=Path(__file__).resolve().parents[1])
    record_transformations(tmp_path, [event()], "cleaning")
    assert len(read(tmp_path, "history")) == 1


def test_legacy_current_normalization_uses_latest_time_not_recovered_history(tmp_path):
    path = tmp_path / "metadata/transformation_log.csv"
    path.parent.mkdir()
    pd.DataFrame([event(timestamp="2026-12-10T20:00:00+00:00"), event()]).to_csv(path, index=False)
    original = path.read_bytes()
    preview = normalize_current_pointers(tmp_path, dry_run=True)
    assert preview["before_count"] == 2 and preview["current_count"] == 1
    assert path.read_bytes() == original
    with transformation_run(tmp_path, "bootstrap", tmp_path / "output/migration"):
        import_legacy_history(tmp_path, [event(timestamp="2026-12-11T20:00:00+00:00")])
        receipt = normalize_current_pointers(tmp_path)
        assert receipt["timestamp_selected_groups"] == 1
        assert receipt["ambiguous_keys"] == []
        assert len(read(tmp_path, "history")) == 3
        assert read(tmp_path, "current").iloc[0].executed_at == "2026-12-10T20:00:00+00:00"
    assert path.read_bytes() == original


def test_legacy_unknown_times_use_csv_order_and_report_ambiguity(tmp_path):
    path = tmp_path / "metadata/transformation_log.csv"
    path.parent.mkdir()
    pd.DataFrame([event(timestamp="2026-12-11T20:00:00+00:00"), event(timestamp="")]).to_csv(path, index=False)
    with transformation_run(tmp_path, "bootstrap", tmp_path / "output/migration"):
        result = normalize_current_pointers(tmp_path)
        assert len(result["ambiguous_keys"]) == 1
        assert result["retired_pointer_count"] == 1
        assert read(tmp_path, "current").iloc[0].executed_at == ""
        assert len(read(tmp_path, "history")) == 2


def test_current_normalization_requires_staging_for_mutations(tmp_path):
    with pytest.raises(ValueError, match="staged transformation context"):
        normalize_current_pointers(tmp_path)
