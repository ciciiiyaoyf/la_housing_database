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


def published_pair(root: Path):
    selected = root / "output/forecasting/dated/result.csv"
    unrelated = root / "metadata/source_refresh_status.csv"
    selected.parent.mkdir(parents=True)
    unrelated.parent.mkdir(parents=True)
    selected.write_text("geo_id,value\nZIP_00123,12.5\n")
    unrelated.write_text("source,status\nreviewed,accepted\n")
    items = [
        {"source": unrelated.relative_to(root).as_posix(), "destination": "source_status.csv", "role": "Reviewed source status"},
        {"source": selected.relative_to(root).as_posix(), "destination": "results.csv", "role": "Current projections"},
    ]
    config = fixture(root, items)
    target = publish(root, config)
    return config, target, selected, unrelated, items


@pytest.mark.parametrize("unrelated_state", ["changed", "missing"])
def test_selective_publish_keeps_reviewed_evidence_without_reading_unrelated_inputs(tmp_path, monkeypatch, unrelated_state):
    config, target, selected, unrelated, items = published_pair(tmp_path)
    previous = json.loads((target / "publication_manifest.json").read_text())
    previous_bytes = (target / "source_status.csv").read_bytes()
    previous_manifest_bytes = (target / "publication_manifest.json").read_bytes()
    if unrelated_state == "missing":
        unrelated.unlink()
    else:
        unrelated.write_text("source,status\nchanged,not reviewed\n")
    selected.write_text("geo_id,value\nZIP_00123,13.5\n")
    extra = selected.with_name("scorecard.csv")
    extra.write_text("model,rmse\nBVAR,0.1\n")
    items.insert(0, {"source": extra.relative_to(tmp_path).as_posix(), "destination": "scorecard.csv"})
    # A retained record keeps its original description/provenance as well as its hash.
    items[1]["role"] = "A new label not applied to retained evidence"
    fixture(tmp_path, items)
    original_read_bytes = Path.read_bytes

    def checked_read_bytes(path):
        if path == unrelated:
            raise AssertionError("Selective publication must not read an unselected input")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", checked_read_bytes)
    assert publish(tmp_path, config, only=["results.csv", "scorecard.csv"]) == target
    current = json.loads((target / "publication_manifest.json").read_text())
    assert [item["destination"] for item in current["files"]] == [item["destination"] for item in items]
    assert current["files"][1] == previous["files"][0]
    assert (target / "source_status.csv").read_bytes() == previous_bytes
    assert (target / "results.csv").read_bytes() == selected.read_bytes()
    assert (target / "scorecard.csv").read_bytes() == extra.read_bytes()
    assert current["previous_manifest_sha256"] == hashlib.sha256(previous_manifest_bytes).hexdigest()
    assert current["native_stata_executed"] is False
    assert "--only scorecard.csv results.csv" in current["reproduce"]
    assert current["previous_reproduce"] == previous["reproduce"]


@pytest.mark.parametrize("damage", ["same_length_tamper", "missing"])
def test_selective_publish_rejects_damaged_retained_evidence_before_writing(tmp_path, damage):
    config, target, selected, _, _ = published_pair(tmp_path)
    selected.write_text("new selected output\n")
    original_result = (target / "results.csv").read_bytes()
    original_manifest = (target / "publication_manifest.json").read_bytes()
    retained = target / "source_status.csv"
    if damage == "missing":
        retained.unlink()
    else:
        retained.write_bytes(retained.read_bytes().replace(b"accepted", b"rejected"))
    before = {p.name: p.read_bytes() for p in target.iterdir()}
    with pytest.raises(ValueError, match="Missing or corrupt retained"):
        publish(tmp_path, config, only=["results.csv"])
    assert {p.name: p.read_bytes() for p in target.iterdir()} == before
    assert (target / "results.csv").read_bytes() == original_result
    assert (target / "publication_manifest.json").read_bytes() == original_manifest


@pytest.mark.parametrize("problem", ["new_unselected", "changed_source", "unexpected_file", "no_manifest", "corrupt_manifest"])
def test_selective_publish_requires_complete_matching_prior_evidence(tmp_path, problem):
    config, target, selected, _, items = published_pair(tmp_path)
    selected.write_text("new selected output\n")
    if problem == "new_unselected":
        items.append({"source": "output/forecasting/not_present.csv", "destination": "new.csv"})
        fixture(tmp_path, items)
    elif problem == "changed_source":
        items[0]["source"] = "metadata/source_coverage.csv"
        fixture(tmp_path, items)
    elif problem == "unexpected_file":
        (target / "unreviewed.csv").write_text("unreviewed\n")
    elif problem == "no_manifest":
        (target / "publication_manifest.json").unlink()
    else:
        (target / "publication_manifest.json").write_text("{invalid json")
    before = {p.name: p.read_bytes() for p in target.iterdir()}
    with pytest.raises(ValueError):
        publish(tmp_path, config, only=["results.csv"])
    assert {p.name: p.read_bytes() for p in target.iterdir()} == before


@pytest.mark.parametrize("only", [[], ["unknown.csv"], ["results.csv", "results.csv"], ["../results.csv"]])
def test_selective_publish_rejects_invalid_selection(tmp_path, only):
    config, target, _, _, _ = published_pair(tmp_path)
    before = {p.name: p.read_bytes() for p in target.iterdir()}
    with pytest.raises(ValueError, match="unique configured"):
        publish(tmp_path, config, only=only)
    assert {p.name: p.read_bytes() for p in target.iterdir()} == before


def test_selective_publish_validates_unselected_source_path_without_loading_it(tmp_path):
    config, target, _, _, items = published_pair(tmp_path)
    items[0]["source"] = "output/forecasting/../../outside.csv"
    fixture(tmp_path, items)
    before = {p.name: p.read_bytes() for p in target.iterdir()}
    with pytest.raises(ValueError, match="source path"):
        publish(tmp_path, config, only=["results.csv"])
    assert {p.name: p.read_bytes() for p in target.iterdir()} == before


def test_publication_manifest_name_is_reserved(tmp_path):
    config = fixture(tmp_path, [{"source": "output/forecasting/result.json", "destination": "publication_manifest.json"}])
    with pytest.raises(ValueError, match="Invalid or duplicate"):
        publish(tmp_path, config)
