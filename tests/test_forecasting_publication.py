"""Publication copies declared evidence, never a database or an unreviewed file."""
import hashlib
import json
from pathlib import Path

import pytest

from scripts.publish_forecasting_evidence import publish


def fixture(root: Path, files: list[dict]) -> Path:
    config = root / "config.json"
    config.write_text(json.dumps({"as_of": "2026-12-10", "files": files}))
    return config


def test_missing_input_preserves_previously_published_file(tmp_path):
    target = tmp_path / "output/forecasting/current"
    target.mkdir(parents=True)
    (target / "results.csv").write_text("previous reviewed result\n")
    config = fixture(tmp_path, [{"source": "output/forecasting/missing.csv", "destination": "results.csv"}])
    with pytest.raises(ValueError, match="Missing or disallowed"):
        publish(tmp_path, config)
    assert (target / "results.csv").read_text() == "previous reviewed result\n"


@pytest.mark.parametrize("source,destination", [
    ("database/housing.duckdb", "data.csv"),
    ("output/forecasting/input.duckdb", "data.csv"),
    ("../outside.csv", "data.csv"),
    ("output/forecasting/result.csv", "../data.csv"),
])
def test_publication_rejects_database_and_path_escape(tmp_path, source, destination):
    config = fixture(tmp_path, [{"source": source, "destination": destination}])
    with pytest.raises(ValueError):
        publish(tmp_path, config)
    assert not (tmp_path / "output/forecasting/current").exists()


def test_evidence_copy_matches_manifest_checksum_and_preserves_identifiers(tmp_path):
    source = tmp_path / "output/forecasting/dated/result.csv"
    source.parent.mkdir(parents=True)
    content = b"geo_id,forecast\nZIP_00123,12.5\n"
    source.write_bytes(content)
    config = fixture(tmp_path, [{"source": source.relative_to(tmp_path).as_posix(), "destination": "results.csv", "role": "Current projections"}])
    result = publish(tmp_path, config)
    assert (result / "results.csv").read_bytes() == content
    manifest = json.loads((result / "publication_manifest.json").read_text())
    assert manifest["files"][0]["sha256"] == hashlib.sha256(content).hexdigest()
    assert manifest["native_stata_executed"] is False
