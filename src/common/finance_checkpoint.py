"""Restore generated finance inputs if their integrated candidate is rejected.

Raw archives and frozen Version A are never checkpointed or moved. Rejected
generated products remain under the ignored refresh run directory for review.
An accepted database commit keeps its matching generated files even if a later
CSV-mirror repair fails.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date
import hashlib
import json
from pathlib import Path
import shutil
import stat
from uuid import uuid4

import duckdb
import yaml


SHARED_METADATA = (
    "data_dictionary.csv", "data_catalog.csv", "data_catalog.xlsx",
    "docx_variable_requirements.csv", "proxy_methodology_assumptions.csv",
    "docx_variable_audit.csv", "docx_variable_audit.xlsx", "data_gap_analysis.csv",
    "data_gap_analysis.xlsx", "LA_Housing_Source_Tracker.xlsx", "source_discovery.csv",
    "source_coverage.csv", "system_inventory_summary.json", "system_source_inventory.csv",
    "system_storage_inventory.csv", "system_variable_inventory.csv",
    "analytical_dataset_inventory.csv", "estimate_inventory.csv",
)


def _inside(root: Path, path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(root) or resolved == root:
        raise ValueError(f"Finance generated path escapes the working project: {path}")
    # Reject aliases/reparse points before recursive copies or moves. The lexical
    # path is compared too so a link to another project subdirectory is unsafe.
    if resolved != path.absolute():
        raise ValueError(f"Finance generated path contains an alias: {path}")
    if path.exists():
        entries = [path]
        while entries:
            item = entries.pop()
            attrs = getattr(item.lstat(), "st_file_attributes", 0)
            if item.is_symlink() or attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                raise ValueError(f"Finance generated path contains a link: {item}")
            if not item.resolve().is_relative_to(root):
                raise ValueError(f"Finance generated descendant escapes project: {item}")
            if item.is_dir():
                entries.extend(item.iterdir())
    return resolved


def finance_generated_paths(root: Path, *, build_b: bool, build_c: bool, cutoff: str) -> list[Path]:
    root = Path(root).resolve()
    if not build_b and not build_c:
        return []
    if date.fromisoformat(cutoff).isoformat() != cutoff:
        raise ValueError("Finance cutoff must be YYYY-MM-DD")
    paths = [root / "metadata" / name for name in SHARED_METADATA]
    paths.append(root / "output/exports/variable_dictionary.csv")
    paths.append(root / "output/qa/raw_repository_completeness.csv")
    for version, enabled, filename in [("B", build_b, "version_b_monthly_hist.yaml"),
                                        ("C", build_c, "version_c_monthly_rt.yaml")]:
        if not enabled:
            continue
        settings = yaml.safe_load((root / "config" / filename).read_text(encoding="utf-8"))
        if not isinstance(settings, dict):
            raise ValueError("Finance configuration must be a mapping")
        if version == "B":
            for key in ["output_path", "lineage_output_path"]:
                path = _inside(root, root / settings[key])
                if path.parent != root / "data/final" or not path.name.startswith("housing_finance_monthly_hist") or path.suffix != ".parquet":
                    raise ValueError("Version B checkpoint requires dedicated generated monthly-history files")
                paths.append(path)
                if key == "output_path":
                    paths.append(path.with_suffix(".complete.json"))
        else:
            for key in ["output_root", "lineage_output_root"]:
                base = _inside(root, root / settings[key])
                if base.parent != root / "data/final" or not base.name.startswith("housing_finance_monthly_rt"):
                    raise ValueError("Version C checkpoint requires dedicated generated monthly-vintage directories")
                paths.append(base / f"information_cutoff_date={cutoff}")
        for key in ["build_manifest_path", "qa_summary_path", "qa_failures_path", "la_export_path", "la_export_template"]:
            if key not in settings:
                continue
            path = _inside(root, root / str(settings[key]).format(information_cutoff_date=cutoff))
            if not (path.parent == root / "metadata" and path.name == f"version_{version.lower()}_build_manifest.csv"
                    or path.parent == root / "output/qa" and path.name.startswith(f"version_{version.lower()}_")
                    or path.parent == root / "output/exports" and path.name.startswith(f"la_version_{version.lower()}_")):
                raise ValueError(f"Unexpected finance-generated sidecar path: {path}")
            paths.append(path)
    return sorted({_inside(root, path) for path in paths})


def _signature(path: Path):
    if not path.exists():
        return None
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    result = []
    for file in files:
        digest = hashlib.sha256()
        with file.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        result.append((str(file.relative_to(path)) if path.is_dir() else "", digest.hexdigest()))
    return result


class FinanceCheckpoint:
    def __init__(self, root: Path, run_dir: Path, paths: list[Path]):
        self.root = root
        self.run_dir = run_dir
        self.paths = paths
        self.committed = False
        self.entries = []

    def mark_committed(self):
        self.committed = True

    def _published(self):
        if self.committed:
            return True
        path = self.run_dir / "publication.json"
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8")).get("published") is True
        return False

    def snapshot(self):
        for path in self.paths:
            _inside(self.root, path)
            relative = path.relative_to(self.root)
            backup = _inside(self.root, self.run_dir / "finance_checkpoint" / relative)
            existed = path.exists()
            if existed:
                backup.parent.mkdir(parents=True, exist_ok=True)
                if path.is_dir():
                    shutil.copytree(path, backup)
                else:
                    shutil.copy2(path, backup)
            self.entries.append((path, backup, existed, _signature(path)))
        # Durable before the caller is allowed to write any generated output.
        # A killed process leaves this pending receipt for the next preflight.
        self._receipt("pending_candidate_publication", [])

    def finish(self):
        if self._published():
            return self._receipt("committed_outputs_retained", [])
        rejected = []
        for path, backup, existed, signature in reversed(self.entries):
            _inside(self.root, path)
            if _signature(path) == signature:
                continue
            if path.exists():
                destination = _inside(self.root, self.run_dir / "rejected" / path.relative_to(self.root))
                if destination.exists():
                    raise RuntimeError(f"Rejected finance output already exists; recovery requires review: {destination}")
                destination.parent.mkdir(parents=True, exist_ok=True)
                # Both absolute endpoints were checked within the workspace and
                # this exact allowlisted generated target before the move.
                path.rename(destination)
                rejected.append(str(destination.relative_to(self.root)))
            if existed:
                _inside(self.root, backup)
                path.parent.mkdir(parents=True, exist_ok=True)
                if backup.is_dir():
                    shutil.copytree(backup, path)
                else:
                    shutil.copy2(backup, path)
                if _signature(path) != signature:
                    raise RuntimeError(f"Finance checkpoint restoration did not match accepted bytes: {path}")
        return self._receipt("unaccepted_outputs_quarantined_accepted_inputs_restored", rejected)

    def _receipt(self, status, rejected):
        record = {"schema_version": 1, "run_id": self.run_dir.name,
                  "status": status, "database_committed": self._published(),
                  "checkpointed_paths": [str(p.relative_to(self.root)) for p in self.paths],
                  "checkpoint_entries": [
                      {"path": str(path.relative_to(self.root)),
                       "backup_path": str(backup.relative_to(self.root)),
                       "existed": existed, "accepted_files_sha256": signature}
                      for path, backup, existed, signature in self.entries
                  ],
                  "rejected_paths": rejected, "raw_archives_or_version_a_changed": False,
                  "attempt_pipeline_logs_retained": True}
        path = self.run_dir / "finance_checkpoint.json"
        temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
        try:
            temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return record


def assert_no_pending_finance_checkpoints(root: Path, database: Path) -> dict:
    """Block a new refresh from consuming unaccepted files after a hard exit.

    A pending/corrupt receipt is cleared only by operator recovery or proof in
    the ACCEPTED database's immutable publication history that this run already
    committed. Filesystem publication flags alone do not establish that proof.
    This preflight reads evidence; it never replays or rewrites checkpoints.
    """
    root = Path(root).resolve()
    receipts = sorted((root / "output/refresh").glob("integrated_refresh_*/finance_checkpoint.json"))
    pending = []
    completed = {"committed_outputs_retained", "unaccepted_outputs_quarantined_accepted_inputs_restored"}
    for path in receipts:
        _inside(root, path)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict):
                raise ValueError("Checkpoint receipt is not an object")
            if record.get("status") in completed:
                continue
        except (OSError, ValueError):
            pass
        pending.append(path)
    committed = set()
    if pending and Path(database).is_file():
        with duckdb.connect(str(database), read_only=True) as connection:
            exists = connection.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='metadata' AND table_name='transformation_publications'").fetchone()[0]
            if exists:
                committed = {row[0] for row in connection.execute("SELECT publication_id FROM metadata.transformation_publications").fetchall()}
    blocked = [path for path in pending if path.parent.name not in committed]
    if blocked:
        paths = ", ".join(str(path.relative_to(root)) for path in blocked)
        raise RuntimeError("Pending finance checkpoint may contain unaccepted generated files; recover the recorded accepted backups before refreshing. Accepted database publication history does not confirm these runs: " + paths)
    return {"checkpoint_receipts_checked": len(receipts),
            "pending_runs_proven_committed": [path.parent.name for path in pending]}


@contextmanager
def finance_generated_checkpoint(root: Path, run_dir: Path, *, build_b: bool, build_c: bool, cutoff: str):
    root = Path(root).resolve()
    run_dir = _inside(root, Path(run_dir).absolute())
    if not run_dir.is_relative_to(root / "output/refresh"):
        raise ValueError("Finance checkpoint run directory must be under output/refresh")
    paths = finance_generated_paths(root, build_b=build_b, build_c=build_c, cutoff=cutoff)
    checkpoint = FinanceCheckpoint(root, run_dir, paths)
    if not paths:
        yield checkpoint
        return
    run_dir.mkdir(parents=True, exist_ok=True)
    checkpoint.snapshot()
    try:
        yield checkpoint
    finally:
        checkpoint.finish()
