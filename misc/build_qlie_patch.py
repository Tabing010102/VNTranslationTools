#!/usr/bin/env python3
"""Build a higher-numbered QLIE patch pack containing translated scripts.

The game already has data0.pack through data8.pack.  This tool creates a
stand-alone data9.pack containing the pack key entry and only the translated
.s scripts.  It is intentionally separate from qlie_v3.py's full-pack
repacker so the original archives remain untouched.
"""

from __future__ import annotations

import argparse
import json
import shutil
import struct
import subprocess
import sys
from collections import Counter
from pathlib import Path


TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from qlie_v3 import (  # noqa: E402
    _crypt_flavor2,
    _encrypt_name,
    build_hash_trailer,
    parse_pack,
    qlie_hash,
)


PACK_PRIORITY = (8, 7, 6, 4)

# VNTextPatch writes characters that don't exist in SJIS as "tunnel" codes: an SJIS lead byte followed by a low
# byte below 0x40, whose position indexes the character list in sjis_ext.bin. Its layout uses the low bytes
# 0x01-0x3F except \t \n \r, space and ','. QLIE strips trailing bytes <= 0x20 from script lines (Delphi's Trim()),
# which breaks lines ending in such a code, so the patch is converted to a layout that only uses 0x21-0x3F
# (except ','). It must match SjisTunnelEncoding in tools/VNTranslationTools/VNTextProxy.
VNTT_TUNNEL_LOW_BYTES = [b for b in range(0x01, 0x40) if b not in b"\t\n\r ,"]
PATCH_TUNNEL_LOW_BYTES = [b for b in range(0x21, 0x40) if b not in b","]
TUNNEL_HIGH_BYTE_COUNT = 0x3B
VNTT_TUNNEL_LOW_INDEX = {b: i for i, b in enumerate(VNTT_TUNNEL_LOW_BYTES)}


def is_sjis_lead_byte(byte: int) -> bool:
    return 0x81 <= byte <= 0x9F or 0xE0 <= byte <= 0xFC


def tunnel_high_byte(index: int) -> int:
    return 0x81 + index if index < 0x1F else 0xE0 + (index - 0x1F)


def tunnel_high_index(byte: int) -> int:
    return byte - 0x81 if byte < 0xA0 else 0x1F + (byte - 0xE0)


def has_legacy_tunnel_codes(data: bytes) -> bool:
    """True if the script contains tunnel codes with low bytes below 0x21 (VNTextPatch's original layout).

    A VNTextPatch built with the new layout (e.g. from the qlie_v1277 branch) never writes those, while the
    original layout always does: the first tunneled character gets the code 81 01.
    """
    pos = 0
    while pos + 1 < len(data):
        if is_sjis_lead_byte(data[pos]):
            if data[pos + 1] < PATCH_TUNNEL_LOW_BYTES[0]:
                return True
            pos += 2
        else:
            pos += 1
    return False


def convert_tunnel_layout(data: bytes, mapping_count: int) -> bytes:
    """Convert VNTextPatch's tunnel codes to the layout used by the patch's winmm.dll."""
    output = bytearray()
    pos = 0
    while pos < len(data):
        byte = data[pos]
        if not is_sjis_lead_byte(byte) or pos + 1 >= len(data):
            output.append(byte)
            pos += 1
            continue

        low = data[pos + 1]
        if low >= 0x40:
            output += data[pos : pos + 2]
        else:
            low_index = VNTT_TUNNEL_LOW_INDEX.get(low)
            index = (
                tunnel_high_index(byte) * len(VNTT_TUNNEL_LOW_BYTES) + low_index
                if low_index is not None
                else mapping_count
            )
            if index >= mapping_count:
                raise ValueError(
                    f"byte pair {byte:02X} {low:02X} at offset {pos} is not a valid tunnel code"
                )
            high_index, low_index = divmod(index, len(PATCH_TUNNEL_LOW_BYTES))
            output += bytes(
                (tunnel_high_byte(high_index), PATCH_TUNNEL_LOW_BYTES[low_index])
            )
        pos += 2
    return bytes(output)


def normalize_relative(path: Path) -> str:
    return path.as_posix().replace("/", "\\").casefold()


def find_json_root(path: Path) -> Path:
    path = path.resolve()
    if any(path.glob("*.json")):
        return path
    nested = path / "vntt_json"
    if nested.is_dir():
        return nested
    raise FileNotFoundError(f"no JSON files found under {path}")


def find_pack_root(root: Path, number: int) -> Path:
    candidates = sorted((root / "tmp" / f"arc_data{number}").glob("data*~.pack"))
    if not candidates:
        raise FileNotFoundError(
            f"missing extracted source for data{number}.pack under tmp/arc_data{number}"
        )
    return candidates[0]


def entry_map(pack_path: Path) -> dict[str, object]:
    info = parse_pack(pack_path)
    result: dict[str, object] = {}
    for entry in info.entries:
        result.setdefault(entry.name.casefold(), entry)
    return result


def run_insert(
    vntt: Path,
    source: Path,
    translation: Path,
    output: Path,
    sjis_ext_path: Path,
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        [
            str(vntt),
            "insertlocal",
            str(source),
            str(translation),
            str(output),
            str(sjis_ext_path),
        ],
        cwd=str(vntt.parent),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if completed.returncode != 0 or not output.is_file():
        stdout = completed.stdout.decode(errors="replace")
        stderr = completed.stderr.decode(errors="replace")
        raise RuntimeError(
            "VNTextPatch insertlocal failed for "
            f"{translation}\nexit={completed.returncode}\n{stdout}\n{stderr}"
        )


def build_patch(
    root: Path,
    translations: Path,
    output: Path,
    work: Path,
    vntt: Path,
    fkey_path: Path,
    template_path: Path,
    sjis_ext_path: Path,
    overrides: Path | None = None,
) -> dict:
    json_root = find_json_root(translations)
    vntt = vntt.resolve()
    fkey_path = fkey_path.resolve()
    template_path = template_path.resolve()
    work = work.resolve()
    sjis_ext_path = sjis_ext_path.resolve()

    pack_roots = {number: find_pack_root(root, number) for number in PACK_PRIORITY}
    original_pack_paths = {
        number: root / "install" / "GameData" / f"data{number}.pack"
        for number in PACK_PRIORITY
    }
    pack_entries = {
        number: entry_map(original_pack_paths[number]) for number in PACK_PRIORITY
    }

    assignments: list[tuple[int, Path, Path, object]] = []
    missing: list[str] = []
    for translation in sorted(json_root.rglob("*.json")):
        relative_json = translation.relative_to(json_root)
        relative_script = relative_json.with_suffix(".s")
        relative_key = normalize_relative(relative_script)
        selected = None
        for number in PACK_PRIORITY:
            source = pack_roots[number] / relative_script
            if source.is_file():
                entry = pack_entries[number].get(relative_key)
                if entry is None:
                    raise RuntimeError(
                        f"script exists but pack index entry is missing: {source}"
                    )
                selected = (number, source, translation, entry)
                break
        if selected is None:
            missing.append(str(relative_script))
        else:
            assignments.append(selected)

    if missing:
        raise FileNotFoundError(
            "translated scripts were not found in extracted packs:\n"
            + "\n".join(missing[:20])
        )

    # Non-script files copied into the patch as-is (e.g. misc\configdefault.txt).
    # They replace the file of the same name from the original packs.
    override_files: list[tuple[Path, object]] = []
    if overrides is not None and overrides.is_dir():
        translated_keys = {
            normalize_relative(translation.relative_to(json_root).with_suffix(".s"))
            for _number, _source, translation, _entry in assignments
        }
        for source in sorted(p for p in overrides.rglob("*") if p.is_file()):
            relative_key = normalize_relative(source.relative_to(overrides))
            if relative_key in translated_keys:
                raise RuntimeError(f"override collides with a translated script: {source}")
            entry = next(
                (
                    pack_entries[number][relative_key]
                    for number in PACK_PRIORITY
                    if relative_key in pack_entries[number]
                ),
                None,
            )
            if entry is None:
                raise FileNotFoundError(f"override has no counterpart in the original packs: {source}")
            override_files.append((source, entry))

    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    sjis_ext_path.parent.mkdir(parents=True, exist_ok=True)
    if sjis_ext_path.exists():
        sjis_ext_path.unlink()
    staged: list[tuple[int, Path, object]] = []
    for number, source, translation, entry in assignments:
        relative_script = translation.relative_to(json_root).with_suffix(".s")
        target = work / relative_script
        run_insert(vntt, source, translation, target, sjis_ext_path)
        staged.append((number, target, entry))

    # Every script has been inserted now, so sjis_ext.bin holds the complete character list
    mapping_count = (
        sjis_ext_path.stat().st_size // 2 if sjis_ext_path.exists() else 0
    )
    tunnel_limit = TUNNEL_HIGH_BYTE_COUNT * len(PATCH_TUNNEL_LOW_BYTES)
    if mapping_count > tunnel_limit:
        raise RuntimeError(
            f"{mapping_count} characters need tunneling, but the layout only has room for {tunnel_limit}"
        )
    convert_tunnels = any(
        has_legacy_tunnel_codes(target.read_bytes()) for _number, target, _entry in staged
    )
    for _number, target, _entry in staged if convert_tunnels else []:
        try:
            target.write_bytes(convert_tunnel_layout(target.read_bytes(), mapping_count))
        except ValueError as error:
            raise RuntimeError(f"{target}: {error}") from None

    template = parse_pack(template_path)
    key_entry = next(
        entry for entry in template.entries if "pack_keyfile" in entry.name.casefold()
    )
    key_clear = fkey_path.read_bytes()
    key1 = bytearray(key_clear)
    key2 = bytearray()
    output_data = bytearray()
    table_entries: list[bytes] = []
    table_names: list[bytes] = []

    def append_entry(name_bytes: bytes, clear: bytes, encrypted_flag: int) -> None:
        nonlocal key1
        if encrypted_flag:
            stored = _crypt_flavor2(
                clear,
                template.seed,
                name_bytes,
                key1,
                key2,
                encrypt=True,
            )
        else:
            stored = clear
        offset = len(output_data)
        output_data.extend(stored)
        encoded_name = _encrypt_name(name_bytes, template.seed)
        table_names.append(name_bytes)
        table_entries.append(
            struct.pack("<H", len(encoded_name))
            + encoded_name
            + struct.pack(
                "<QIIIII",
                offset,
                len(stored),
                len(clear),
                0,  # uncompressed output
                encrypted_flag,  # same method id as the source entry (3)
                qlie_hash(stored),  # the engine verifies the stored bytes
            )
        )

    def append_raw_entry(entry: object, raw: bytes) -> None:
        """Copy a template entry without changing its compression metadata."""
        offset = len(output_data)
        output_data.extend(raw)
        table_names.append(entry.name_bytes)
        table_entries.append(
            struct.pack("<H", len(entry.name_encoded))
            + entry.name_encoded
            + struct.pack(
                "<QIIIII",
                offset,
                len(raw),
                entry.original_size,
                entry.compressed,
                entry.encrypted,
                entry.checksum,
            )
        )

    # The key entry must be first: QLIE switches from external key.fkey to the
    # clear key-file payload before decoding the remaining entries.  Keep the
    # original compressed key entry metadata; the game treats this entry as a
    # special case even though arc_unpacker accepts an uncompressed variant.
    key_raw = template.data[
        key_entry.offset : key_entry.offset + key_entry.packed_size
    ]
    append_raw_entry(key_entry, key_raw)
    key1 = bytearray(key_clear)

    for _number, staged_script, entry in sorted(
        staged + [(0, source, entry) for source, entry in override_files],
        key=lambda item: normalize_relative(Path(item[2].name)),
    ):
        append_entry(entry.name_bytes, staged_script.read_bytes(), entry.encrypted)

    # The HashVer1.3 block is the engine's name -> entry-index lookup table, so
    # it must describe this pack's TOC rather than the template's.
    table = b"".join(table_entries) + build_hash_trailer(table_names, template.trailer)
    table_offset = len(output_data)
    footer = struct.pack(
        "<16sIQ",
        template.footer_signature,
        len(table_entries),
        table_offset,
    )
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(bytes(output_data) + table + footer)

    assignment_counts = Counter(number for number, _path, _entry in staged)
    manifest = {
        "output": str(output),
        "template": str(template_path),
        "entries": len(table_entries),
        "translated_scripts": len(staged),
        "override_files": [entry.name for _source, entry in override_files],
        "seed": f"0x{template.seed:08x}",
        "assignment_counts": {
            f"data{number}.pack": assignment_counts[number]
            for number in PACK_PRIORITY
            if assignment_counts[number]
        },
        "work_scripts": str(work.resolve()),
        "sjis_ext": str(sjis_ext_path),
        "tunnel_chars": mapping_count,
        "tunnel_low_bytes": "0x21-0x3F except ','",
        "tunnel_layout_converted": convert_tunnels,
        "key_entry_preserved": True,
        "key_entry_packed_size": key_entry.packed_size,
        "key_entry_compressed": key_entry.compressed,
        "key_entry_encrypted": key_entry.encrypted,
        "entry_checksum": "qlie_hash(stored bytes)",
        "hash_table_rebuilt": True,
        "note": "Original data0.pack through data8.pack are not modified.",
    }
    manifest_path = output.with_suffix(".manifest.json")
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--translations",
        type=Path,
        default=Path("vntt_json_译文"),
        help="translated VNTT directory; vntt_json subdirectory is detected automatically",
    )
    parser.add_argument(
        "--output", type=Path, default=Path("translated_packs/data9.pack")
    )
    parser.add_argument(
        "--work", type=Path, default=Path("tmp/translated_patch_scripts")
    )
    parser.add_argument(
        "--sjis-ext", type=Path, default=Path("translated_packs/sjis_ext.bin")
    )
    parser.add_argument(
        "--vntt", type=Path, default=Path("tools/VNTextPatch/VNTextPatch.exe")
    )
    parser.add_argument(
        "--fkey", type=Path, default=Path("install/DLL/key.fkey")
    )
    parser.add_argument(
        "--template", type=Path, default=Path("install/GameData/data8.pack")
    )
    parser.add_argument(
        "--overrides",
        type=Path,
        default=Path("patch_overrides"),
        help="directory of non-script files to pack as-is, laid out like the pack (e.g. misc/configdefault.txt)",
    )
    args = parser.parse_args()
    root = Path.cwd().resolve()
    result = build_patch(
        root,
        args.translations,
        args.output,
        args.work,
        args.vntt,
        args.fkey,
        args.template,
        args.sjis_ext,
        args.overrides.resolve(),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
