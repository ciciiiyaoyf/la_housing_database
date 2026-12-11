from __future__ import annotations

import csv
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from src.housing_finance_monthly.pipeline import verify_version_a_freeze


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "metadata/version_a_freeze_manifest.csv"
BENCHMARK = "data/final/housing_finance_benchmark.parquet"


def test_version_a_clone(tmp_path: Path) -> None:
    """The corrective commit supplies every frozen byte on all checkout policies."""
    git = shutil.which("git")
    if git is None:
        pytest.skip("Git is required to exercise the clone contract")

    with (PROJECT_ROOT / MANIFEST).open(encoding="utf-8", newline="") as handle:
        frozen = list(csv.DictReader(handle))
    payloads = {
        row["relative_path"]: (PROJECT_ROOT / row["relative_path"]).read_bytes()
        for row in frozen
    }
    assert BENCHMARK in payloads
    text_paths = [relative for relative in payloads if relative != BENCHMARK]
    repository = tmp_path / "source"
    repository.mkdir()
    for relative in text_paths:
        target = repository / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payloads[relative])
    shutil.copyfile(PROJECT_ROOT / MANIFEST, repository / MANIFEST)
    ignore_lines = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    benchmark_exception = f"!{BENCHMARK}"
    assert ignore_lines.count(benchmark_exception) == 1
    (repository / ".gitignore").write_text(
        "\n".join(line for line in ignore_lines if line != benchmark_exception) + "\n",
        encoding="utf-8",
    )

    environment = {
        key: value for key, value in os.environ.items()
        if key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}
    }
    environment.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_COUNT": "0",
    })

    def run_git(
        *arguments: str, cwd: Path = repository, autocrlf: str = "true",
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        result = subprocess.run(
            [
                git,
                "-c", f"safe.directory={cwd.as_posix()}",
                "-c", f"core.autocrlf={autocrlf}",
                "-c", "core.safecrlf=false",
                "-c", "user.name=Version A clone test",
                "-c", "user.email=version-a-test@example.invalid",
                "-c", "commit.gpgsign=false",
                *arguments,
            ],
            cwd=cwd, env=environment, check=False, capture_output=True,
        )
        if check:
            assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
        return result

    run_git("init", "--quiet")
    run_git("add", "--", ".gitignore", MANIFEST, *text_paths)
    # Reproduce the previous LF-normalized Git index while the maintained
    # working files still have their exact accepted CRLF or mixed endings.
    for relative in text_paths:
        assert run_git("show", f":{relative}").stdout == payloads[relative].replace(b"\r\n", b"\n")
    run_git("commit", "--quiet", "-m", "Previous normalized freeze inputs")

    existing = tmp_path / "existing_mac"
    run_git(
        "clone", "--quiet", "--local", "--no-hardlinks", "source", existing.name,
        cwd=tmp_path, autocrlf="false",
    )
    old_benchmark = existing / BENCHMARK
    old_benchmark.parent.mkdir(parents=True, exist_ok=True)
    old_benchmark.write_bytes(b"older local benchmark retained for review")
    backup = existing / "output/archive/version_a_before_git/test" / old_benchmark.name
    backup.parent.mkdir(parents=True)
    shutil.copy2(old_benchmark, backup)
    raw_sample = existing / "data/raw/example/provider.csv"
    raw_sample.parent.mkdir(parents=True)
    raw_sample.write_bytes(b"original archived test input\r\n")
    assert run_git("status", "--porcelain", cwd=existing, autocrlf="false").stdout == b""

    shutil.copyfile(PROJECT_ROOT / ".gitattributes", repository / ".gitattributes")
    shutil.copyfile(PROJECT_ROOT / ".gitignore", repository / ".gitignore")
    benchmark = repository / BENCHMARK
    benchmark.parent.mkdir(parents=True, exist_ok=True)
    benchmark.write_bytes(payloads[BENCHMARK])
    assert run_git("check-ignore", "--no-index", "-q", "--", BENCHMARK, check=False).returncode == 1
    for relative in (
        "data/final/unrelated.parquet", "data/raw/unrelated.csv", "database/unrelated.duckdb",
    ):
        assert run_git("check-ignore", "--no-index", "-q", "--", relative, check=False).returncode == 0

    run_git("add", "--", ".gitattributes", ".gitignore", BENCHMARK)
    # An attributes-only commit is insufficient: the accepted text bytes must
    # also replace the old LF-normalized blobs in the corrective commit.
    run_git("add", "--renormalize", "--", *text_paths)
    for row in frozen:
        staged = run_git("show", f":{row['relative_path']}").stdout
        assert hashlib.sha256(staged).hexdigest() == row["sha256"], row["relative_path"]
    run_git("commit", "--quiet", "-m", "Preserve and include all frozen inputs")

    # Follow the documented backup-then-pull procedure for an existing Mac
    # checkout that still has an older ignored benchmark at the target path.
    run_git("pull", "--quiet", "--ff-only", cwd=existing, autocrlf="false")
    migrated = verify_version_a_freeze(root=existing)
    assert len(migrated) == len(frozen)
    assert migrated["status"].eq("pass").all()
    assert backup.read_bytes() == b"older local benchmark retained for review"
    assert raw_sample.read_bytes() == b"original archived test input\r\n"
    assert run_git("status", "--porcelain", cwd=existing, autocrlf="false").stdout == b""

    for policy in ("false", "input", "true"):
        checkout = tmp_path / f"clone_{policy}"
        run_git(
            "clone", "--quiet", "--local", "--no-hardlinks",
            "source", checkout.name,
            cwd=tmp_path, autocrlf=policy,
        )
        result = verify_version_a_freeze(root=checkout)
        assert len(result) == len(frozen)
        assert result["status"].eq("pass").all(), f"core.autocrlf={policy}"
        assert run_git("status", "--porcelain", cwd=checkout, autocrlf=policy).stdout == b""
