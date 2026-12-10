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


def publish(root: Path, config_path: Path | None = None) -> Path:
    root = root.resolve()
    config_path = config_path or root / "config/forecasting_publication.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    destination = root / "output/forecasting/current"
    records = []
    names = set()
    for item in config["files"]:
        name, relative = item["destination"], item["source"]
        if Path(name).name != name or name in names or Path(name).suffix not in {".csv", ".json"}:
            raise ValueError(f"Invalid or duplicate publication destination: {name}")
        names.add(name)
        source = (root / relative).resolve()
        if not source.is_relative_to(root):
            raise ValueError("Publication source escapes the working project")
        allowed_metadata = {"metadata/source_refresh_status.csv", "metadata/source_coverage.csv"}
        if not (relative.startswith("output/forecasting/") or relative in allowed_metadata):
            raise ValueError("Only declared forecasting evidence and source status may be published")
        if source.suffix not in {".csv", ".json"} or not source.is_file():
            raise ValueError(f"Missing or disallowed publication source: {relative}")
        records.append(item | {"sha256": sha(source), "bytes": source.stat().st_size})
    if destination.exists():
        unexpected = {p.name for p in destination.iterdir()} - names - {"publication_manifest.json"}
        if unexpected:
            raise ValueError(f"Unreviewed files in the publication directory: {sorted(unexpected)}")
    manifest = {
        "as_of": config["as_of"],
        "policy": "Reviewed research outputs; source observations and databases are not distributed",
        "reproduce": "python run_final_forecasting.py --stage all; python scripts/publish_forecasting_evidence.py",
        "native_stata_executed": False,
        "interpretation": "Current adoption follows frozen validation ranking; post-gap accuracy is mixed. See docs/forecasting_assumptions_and_failures.md.",
        "files": records,
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".publish_forecasts_", dir=destination.parent) as temporary:
        staged = Path(temporary)
        for item in records:
            shutil.copyfile(root / item["source"], staged / item["destination"])
            if sha(staged / item["destination"]) != item["sha256"]:
                raise ValueError("Evidence changed during publication")
        (staged / "publication_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        destination.mkdir(exist_ok=True)
        for file in staged.iterdir():
            file.replace(destination / file.name)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    print(publish(args.root))
