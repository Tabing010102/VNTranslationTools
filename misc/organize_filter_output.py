"""Restore filter-batch output files to their original archive paths."""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path, help="filter_batch_out directory")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()

    if args.destination.exists():
        shutil.rmtree(args.destination)
    args.destination.mkdir(parents=True)

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    for item in manifest:
        source = args.output / f"{item['id']:08d}.bin"
        target = args.destination / Path(item["name"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)

    print(f"written={len(manifest)} destination={args.destination}")


if __name__ == "__main__":
    main()
