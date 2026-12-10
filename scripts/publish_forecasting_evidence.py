"""Copy the explicit current-result allowlist into the Git-visible evidence folder.

This publishes already verified results. It never refreshes sources, estimates a
model, changes DuckDB, or copies raw inputs/database snapshots into Git.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def publish(root: Path, config_path: Path | None = None, only: list[str] | None = None) -> Path:
    root = root.resolve()
    config_path = config_path or root / "config/forecasting_publication.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    destination = root / "output/forecasting/current"
    records = []
    names = set()
    sources = {}
    for item in config["files"]:
        name, relative = item["destination"], item["source"]
        if (
            not isinstance(name, str)
            or any(character in name for character in "/\\:")
            or Path(name).name != name
            or name in names
            or name == "publication_manifest.json"
            or Path(name).suffix not in {".csv", ".json"}
        ):
            raise ValueError(f"Invalid or duplicate publication destination: {name}")
        names.add(name)
        if not isinstance(relative, str) or "\\" in relative or ".." in Path(relative).parts:
            raise ValueError("Invalid publication source path")
        source = (root / relative).resolve()
        if not source.is_relative_to(root):
            raise ValueError("Publication source escapes the working project")
        allowed_metadata = {"metadata/source_refresh_status.csv", "metadata/source_coverage.csv"}
        if not (relative.startswith("output/forecasting/") or relative in allowed_metadata):
            raise ValueError("Only declared forecasting evidence and source status may be published")
        if source.suffix not in {".csv", ".json"}:
            raise ValueError(f"Missing or disallowed publication source: {relative}")
        sources[name] = source
    selected = names if only is None else set(only)
    if only is not None and (not selected or len(selected) != len(only) or selected - names):
        raise ValueError("--only must contain unique configured publication destination names")
    if not destination.resolve().is_relative_to(root):
        raise ValueError("Publication destination escapes the working project")
    if destination.exists():
        unexpected = {p.name for p in destination.iterdir()} - names - {"publication_manifest.json"}
        if unexpected:
            raise ValueError(f"Unreviewed files in the publication directory: {sorted(unexpected)}")
    previous = None
    retained = {}
    if only is not None:
        manifest_path = destination / "publication_manifest.json"
        if not manifest_path.resolve().is_relative_to(destination.resolve()):
            raise ValueError("Prior publication manifest escapes the publication directory")
        try:
            previous_bytes = manifest_path.read_bytes()
            previous = json.loads(previous_bytes)
        except (OSError, ValueError) as exc:
            raise ValueError("Selective publication requires a valid prior publication manifest") from exc
        if not isinstance(previous, dict) or not isinstance(previous.get("files"), list):
            raise ValueError("Selective publication requires a valid prior publication manifest")
        prior_records = {}
        for record in previous["files"]:
            if not isinstance(record, dict) or not isinstance(record.get("destination"), str):
                raise ValueError("Invalid prior publication manifest record")
            name = record["destination"]
            if name not in names or name in prior_records:
                raise ValueError(f"Unconfigured or duplicate prior publication destination: {name}")
            prior_records[name] = record
        for item in config["files"]:
            name = item["destination"]
            if name in selected:
                continue
            record = prior_records.get(name)
            if record is None or record.get("source") != item["source"]:
                raise ValueError(f"Missing or mismatched retained publication record: {name}")
            published = destination / name
            if (
                not published.resolve().is_relative_to(destination.resolve())
                or not published.is_file()
                or published.stat().st_size != record.get("bytes")
                or sha(published) != record.get("sha256")
            ):
                raise ValueError(f"Missing or corrupt retained publication file: {name}")
            retained[name] = record
    for item in config["files"]:
        name = item["destination"]
        if name in selected:
            source = sources[name]
            if not source.is_file():
                raise ValueError(f"Missing or disallowed publication source: {item['source']}")
            records.append(item | {"sha256": sha(source), "bytes": source.stat().st_size})
        else:
            records.append(retained[name])
    manifest = {
        "as_of": config["as_of"],
        "policy": "Reviewed research outputs; source observations and databases are not distributed",
        "reproduce": "python run_final_forecasting.py --stage all; python run_model_scorecard.py; python scripts/publish_forecasting_evidence.py",
        "native_stata_executed": False,
        "interpretation": "Current adoption follows frozen validation ranking; post-gap accuracy is mixed. See docs/forecasting_assumptions_and_failures.md.",
        "files": records,
    }
    if previous is not None:
        selected_names = [item["destination"] for item in records if item["destination"] in selected]
        command = "python scripts/publish_forecasting_evidence.py --only " + " ".join(selected_names)
        manifest = previous | {
            "as_of": config["as_of"],
            "files": records,
            "publication_mode": "selective",
            "selected_destinations": selected_names,
            "previous_manifest_sha256": hashlib.sha256(previous_bytes).hexdigest(),
            "previous_publication_as_of": previous.get("as_of"),
            "previous_reproduce": previous.get("reproduce"),
            "reproduce": (
                "Provision the selected records' source files and retain the prior published evidence, "
                "then run: " + command + ". Unselected inputs are not reread; retained published "
                "files are verified against their prior manifest. This command does not refresh "
                "data or rerun models."
            ),
        }
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".publish_forecasts_", dir=destination.parent) as temporary:
        staged = Path(temporary)
        for item in records:
            if item["destination"] not in selected:
                continue
            shutil.copyfile(sources[item["destination"]], staged / item["destination"])
            if (
                sha(staged / item["destination"]) != item["sha256"]
                or (staged / item["destination"]).stat().st_size != item["bytes"]
            ):
                raise ValueError("Evidence changed during publication")
        (staged / "publication_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        destination.mkdir(exist_ok=True)
        for file in staged.iterdir():
            file.replace(destination / file.name)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--only", nargs="+", metavar="DESTINATION", help="Publish only these configured destinations; verify and retain all other published evidence")
    args = parser.parse_args()
    print(publish(args.root, only=args.only))
