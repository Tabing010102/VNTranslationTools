#!/usr/bin/env python3
"""Reader for the original Maho x Roba game archives (data.dat, arc/*.dat, patch*.dat).

Archive layout (all integers little-endian):

  index  = u16 count, then count * 266-byte records
  record = name[256] (CP932, NUL padded), u16 flags (0xFFFF), u32 size, u32 offset

The index bytes are XORed with 0x80.  data.dat and arc/*.dat carry a stale
in-file index; the authoritative index for them is the matching ``*.lst``
stored inside arc/init.dat (data.dat -> data.lst, arc/bgm.dat -> bgm.lst ...).
patch*.dat, append0.dat and arc/init.dat itself use their in-file index.

Every stored file has its first 0x103 bytes XORed with the fixed key below;
the rest of the payload is stored as-is.  Scripts (.ks) are CP932 text.

Commands:
  list ARCHIVE [--game DIR]
  extract ARCHIVE DIRECTORY [--game DIR] [--ext .ks ...]
  export-scripts GAME_DIR DIRECTORY [--utf8 DIRECTORY] [--manifest FILE]
  pack DIRECTORY ARCHIVE [--ext .ks]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import sys


KEY = bytes.fromhex(
    "5d8cdd378f2a331cec3209c9481150f8945d91eaf1e69e0952326d7475f75245"
    "c4891749e9c083b0b30823a0ca992e59101411e4b6c486c93e0f44ca1b52145d"
    "235beadc1e60697d466bc967d9d3c5e1633ce5e360bde0a8de0153cb01489fd2"
    "0e54b62e1bb4d648de5db0053bb599a6cf627ce4e4ebb387e9c4431c2e9dbe45"
    "9fc33c4d068391674aa2562bc3b99fa36a73f31c70323243ddea902d1a71836d"
    "a67e097360ba84f4e12e42353fa8f04dbe3341e85b84c253b03381ebbea30848"
    "363cdb63d806e09d99550b014fc8a2ac73b0f0a26a14a0a9d09ee177b4e7cdd6"
    "09c13afba9b616c876a99a71e0f67bd1ca58452bf228362eef9f6a493cbcb5cf"
    "ce2cae"
)
RECORD_SIZE = 266
INDEX_MASK = 0x80

# Later sources override earlier ones when the same script name appears.
SCRIPT_SOURCES = ["data.dat", "append0.dat", "patch0.dat", "patch1.dat"]


def decrypt(data: bytes) -> bytes:
    head = bytes(b ^ k for b, k in zip(data[: len(KEY)], KEY))
    return head + data[len(KEY) :]


def encrypt(data: bytes) -> bytes:
    # The archive transform is XOR, so encryption is the same operation as
    # decryption.  Keeping the separate name makes the packer easier to
    # audit against the reader above.
    return decrypt(data)


def unmask(data: bytes) -> bytes:
    return bytes(b ^ INDEX_MASK for b in data)


def parse_index(blob: bytes) -> list[dict]:
    plain = unmask(blob)
    (count,) = struct.unpack_from("<H", plain, 0)
    if len(plain) < 2 + count * RECORD_SIZE:
        raise ValueError(f"index truncated: {count} records need {2 + count * RECORD_SIZE} bytes, got {len(plain)}")
    entries = []
    for i in range(count):
        rec = plain[2 + i * RECORD_SIZE : 2 + (i + 1) * RECORD_SIZE]
        raw_name = rec[:256].split(b"\0", 1)[0]
        flags, size, offset = struct.unpack_from("<HII", rec, 256)
        entries.append(
            {
                "name": raw_name.decode("cp932", errors="replace"),
                "raw_name": raw_name,
                "flags": flags,
                "size": size,
                "offset": offset,
            }
        )
    return entries


def read_embedded_index(path: Path) -> list[dict]:
    with path.open("rb") as f:
        head = f.read(2)
        (count,) = struct.unpack("<H", unmask(head))
        return parse_index(head + f.read(count * RECORD_SIZE))


def read_entry(path: Path, entry: dict) -> bytes:
    with path.open("rb") as f:
        f.seek(entry["offset"])
        data = f.read(entry["size"])
    if len(data) != entry["size"]:
        raise ValueError(f"{path.name}: {entry['name']} is truncated")
    return decrypt(data)


def find_game_dir(archive: Path) -> Path:
    for candidate in (archive.parent, archive.parent.parent):
        if (candidate / "arc" / "init.dat").is_file():
            return candidate
    raise FileNotFoundError(f"cannot locate arc/init.dat near {archive}; pass --game")


def load_lst_indexes(game_dir: Path) -> dict[str, list[dict]]:
    init = game_dir / "arc" / "init.dat"
    indexes = {}
    for entry in read_embedded_index(init):
        if entry["name"].lower().endswith(".lst"):
            indexes[entry["name"].lower()] = parse_index(read_entry(init, entry))
    return indexes


def archive_index(archive: Path, game_dir: Path | None = None) -> list[dict]:
    lst_name = archive.stem.lower() + ".lst"
    is_listed = archive.name.lower() == "data.dat" or archive.parent.name.lower() == "arc"
    if is_listed and archive.name.lower() != "init.dat":
        indexes = load_lst_indexes(game_dir or find_game_dir(archive))
        if lst_name in indexes:
            return indexes[lst_name]
    return read_embedded_index(archive)


def safe_name(name: str) -> str:
    name = name.replace("\\", "/").split("/")[-1]
    if name in ("", ".", ".."):
        raise ValueError(f"unsafe entry name: {name!r}")
    return name


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def command_list(archive: Path, game_dir: Path | None) -> None:
    entries = archive_index(archive, game_dir)
    for e in entries:
        print(f"{e['name']}\t{e['size']}\t{e['offset']}")
    print(f"entries={len(entries)} archive_size={archive.stat().st_size}")


def command_extract(archive: Path, output: Path, game_dir: Path | None, exts: list[str] | None) -> None:
    entries = archive_index(archive, game_dir)
    wanted = tuple(x.lower() for x in exts) if exts else None
    output.mkdir(parents=True, exist_ok=True)
    count = 0
    for e in entries:
        if wanted and not e["name"].lower().endswith(wanted):
            continue
        (output / safe_name(e["name"])).write_bytes(read_entry(archive, e))
        count += 1
    print(json.dumps({"archive": str(archive), "extracted": count, "directory": str(output)}, ensure_ascii=False, indent=2))


def command_export_scripts(game_dir: Path, output: Path, utf8_dir: Path | None, manifest_path: Path | None) -> int:
    collected: dict[str, dict] = {}
    for source in SCRIPT_SOURCES:
        archive = game_dir / source
        if not archive.is_file():
            continue
        for e in archive_index(archive, game_dir):
            if not e["name"].lower().endswith(".ks"):
                continue
            data = read_entry(archive, e)
            name = safe_name(e["name"])
            previous = collected.get(name.lower())
            collected[name.lower()] = {
                "name": name,
                "data": data,
                "source": source,
                "overrides": ([previous["source"]] + previous["overrides"]) if previous else [],
            }

    output.mkdir(parents=True, exist_ok=True)
    if utf8_dir:
        utf8_dir.mkdir(parents=True, exist_ok=True)
    records = []
    failures = []
    for key in sorted(collected):
        item = collected[key]
        (output / item["name"]).write_bytes(item["data"])
        try:
            text = item["data"].decode("cp932")
        except UnicodeDecodeError as exc:
            failures.append(f"{item['name']}: {exc}")
            text = None
        if utf8_dir and text is not None:
            (utf8_dir / item["name"]).write_bytes(text.encode("utf-8"))
        records.append(
            {
                "name": item["name"],
                "source": item["source"],
                "overrides": item["overrides"],
                "size": len(item["data"]),
                "sha256": sha256(item["data"]),
            }
        )

    summary = {
        "game_dir": str(game_dir),
        "scripts": len(records),
        "patched": sorted(r["name"] for r in records if r["overrides"]),
        "by_source": {s: sum(1 for r in records if r["source"] == s) for s in SCRIPT_SOURCES},
        "cp932_decode_failures": failures,
    }
    if manifest_path:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps({**summary, "files": records}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if failures else 0


def command_pack(directory: Path, archive: Path, extension: str) -> None:
    files = sorted(directory.glob("*" + extension), key=lambda p: p.name.lower())
    if not files:
        raise FileNotFoundError(f"no {extension} files found in {directory}")

    index_size = 2 + len(files) * RECORD_SIZE
    offset = index_size
    records = []
    payloads = []
    for path in files:
        raw_name = path.name.encode("cp932")
        if len(raw_name) >= 256:
            raise ValueError(f"archive name is too long: {path.name}")
        data = path.read_bytes()
        records.append((raw_name, 0xFFFF, len(data), offset))
        payloads.append(encrypt(data))
        offset += len(data)

    plain_index = bytearray(struct.pack("<H", len(records)))
    for raw_name, flags, size, entry_offset in records:
        plain_index.extend(raw_name.ljust(256, b"\0"))
        plain_index.extend(struct.pack("<HII", flags, size, entry_offset))

    if len(plain_index) != index_size:
        raise AssertionError("internal archive index size mismatch")

    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(bytes(b ^ INDEX_MASK for b in plain_index) + b"".join(payloads))
    # Read the result back through the normal parser so malformed indexes are
    # rejected immediately instead of only being discovered in-game.
    entries = read_embedded_index(archive)
    for entry, path in zip(entries, files):
        if entry["name"] != path.name or read_entry(archive, entry) != path.read_bytes():
            raise ValueError(f"packed entry failed validation: {path.name}")
    print(json.dumps({"entries": len(entries), "archive": str(archive), "size": archive.stat().st_size}, ensure_ascii=False, indent=2))


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("list")
    p.add_argument("archive", type=Path)
    p.add_argument("--game", type=Path)
    p = sub.add_parser("extract")
    p.add_argument("archive", type=Path)
    p.add_argument("directory", type=Path)
    p.add_argument("--game", type=Path)
    p.add_argument("--ext", action="append", help="only extract names ending with this suffix (repeatable)")
    p = sub.add_parser("export-scripts")
    p.add_argument("game_dir", type=Path)
    p.add_argument("directory", type=Path)
    p.add_argument("--utf8", type=Path, help="also write UTF-8 copies here")
    p.add_argument("--manifest", type=Path)
    p = sub.add_parser("pack")
    p.add_argument("directory", type=Path)
    p.add_argument("archive", type=Path)
    p.add_argument("--ext", default=".ks")
    args = parser.parse_args()

    if args.command == "list":
        command_list(args.archive, args.game)
    elif args.command == "extract":
        command_extract(args.archive, args.directory, args.game, args.ext)
    elif args.command == "export-scripts":
        return command_export_scripts(args.game_dir, args.directory, args.utf8, args.manifest)
    elif args.command == "pack":
        command_pack(args.directory, args.archive, args.ext)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
