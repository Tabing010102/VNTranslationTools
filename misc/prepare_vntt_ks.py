"""Create a VNTT input tree containing only Kirikiri .ks files."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()

    if args.destination.exists():
        shutil.rmtree(args.destination)
    for source in args.source.rglob("*.ks"):
        target = args.destination / source.relative_to(args.source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    print(f"ks_files={sum(1 for _ in args.destination.rglob('*.ks'))}")


if __name__ == "__main__":
    main()
