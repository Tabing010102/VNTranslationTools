"""Prepare raw XP3 segments for the in-process Mercuria filter batch DLL.

The archive entries are decompressed here, but the Mercuria extraction filter
is deliberately not applied.  ``merc_filter_batch.dll`` applies the real
filter inside the running game process.
"""

from __future__ import annotations

import argparse
import json
import mmap
import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import krkr_xp3 as xp3  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("xp3", type=Path, help="protected XP3 archive")
    parser.add_argument("batch", type=Path, help="filter_batch.bin output")
    parser.add_argument("manifest", type=Path, help="JSON manifest output")
    parser.add_argument(
        "--extensions",
        default=".ks,.tjs,.csv,.txt",
        help="comma-separated file extensions to include",
    )
    args = parser.parse_args()
    extensions = tuple(x.strip().lower() for x in args.extensions.split(",") if x.strip())

    selected: list[tuple[object, bytes]] = []
    with args.xp3.open("rb") as fp:
        with mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ) as data:
            entries = xp3.parse_xp3(data, show_log=False)
            for entry in entries:
                if not entry.name or "protected archive" in entry.name.lower():
                    continue
                if not entry.name.lower().endswith(extensions):
                    continue
                if not entry.segms or len(entry.segms) != 1 or not entry.adlr:
                    continue
                segment = entry.segms[0]
                raw = data[segment.offset : segment.offset + segment.zsize]
                if (segment.flags & xp3.TVP_XP3_SEGM_ENCODE_METHOD_MASK) == xp3.TVP_XP3_SEGM_ENCODE_ZLIB:
                    raw = zlib.decompress(raw)
                selected.append((entry, bytes(raw)))

    args.batch.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest = []
    with args.batch.open("wb") as output:
        output.write(b"MERCFLT1")
        output.write(struct.pack("<I", len(selected)))
        for case_id, (entry, raw) in enumerate(selected):
            file_hash = entry.adlr.hash
            output.write(struct.pack("<IIQI", case_id, file_hash, 0, len(raw)))
            output.write(raw)
            manifest.append(
                {
                    "id": case_id,
                    "name": entry.name,
                    "hash": f"0x{file_hash:08x}",
                    "size": len(raw),
                }
            )

    args.manifest.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"cases={len(selected)} batch_bytes={args.batch.stat().st_size}")


if __name__ == "__main__":
    main()
