from pathlib import Path
import json
import shutil
import subprocess
import sys

import duckdb
import pandas as pd
import pytest

from src.common.config import ProjectConfig
from src.common.finance_checkpoint import (
    assert_no_pending_finance_checkpoints, finance_generated_checkpoint, finance_generated_paths,
)
from src import system_refresh

ROOT = Path(__file__).resolve().parents[1]
CUTOFF = "2026-12-10"


def configure(root):
    (root / "config").mkdir()
    for filename in ["version_b_monthly_hist.yaml", "version_c_monthly_rt.yaml"]:
        shutil.copy2(ROOT / "config" / filename, root / "config" / filename)


def put(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def test_b_rejection_restores_accepted_pair_and_quarantines_completed_attempt(tmp_path):
    configure(tmp_path)
    observation = tmp_path / "data/final/housing_finance_monthly_hist.parquet"
    marker = observation.with_suffix(".complete.json")
    put(observation, b"accepted")
    put(marker, b"accepted completion")
    raw = tmp_path / "data/raw/immutable.csv"
    anchor = tmp_path / "data/final/housing_finance_benchmark.parquet"
    put(raw, b"raw immutable"); put(anchor, b"frozen A")
    run = tmp_path / "output/refresh/rejected_b"
    with pytest.raises(RuntimeError, match="QA rejected"):
        with finance_generated_checkpoint(tmp_path, run, build_b=True, build_c=False, cutoff=CUTOFF):
            put(observation, b"new unaccepted")
            put(marker, b"new complete marker")
            raise RuntimeError("QA rejected")
    assert observation.read_bytes() == b"accepted"
    assert marker.read_bytes() == b"accepted completion"
    assert (run / "rejected/data/final/housing_finance_monthly_hist.parquet").read_bytes() == b"new unaccepted"
    assert raw.read_bytes() == b"raw immutable" and anchor.read_bytes() == b"frozen A"


def test_new_c_partition_is_quarantined_and_previous_vintage_untouched(tmp_path):
    configure(tmp_path)
    base = tmp_path / "data/final/housing_finance_monthly_rt"
    old = base / "information_cutoff_date=2026-08-17/part.parquet"
    new = base / f"information_cutoff_date={CUTOFF}"
    put(old, b"prior accepted vintage")
    run = tmp_path / "output/refresh/rejected_c"
    with finance_generated_checkpoint(tmp_path, run, build_b=False, build_c=True, cutoff=CUTOFF):
        put(new / "part.parquet", b"new unaccepted vintage")
        put(new / "_COMPLETE.json", b"new unaccepted complete")
    assert not new.exists()
    assert old.read_bytes() == b"prior accepted vintage"
    assert (run / "rejected" / new.relative_to(tmp_path) / "_COMPLETE.json").is_file()


def test_committed_receipt_preserves_outputs_after_mirror_failure(tmp_path):
    configure(tmp_path)
    output = tmp_path / "data/final/housing_finance_monthly_hist.parquet"
    put(output, b"old")
    run = tmp_path / "output/refresh/committed"
    with pytest.raises(RuntimeError, match="mirror failed"):
        with finance_generated_checkpoint(tmp_path, run, build_b=True, build_c=False, cutoff=CUTOFF):
            put(output, b"accepted new")
            (run / "publication.json").write_text('{"published": true}', encoding="utf-8")
            raise RuntimeError("mirror failed")
    assert output.read_bytes() == b"accepted new"
    assert not (run / "rejected").exists()


def test_committed_callback_prevents_rollback_even_if_receipt_write_fails(tmp_path):
    configure(tmp_path)
    output = tmp_path / "data/final/housing_finance_monthly_hist.parquet"
    put(output, b"old")
    run = tmp_path / "output/refresh/committed_callback"
    with pytest.raises(OSError, match="receipt disk failure"):
        with finance_generated_checkpoint(tmp_path, run, build_b=True, build_c=False, cutoff=CUTOFF) as checkpoint:
            put(output, b"accepted new")
            checkpoint.mark_committed()
            raise OSError("receipt disk failure")
    assert output.read_bytes() == b"accepted new"


def test_held_or_skipped_finance_does_not_read_configs_or_copy_files(tmp_path):
    run = tmp_path / "output/refresh/held"
    with finance_generated_checkpoint(tmp_path, run, build_b=False, build_c=False, cutoff=CUTOFF):
        pass
    assert not run.exists()


@pytest.mark.parametrize("replacement", ["../outside.parquet", "data/raw/archive.parquet", "data/final/housing_finance_benchmark.parquet"])
def test_protected_or_escaping_config_paths_fail_before_checkpoint(tmp_path, replacement):
    configure(tmp_path)
    path = tmp_path / "config/version_b_monthly_hist.yaml"
    text = path.read_text().replace("data/final/housing_finance_monthly_hist.parquet", replacement)
    path.write_text(text)
    with pytest.raises(ValueError):
        finance_generated_paths(tmp_path, build_b=True, build_c=False, cutoff=CUTOFF)


@pytest.mark.parametrize("mirror_failure", [False, True])
def test_integrated_failure_restores_finance_only_before_database_commit(tmp_path, monkeypatch, mirror_failure):
    configure(tmp_path)
    live = tmp_path / "database/housing.duckdb"
    live.parent.mkdir()
    with duckdb.connect(str(live)) as con:
        con.execute("CREATE TABLE marker AS SELECT 1 AS value")
    config = ProjectConfig(root=tmp_path, verified_at=CUTOFF, sources=(), pipeline={"database_path": "database/housing.duckdb"}, variables=(), geographies=(), crosswalk_version="fixture")
    output = tmp_path / "data/final/housing_finance_monthly_hist.parquet"
    put(output, b"accepted old")
    monkeypatch.setattr(system_refresh, "load_config", lambda: config)
    monkeypatch.setattr(system_refresh, "verify_version_a_freeze", lambda root: None)
    monkeypatch.setattr(system_refresh, "general_pipeline_main", lambda args: 0)
    def finance(version, args):
        put(output, b"candidate new")
        put(output.with_suffix(".complete.json"), b"candidate complete")
        return 0
    monkeypatch.setattr(system_refresh, "monthly_finance_main", finance)
    monkeypatch.setattr(system_refresh, "_prepare_nmdb", lambda *args: None)
    def build(path, root, **kwargs):
        with duckdb.connect(str(path)) as con:
            con.execute("UPDATE marker SET value=2")
    monkeypatch.setattr(system_refresh, "stage_monthly_finance", build)
    monkeypatch.setattr(system_refresh, "build_catalog_outputs", lambda config: None)
    monkeypatch.setattr(system_refresh, "refresh_variable_metadata", lambda config: None)
    monkeypatch.setattr(system_refresh, "export_outputs", lambda config: None)
    monkeypatch.setattr(system_refresh, "run_qa", lambda config: pd.DataFrame({"severity": ["error"], "failure_count": [0 if mirror_failure else 1]}))
    if mirror_failure:
        monkeypatch.setattr(system_refresh, "restore_audit_mirrors", lambda *args: (_ for _ in ()).throw(RuntimeError("mirror failed")))
    assert system_refresh.main(["--skip-version-c", "--information-cutoff", CUTOFF]) == 1
    with duckdb.connect(str(live), read_only=True) as con:
        assert con.execute("SELECT value FROM marker").fetchone()[0] == (2 if mirror_failure else 1)
    assert output.read_bytes() == (b"candidate new" if mirror_failure else b"accepted old")
    run = next((tmp_path / "output/refresh").glob("integrated_refresh_*"))
    receipt = json.loads((run / "finance_checkpoint.json").read_text())
    assert receipt["database_committed"] is mirror_failure


def test_hard_process_exit_leaves_pending_receipt_and_blocks_next_refresh(tmp_path):
    configure(tmp_path)
    output = tmp_path / "data/final/housing_finance_monthly_hist.parquet"
    put(output, b"accepted old")
    run = tmp_path / "output/refresh/integrated_refresh_hard_exit"
    script = ("import os\nfrom pathlib import Path\n"
              "from src.common.finance_checkpoint import finance_generated_checkpoint\n"
              f"root=Path({str(tmp_path)!r})\nrun=Path({str(run)!r})\n"
              f"with finance_generated_checkpoint(root,run,build_b=True,build_c=False,cutoff={CUTOFF!r}):\n"
              f"    Path({str(output)!r}).write_bytes(b'unaccepted attempt')\n    os._exit(42)\n")
    result = subprocess.run([sys.executable, "-c", script], cwd=ROOT)
    assert result.returncode == 42
    receipt = json.loads((run / "finance_checkpoint.json").read_text())
    assert receipt["status"] == "pending_candidate_publication"
    entry = next(row for row in receipt["checkpoint_entries"] if row["path"].replace("\\", "/") == "data/final/housing_finance_monthly_hist.parquet")
    assert entry["existed"] and entry["accepted_files_sha256"]
    assert (tmp_path / entry["backup_path"]).read_bytes() == b"accepted old"
    # A filesystem status is insufficient evidence that the accepted DB changed.
    (run / "publication.json").write_text('{"published": true}')
    with pytest.raises(RuntimeError, match="Pending finance checkpoint"):
        assert_no_pending_finance_checkpoints(tmp_path, tmp_path / "database/housing.duckdb")
    assert output.read_bytes() == b"unaccepted attempt"  # no automatic replay


def test_completed_rollback_allows_later_refresh(tmp_path):
    configure(tmp_path)
    run = tmp_path / "output/refresh/integrated_refresh_rolled_back"
    with finance_generated_checkpoint(tmp_path, run, build_b=True, build_c=False, cutoff=CUTOFF):
        put(tmp_path / "data/final/housing_finance_monthly_hist.parquet", b"rejected")
    result = assert_no_pending_finance_checkpoints(tmp_path, tmp_path / "database/housing.duckdb")
    assert result["checkpoint_receipts_checked"] == 1
    assert result["pending_runs_proven_committed"] == []


def test_pending_receipt_allowed_only_when_accepted_db_proves_run_commit(tmp_path):
    run = tmp_path / "output/refresh/integrated_refresh_accepted_before_exit"
    put(run / "finance_checkpoint.json", b'{"status":"pending_candidate_publication"}')
    database = tmp_path / "database/housing.duckdb"
    database.parent.mkdir()
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE SCHEMA metadata")
        connection.execute("CREATE TABLE metadata.transformation_publications(publication_id VARCHAR)")
        connection.execute("INSERT INTO metadata.transformation_publications VALUES (?)", [run.name])
    before = (run / "finance_checkpoint.json").read_bytes()
    result = assert_no_pending_finance_checkpoints(tmp_path, database)
    assert result["pending_runs_proven_committed"] == [run.name]
    assert (run / "finance_checkpoint.json").read_bytes() == before


def test_corrupt_pending_receipt_fails_closed(tmp_path):
    run = tmp_path / "output/refresh/integrated_refresh_bad_receipt"
    put(run / "finance_checkpoint.json", b'{"status":')
    with pytest.raises(RuntimeError, match="Pending finance checkpoint"):
        assert_no_pending_finance_checkpoints(tmp_path, tmp_path / "database/housing.duckdb")
