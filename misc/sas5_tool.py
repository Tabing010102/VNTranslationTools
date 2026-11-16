#!/usr/bin/env python3
"""Small, dependency-free tools for this game's SAS5 resources.

Supported:
  list       inspect IAR/WAR2/SEC5 files
  extract    extract IAR/WAR2 entries and write a manifest
  pack       rebuild an archive from a manifest directory
  sec5-json  decrypt SEC5 CODE and emit VNTT-compatible JSON
  sec5-json-full  emit every message (dialogue and narration) as VNTT JSON
  sec5-json-literals  emit choice texts and scene titles as VNTT JSON
  sec5-patch patch translated VNTT JSON back into SEC5 CODE; --literals adds
             choices/scene titles, --speaker-names adds name plate/backlog names

The implementation intentionally keeps archive entries raw.  This makes the
round-trip safe for resources that are not images/audio and avoids changing
engine-specific headers during an extraction/repack test.
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
import struct
import sys
from pathlib import Path
from typing import Any, Iterable


U32 = struct.Struct("<I")
U64 = struct.Struct("<Q")
# The scenario reader (haniclo_main.exe sub_4966B0/sub_4984F0) ends a text run
# at 0x00, 0x1a (end of program) or 0x1b (statement) without DBCS awareness, so
# tunnel slots with those low bytes are filled with this never-emitted placeholder.
SJIS_TUNNEL_SENTINEL = "\ue000"
TEXT_TERMINATOR_BYTES = frozenset((0x00, 0x1A, 0x1B))


def u32(data: bytes, offset: int) -> int:
    return U32.unpack_from(data, offset)[0]


def u64(data: bytes, offset: int) -> int:
    return U64.unpack_from(data, offset)[0]


def read_iar(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    if data[:4] != b"iar ":
        raise ValueError(f"{path} is not an IAR archive")
    if len(data) < 32:
        raise ValueError(f"{path} is truncated")

    version, pad, header_size = struct.unpack_from("<HHI", data, 4)
    info_size, build_time, dir_entries, file_entries, total_entries = struct.unpack_from(
        "<IIIII", data, header_size
    )
    if total_entries == 0 or total_entries > file_entries:
        raise ValueError(f"{path} has invalid IAR entry counts")

    table_start = header_size + info_size
    width = 8 if version >= 3 else 4
    table_end = table_start + total_entries * width
    if table_end > len(data):
        raise ValueError(f"{path} has a truncated IAR offset table")

    if width == 8:
        offsets = [u64(data, table_start + i * 8) for i in range(total_entries)]
    else:
        offsets = [u32(data, table_start + i * 4) for i in range(total_entries)]
    _validate_offsets(offsets, len(data), path)

    entries = []
    for i, start in enumerate(offsets):
        end = offsets[i + 1] if i + 1 < len(offsets) else len(data)
        entries.append({"index": i, "offset": start, "length": end - start})

    return {
        "kind": "iar",
        "path": str(path),
        "size": len(data),
        "version": version,
        "pad": pad,
        "header_size": header_size,
        "info_size": info_size,
        "build_time": build_time,
        "dir_entries": dir_entries,
        "file_entries": file_entries,
        "total_entries": total_entries,
        "table_start": table_start,
        "table_end": table_end,
        "first_data": offsets[0],
        "entries": entries,
    }


def read_war2(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    if data[:4] != b"war2":
        raise ValueError(f"{path} is not a war2 archive")
    if len(data) < 16:
        raise ValueError(f"{path} is truncated")

    head_size, reserved, count = struct.unpack_from("<III", data, 4)
    table_start = 16
    table_end = table_start + count * 4
    if count == 0 or table_end > len(data):
        raise ValueError(f"{path} has an invalid WAR2 offset table")
    offsets = [u32(data, table_start + i * 4) for i in range(count)]
    _validate_offsets(offsets, len(data), path)
    entries = []
    for i, start in enumerate(offsets):
        end = offsets[i + 1] if i + 1 < len(offsets) else len(data)
        blob = data[start:end]
        entry_type = "ogg" if blob.startswith(b"OggS") or blob[1:5] == b"OggS" else "raw"
        entries.append(
            {"index": i, "offset": start, "length": end - start, "type": entry_type}
        )

    return {
        "kind": "war2",
        "path": str(path),
        "size": len(data),
        "head_size": head_size,
        "reserved": reserved,
        "count": count,
        "table_start": table_start,
        "table_end": table_end,
        "first_data": offsets[0],
        "entries": entries,
    }


def _validate_offsets(offsets: list[int], size: int, path: Path) -> None:
    if not offsets or offsets[0] < 0 or offsets[-1] > size:
        raise ValueError(f"{path} has offsets outside the file")
    if any(a > b for a, b in zip(offsets, offsets[1:])):
        raise ValueError(f"{path} has non-monotonic offsets")


def inspect(path: Path) -> dict[str, Any]:
    magic = path.read_bytes()[:4]
    if magic == b"iar ":
        return read_iar(path)
    if magic == b"war2":
        return read_war2(path)
    if magic == b"SEC5":
        return sec5_info(path)
    if magic == b"GAR ":
        return {"kind": "gar", "path": str(path), "size": path.stat().st_size}
    return {"kind": "unknown", "path": str(path), "size": path.stat().st_size, "magic": magic.hex()}


def extract_archive(path: Path, output: Path) -> dict[str, Any]:
    info = inspect(path)
    if info["kind"] not in {"iar", "war2"}:
        raise ValueError(f"extract supports IAR/WAR2 only, got {info['kind']}")
    data = path.read_bytes()
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "format": "sas5-raw-manifest-v1",
        "source": str(path),
        "kind": info["kind"],
        "entries": [],
    }
    for entry in info["entries"]:
        i = entry["index"]
        filename = f"entry_{i:05d}.bin"
        (output / filename).write_bytes(data[entry["offset"] : entry["offset"] + entry["length"]])
        row = dict(entry)
        row["file"] = filename
        manifest["entries"].append(row)
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"kind": info["kind"], "entries": len(manifest["entries"]), "output": str(output)}


def pack_archive(source: Path, output: Path) -> dict[str, Any]:
    manifest_path = source / "manifest.json"
    if not manifest_path.exists():
        raise ValueError(f"{source} does not contain manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    source_archive = Path(manifest["source"])
    if not source_archive.exists():
        raise FileNotFoundError(source_archive)
    original = source_archive.read_bytes()
    info = inspect(source_archive)
    entries = manifest["entries"]
    if len(entries) != len(info["entries"]):
        raise ValueError("entry count changed; this packer preserves the original entry table")
    blobs = []
    for row in entries:
        file_path = source / row["file"]
        if not file_path.exists():
            raise FileNotFoundError(file_path)
        blobs.append(file_path.read_bytes())

    if info["kind"] == "iar":
        width = 8 if info["version"] >= 3 else 4
        table_start = info["table_start"]
        table_end = info["table_end"]
        padding = original[table_end : info["first_data"]]
        prefix = bytearray(original[:table_end] + padding)
        cursor = len(prefix)
        offsets = []
        for blob in blobs:
            offsets.append(cursor)
            cursor += len(blob)
        for i, offset in enumerate(offsets):
            pos = table_start + i * width
            if width == 8:
                struct.pack_into("<Q", prefix, pos, offset)
            else:
                struct.pack_into("<I", prefix, pos, offset)
        output.write_bytes(bytes(prefix) + b"".join(blobs))
    else:
        table_start = info["table_start"]
        table_end = info["table_end"]
        padding = original[table_end : info["first_data"]]
        prefix = bytearray(original[:table_end] + padding)
        cursor = len(prefix)
        offsets = []
        for blob in blobs:
            offsets.append(cursor)
            cursor += len(blob)
        for i, offset in enumerate(offsets):
            struct.pack_into("<I", prefix, table_start + i * 4, offset)
        output.write_bytes(bytes(prefix) + b"".join(blobs))

    return {"kind": info["kind"], "entries": len(blobs), "output": str(output), "size": output.stat().st_size}


def sec5_blocks(data: bytes) -> Iterable[tuple[str, int, int, bytes]]:
    pos = 8
    while pos + 8 <= len(data):
        tag = data[pos : pos + 4].decode("latin1")
        length = u32(data, pos + 4)
        start = pos + 8
        end = start + length
        if end > len(data):
            raise ValueError(f"SEC5 block {tag} exceeds file size")
        yield tag, pos, length, data[start:end]
        pos = end
        if tag == "ENDS":
            break


def sec5_info(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    version = u32(data, 4) if len(data) >= 8 else None
    blocks = [{"tag": tag, "offset": pos, "length": length} for tag, pos, length, _ in sec5_blocks(data)]
    return {"kind": "sec5", "path": str(path), "size": len(data), "version": version, "blocks": blocks}


def decrypt_code(encrypted: bytes) -> bytes:
    result = bytearray(len(encrypted))
    key = 0
    for i, value in enumerate(encrypted):
        result[i] = value ^ key
        key = (key + value + 18) & 0xFF
    return bytes(result)


def encrypt_code(plain: bytes) -> bytes:
    result = bytearray(len(plain))
    key = 0
    for i, value in enumerate(plain):
        cipher = value ^ key
        result[i] = cipher
        key = (key + cipher + 18) & 0xFF
    return bytes(result)


def _sjis_char(data: bytes, pos: int) -> tuple[int, str] | None:
    value = data[pos]
    if 0x20 <= value <= 0x7E or 0xA1 <= value <= 0xDF:
        try:
            return pos + 1, data[pos : pos + 1].decode("cp932")
        except UnicodeDecodeError:
            return None
    if 0x81 <= value <= 0x9F or 0xE0 <= value <= 0xFC:
        if pos + 1 >= len(data):
            return None
        try:
            return pos + 2, data[pos : pos + 2].decode("cp932")
        except UnicodeDecodeError:
            return None
    return None


def extract_sjis_runs(code: bytes) -> list[dict[str, Any]]:
    """Find maximal valid SJIS runs and retain dialogue-like quoted strings.

    SAS5 stores literals inline in the decrypted CODE stream.  A literal is
    followed by a bytecode opcode (normally 0x1b), so maximal valid SJIS runs
    are stable offsets and do not require guessing opcode widths.
    """
    records = []
    pos = 0
    while pos < len(code):
        cursor = pos
        chars: list[str] = []
        while cursor < len(code):
            item = _sjis_char(code, cursor)
            if item is None:
                break
            cursor, char = item
            chars.append(char)
        if cursor - pos >= 8:
            text = "".join(chars)
            wide = sum(1 for char in text if ord(char) >= 0x3000 or 0x3040 <= ord(char) <= 0x30FF)
            if wide >= 3 and "「" in text and "」" in text:
                records.append({"offset": pos, "length": cursor - pos, "text": text})
        pos = max(cursor, pos + 1)
    return records


ADDITIONS_SOURCE_PREFIX = "sal/additions/"


def parse_sec5_sources(data: bytes) -> list[dict[str, Any]]:
    """CODE offset -> chapter source, from CZIT: u32 count, then {cstring path, u32 CODE offset}.

    The first exports misread this table as {u32, path}, filing each .sal's
    text under the next source's name.  Existing translations use those file
    names, so the original game keeps them; scripts added by the add-on patches
    (sal/additions/) and the source right before them use their own name.
    """
    for tag, _, _, block in sec5_blocks(data):
        if tag != "CZIT":
            continue
        table: list[tuple[int, str]] = []
        pos = 4
        for _ in range(u32(block, 0)):
            end = block.find(b"\0", pos)
            if end < 0 or end + 5 > len(block):
                raise ValueError("truncated CZIT source table")
            table.append((u32(block, end + 1), block[pos:end].decode("ascii", "replace").replace("\\", "/")))
            pos = end + 5
        sources: list[dict[str, Any]] = []
        table.sort()
        for index, (code_offset, path) in enumerate(table):
            following = table[index + 1][1] if index + 1 < len(table) else None
            name = following if following and not following.startswith(ADDITIONS_SOURCE_PREFIX) else path
            if sources and sources[-1]["source"] == name:
                continue
            sources.append({"code_offset": code_offset, "source": name})
        return sources
    return []


def extract_name_events(code: bytes) -> list[dict[str, Any]]:
    """Extract character-name assignments from SAS5 name-field literals.

    SAS5 name/state instructions contain a one-byte-length string followed by
    the literal marker ``B{``.  The first such field in an instruction is the
    display-name field; later fields are expression/state labels.
    """
    marks = [index for index, value in enumerate(code) if value == 0x1B]
    events: list[dict[str, Any]] = []
    for start, end in zip(marks, marks[1:] + [len(code)]):
        segment = code[start:end]
        first: str | None = None
        for match in re.finditer(b"\\x7a\\x00", segment):
            if match.start() + 3 > len(segment):
                continue
            length = segment[match.start() + 2]
            text_start = match.start() + 3
            text_end = text_start + length
            if text_end + 2 > len(segment) or segment[text_end : text_end + 2] != b"B{":
                continue
            try:
                first = segment[text_start:text_end].decode("cp932")
            except UnicodeDecodeError:
                continue
            break
        if first is not None:
            events.append({"code_offset": start, "name": first})
    return events


def chapter_file_name(source: str, used: set[str]) -> str:
    normalized = source.replace("\\", "/")
    stem = Path(normalized).stem
    if "/demo/" in normalized:
        stem = f"demo_{stem}"
    filename = f"{stem}.json"
    if filename in used:
        filename = f"{normalized.replace('/', '_').replace('.sal', '')}.json"
    used.add(filename)
    return filename


def enrich_text_records(code: bytes, records: list[dict[str, Any]], data: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    sources = parse_sec5_sources(data)
    if not sources:
        return records, []
    source_offsets = [item["code_offset"] for item in sources]
    events = extract_name_events(code)
    event_offsets = [item["code_offset"] for item in events]
    chapter_files: dict[str, str] = {}
    used_names: set[str] = set()
    chapters: list[dict[str, Any]] = []
    # Story sources are chapters even when a compiled chapter has no
    # extractable dialogue.  This produces an empty [] VNTT file instead of
    # silently dropping the chapter.
    for source_item in sources:
        source = source_item["source"]
        if source.startswith("sal/story/"):
            chapter_files[source] = chapter_file_name(source, used_names)
            chapters.append({"source": source, "file": chapter_files[source], "entries": 0})
    current_source_index = -1
    current_name: str | None = None
    event_index = 0
    enriched: list[dict[str, Any]] = []
    for record in records:
        source_index = bisect.bisect_right(source_offsets, record["offset"]) - 1
        if source_index < 0:
            source_index = 0
        if source_index != current_source_index:
            current_source_index = source_index
            current_name = None
            while event_index < len(events) and events[event_index]["code_offset"] < sources[source_index]["code_offset"]:
                event_index += 1
        while event_index < len(events) and events[event_index]["code_offset"] < record["offset"]:
            current_name = events[event_index]["name"] or None
            event_index += 1
        source = sources[source_index]["source"]
        if source not in chapter_files:
            chapter_files[source] = chapter_file_name(source, used_names)
            chapters.append({"source": source, "file": chapter_files[source], "entries": 0})
        chapter = next(item for item in chapters if item["source"] == source)
        chapter["entries"] += 1
        item = dict(record)
        item["source"] = source
        item["chapter_file"] = chapter_files[source]
        if current_name:
            item["name"] = current_name
        enriched.append(item)
    return enriched, chapters


def sec5_json(
    path: Path,
    output_json: Path,
    map_output: Path | None,
    decoded_output: Path | None,
    chapter_dir: Path | None = None,
) -> dict[str, Any]:
    data = path.read_bytes()
    code_offset = None
    encrypted = None
    for tag, pos, length, block in sec5_blocks(data):
        if tag == "CODE":
            code_offset = pos + 8
            encrypted = block
            break
    if encrypted is None or code_offset is None:
        raise ValueError("SEC5 does not contain a CODE block")
    code = decrypt_code(encrypted)
    records = extract_sjis_runs(code)
    records, chapters = enrich_text_records(code, records, data)
    entries = []
    for record in records:
        entry: dict[str, Any] = {}
        if record.get("name"):
            entry["name"] = record["name"]
        entry["message"] = record["text"]
        entries.append(entry)
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    if chapter_dir is not None:
        chapter_dir.mkdir(parents=True, exist_ok=True)
        grouped: dict[str, list[dict[str, Any]]] = {chapter["file"]: [] for chapter in chapters}
        for record in records:
            entry = {}
            if record.get("name"):
                entry["name"] = record["name"]
            entry["message"] = record["text"]
            grouped[record["chapter_file"]].append(entry)
        for filename, chapter_entries in grouped.items():
            (chapter_dir / filename).write_text(
                json.dumps(chapter_entries, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    if map_output:
        map_output.parent.mkdir(parents=True, exist_ok=True)
        mapping = {
            "format": "sas5-sec5-code-map-v1",
            "source": str(path),
            "code_file_offset": code_offset,
            "encoding": "cp932",
            "chapters": chapters,
            "entries": [
                {
                    "index": i,
                    "file_offset": code_offset + record["offset"],
                    "code_offset": record["offset"],
                    "byte_length": record["length"],
                    "message": record["text"],
                    **({"name": record["name"]} if record.get("name") else {}),
                    "source": record.get("source"),
                    "chapter_file": record.get("chapter_file"),
                }
                for i, record in enumerate(records)
            ],
        }
        map_output.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
    if decoded_output:
        decoded_output.parent.mkdir(parents=True, exist_ok=True)
        decoded_output.write_bytes(code)
    return {
        "entries": len(entries),
        "chapters": len(chapters),
        "chapter_dir": str(chapter_dir) if chapter_dir else None,
        "output": str(output_json),
        "code_bytes": len(code),
    }


def sjis_tunnel_char(index: int) -> int:
    """Return the same tunnel code point used by VNTranslationTools."""
    if index >= 0x3B * 0x3A:
        raise ValueError("SJIS tunnel limit exceeded")
    high_index, low_index = divmod(index, 0x3A)
    high_byte = 0x81 + high_index if high_index < 0x1F else 0xE0 + high_index - 0x1F
    low_byte = 1 + low_index
    for threshold in (9, 10, 13, 32, ord(",")):
        if low_byte >= threshold:
            low_byte += 1
    return (high_byte << 8) | low_byte


def sjis_tunnel_slot_reserved(index: int) -> bool:
    return (sjis_tunnel_char(index) & 0xFF) in TEXT_TERMINATOR_BYTES


def validate_sjis_mapping(mapping: list[str]) -> None:
    for index, char in enumerate(mapping):
        if sjis_tunnel_slot_reserved(index) and char != SJIS_TUNNEL_SENTINEL:
            tunnel = sjis_tunnel_char(index)
            raise ValueError(
                f"existing SJIS mapping uses CODE-marker slot 0x{tunnel:04x}; "
                "regenerate sjis_ext.bin from an empty mapping"
            )


def encode_sjis_tunnel(text: str, mapping: list[str]) -> bytes:
    """Encode CP932 text, tunnelling unsupported chars exactly like VNTT."""
    output = bytearray()
    index_by_char = {char: i for i, char in enumerate(mapping) if char != SJIS_TUNNEL_SENTINEL}
    for char in text:
        try:
            encoded = char.encode("cp932")
            if encoded and encoded[0] < 0xF0:
                output.extend(encoded)
                continue
        except UnicodeEncodeError:
            pass
        if char == SJIS_TUNNEL_SENTINEL:
            raise ValueError("U+E000 is reserved by the SJIS tunnel and cannot appear in translations")
        if char not in index_by_char:
            # Skip every tunnel slot whose low byte would end the text run.
            while sjis_tunnel_slot_reserved(len(mapping)):
                mapping.append(SJIS_TUNNEL_SENTINEL)
            index_by_char[char] = len(mapping)
            mapping.append(char)
        tunnel = sjis_tunnel_char(index_by_char[char])
        output.extend(((tunnel >> 8) & 0xFF, tunnel & 0xFF))
    return bytes(output)


def read_sjis_mapping(path: Path | None) -> list[str]:
    if path is None or not path.exists():
        return []
    data = path.read_bytes()
    if len(data) % 2:
        raise ValueError(f"{path} has an odd-sized SJIS mapping table")
    return [data[i : i + 2].decode("utf-16-le") for i in range(0, len(data), 2)]


def write_sjis_mapping(path: Path, mapping: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(char.encode("utf-16-le") for char in mapping))


def _make_offset_mapper(replacements: list[tuple[int, int, int]]):
    """Build an O(log n) old-CODE-offset mapper."""
    starts = [item[0] for item in replacements]
    ends = [item[0] + item[1] for item in replacements]
    prefix_delta = [0]
    for _, old_length, new_length in replacements:
        prefix_delta.append(prefix_delta[-1] + new_length - old_length)

    def mapper(offset: int) -> int:
        index = bisect.bisect_left(starts, offset)
        if index and offset < ends[index - 1]:
            raise ValueError(f"cannot map offset inside replacement at 0x{starts[index - 1]:x}")
        return offset + prefix_delta[index]

    return mapper


def relocate_czit(block: bytes, map_offset, instruction_starts: set[int]) -> tuple[bytes, int]:
    """Relocate the CZIT source table: u32 count, then {cstring path, u32 CODE offset}."""
    result = bytearray(block)
    count = u32(block, 0)
    pos = 4
    for _ in range(count):
        end = block.find(b"\0", pos)
        if end < 0 or end + 5 > len(block):
            raise ValueError("truncated CZIT source table")
        pos = end + 1
        offset = u32(block, pos)
        if offset not in instruction_starts:
            raise ValueError(f"CZIT source offset 0x{offset:x} is not a CODE instruction start")
        struct.pack_into("<I", result, pos, map_offset(offset))
        pos += 4
    if block[pos : pos + 4] != b"CZPT":
        raise ValueError("unexpected CZIT layout after source table")
    return bytes(result), count


# aemvm expression tokens (haniclo_main.exe handler table at 0x6DB0F8).
# Value = operand byte count; 0x7A is variable length (7A <type u8> <len u8> <bytes>).
EXPR_OPERAND_SIZES: dict[int, int] = {
    0x08: 4, 0x09: 4, 0x0A: 0, 0x0B: 4, 0x0C: 4, 0x0D: 0, 0x0E: 4, 0x0F: 4, 0x10: 0, 0x11: 0,
    0x12: 4, 0x13: 1, 0x14: 2, 0x15: 4, 0x16: 8, 0x17: 1, 0x18: 2, 0x19: 4, 0x1A: 8, 0x1B: 4,
    0x1C: 8, 0x20: 4, 0x21: 0, 0x23: 0, 0x24: 0, 0x25: 0, 0x26: 0, 0x28: 0, 0x29: 1, 0x2A: 1,
    0x44: 0, 0x50: 0, 0x51: 0, 0x52: 0, 0x53: 1, 0x54: 0, 0x55: 1, 0x56: 0, 0x57: 0, 0x58: 1,
    0x59: 1, 0x60: 1, 0x61: 1, 0x62: 0, 0x63: 0, 0x64: 0, 0x65: 0, 0x70: 4, 0x71: 0, 0x72: 0,
    0x73: 0, 0x74: 0, 0x75: 0, 0x78: 4, 0x79: 1, 0x7B: 1, 0xFE: 5,
    **{token: 0 for token in range(0x30, 0x44)},
    **{token: 0 for token in range(0x80, 0xE6)},
}
# Absolute CODE offsets: jmp, jmp-if, call, push-address.
EXPR_ABS_ADDRESS_TOKENS = {0x08, 0x0B, 0x0E, 0x70}
# Relative CODE offsets (s32 relative to the end of the operand): jmp, jmp-if, call, push-address.
EXPR_REL_ADDRESS_TOKENS = {0x09, 0x0C, 0x0F, 0x12}


def _parse_statement(code: bytes, pos: int) -> tuple[int, list[tuple[int, int]]] | None:
    """Parse ``1b <op u16> {<arg u8> <len u16> <payload>}* ff``; payloads end with ff."""
    size = len(code)
    cursor = pos + 3
    payloads: list[tuple[int, int]] = []
    while cursor < size:
        if code[cursor] == 0xFF:
            return cursor + 1, payloads
        if cursor + 3 > size:
            return None
        length = struct.unpack_from("<H", code, cursor + 1)[0]
        start = cursor + 3
        end = start + length
        if length == 0 or end > size or code[end - 1] != 0xFF:
            return None
        payloads.append((start, end))
        cursor = end
    return None


def _tokenize_expression(code: bytes, start: int, end: int, stream: bool) -> tuple[list[tuple[int, int]], bool]:
    """Tokenize aemvm bytes. A payload must end at its final ff; a raw stream may contain many ff."""
    tokens: list[tuple[int, int]] = []
    pos = start
    while pos < end:
        token = code[pos]
        if token == 0xFF:
            if not stream:
                return tokens, pos == end - 1
            pos += 1
            continue
        if token == 0x7A:
            if pos + 3 > end:
                return tokens, False
            tokens.append((pos, token))
            pos += 3 + code[pos + 2]
            continue
        operand = EXPR_OPERAND_SIZES.get(token)
        if operand is None:
            return tokens, False
        tokens.append((pos, token))
        pos += 1 + operand
    return tokens, pos == end and stream


def find_code_address_refs(code: bytes, text_ranges: list[tuple[int, int]]) -> tuple[list[tuple[int, str, int]], list[tuple[int, int]]]:
    """Return (operand_offset, 'abs'|'rel', target) refs and spans that could not be tokenized."""
    text_end = dict(text_ranges)
    size = len(code)
    refs: list[tuple[int, str, int]] = []
    unresolved: list[tuple[int, int]] = []

    def collect(start: int, end: int, stream: bool) -> None:
        tokens, ok = _tokenize_expression(code, start, end, stream)
        if not ok:
            unresolved.append((start, end))
            return
        for pos, token in tokens:
            if token in EXPR_ABS_ADDRESS_TOKENS:
                refs.append((pos + 1, "abs", u32(code, pos + 1)))
            elif token in EXPR_REL_ADDRESS_TOKENS:
                refs.append((pos + 1, "rel", pos + 5 + struct.unpack_from("<i", code, pos + 1)[0]))

    pos = 0
    raw_start: int | None = None
    while pos < size:
        if pos in text_end:
            if raw_start is not None:
                collect(raw_start, pos, True)
                raw_start = None
            pos = text_end[pos]
            continue
        if code[pos] == 0x1B:
            parsed = _parse_statement(code, pos)
            if parsed is not None:
                if raw_start is not None:
                    collect(raw_start, pos, True)
                    raw_start = None
                end, payloads = parsed
                for start, stop in payloads:
                    collect(start, stop, False)
                pos = end
                continue
        value = code[pos]
        if raw_start is None and (0x81 <= value <= 0x9F or 0xE0 <= value <= 0xFC) and pos + 1 < size and 0x40 <= code[pos + 1] <= 0xFC:
            pos += 2  # untracked narration text
            continue
        if raw_start is None:
            raw_start = pos
        pos += 1
    if raw_start is not None:
        collect(raw_start, size, True)
    return refs, unresolved


# Inline statements that stay inside one displayed message.
TEXT_NEWLINE_STATEMENT = b"\x1b\xf8\x01\xff"
RUBY_OPCODE = 0x01F9  # 1b f9 01 {01 <len> 7a 00 <n> base ff} {02 <len> 7a 00 <n> reading ff} ff
RUBY_MARKUP = re.compile(r"<ruby>(.*?)<rt>(.*?)</rt></ruby>", re.S)


def scan_script_items(code: bytes) -> list[tuple[str, int, int]]:
    """Split CODE like the scenario reader: statements, 00/1a bytes and text runs."""
    items: list[tuple[str, int, int]] = []
    size = len(code)
    pos = 0
    while pos < size:
        value = code[pos]
        if value == 0x1B:
            parsed = _parse_statement(code, pos)
            end = parsed[0] if parsed is not None else pos + 1
            items.append(("stmt" if parsed is not None else "byte", pos, end))
            pos = end
        elif value in TEXT_TERMINATOR_BYTES:
            items.append(("byte", pos, pos + 1))
            pos += 1
        else:
            end = pos
            while end < size and code[end] not in TEXT_TERMINATOR_BYTES:
                end += 1
            items.append(("text", pos, end))
            pos = end
    return items


def _parse_ruby_statement(code: bytes, pos: int) -> tuple[int, bytes, bytes] | None:
    if code[pos : pos + 3] != b"\x1b" + struct.pack("<H", RUBY_OPCODE):
        return None
    parsed = _parse_statement(code, pos)
    if parsed is None or len(parsed[1]) != 2:
        return None
    values = []
    for start, end in parsed[1]:
        if code[start : start + 2] != b"\x7a\x00" or start + 3 + code[start + 2] + 1 != end:
            return None
        values.append(code[start + 3 : end - 1])
    return parsed[0], values[0], values[1]


def _ruby_statement(base: bytes, reading: bytes) -> bytes:
    output = bytearray(b"\x1b" + struct.pack("<H", RUBY_OPCODE))
    for index, value in ((1, base), (2, reading)):
        if len(value) > 0xFF:
            raise ValueError("ruby text is longer than 255 bytes")
        payload = b"\x7a\x00" + bytes((len(value),)) + value + b"\xff"
        output += bytes((index,)) + struct.pack("<H", len(payload)) + payload
    output += b"\xff"
    return bytes(output)


def render_message_span(code: bytes, start: int, end: int) -> str:
    """Render CODE text with 1b f8 01 ff as \\n and ruby statements as <ruby> markup."""
    parts: list[str] = []
    pos = start
    while pos < end:
        if code[pos] == 0x1B:
            if code[pos : pos + 4] == TEXT_NEWLINE_STATEMENT:
                parts.append("\n")
                pos += 4
                continue
            ruby = _parse_ruby_statement(code, pos)
            if ruby is None or ruby[0] > end:
                raise ValueError(f"unsupported statement inside message at CODE 0x{pos:x}")
            pos, base, reading = ruby
            parts.append(f"<ruby>{base.decode('cp932')}<rt>{reading.decode('cp932')}</rt></ruby>")
            continue
        stop = pos
        while stop < end and code[stop] not in TEXT_TERMINATOR_BYTES:
            stop += 1
        if stop < end and code[stop] != 0x1B:
            raise ValueError(f"text-terminating byte inside message at CODE 0x{stop:x}")
        parts.append(code[pos:stop].decode("cp932"))
        pos = stop
    return "".join(parts)


def _encode_text_lines(text: str, mapping: list[str]) -> bytes:
    if "<ruby>" in text or "<rt>" in text or "</ruby>" in text:
        raise ValueError("malformed ruby markup; expected <ruby>base<rt>reading</rt></ruby>")
    lines = []
    for line in text.split("\n"):
        encoded = encode_sjis_tunnel(line, mapping)
        if TEXT_TERMINATOR_BYTES.intersection(encoded):
            raise ValueError("text encodes to a text-terminating byte (00/1a/1b)")
        lines.append(encoded)
    return TEXT_NEWLINE_STATEMENT.join(lines)


def encode_message(text: str, mapping: list[str]) -> bytes:
    """Inverse of render_message_span for translated text."""
    text = text.replace("\r\n", "\n")
    output = bytearray()
    cursor = 0
    for match in RUBY_MARKUP.finditer(text):
        output += _encode_text_lines(text[cursor : match.start()], mapping)
        base, reading = match.group(1), match.group(2)
        if "\n" in base or "\n" in reading:
            raise ValueError("ruby text cannot contain a line break")
        output += _ruby_statement(encode_sjis_tunnel(base, mapping), encode_sjis_tunnel(reading, mapping))
        cursor = match.end()
    output += _encode_text_lines(text[cursor:], mapping)
    return bytes(output)


def extract_script_messages(code: bytes, standalone: set[int] | None = None) -> list[dict[str, Any]]:
    """Every displayed message: Japanese text runs between statements, joined by newline/ruby.

    Runs whose offset is in ``standalone`` are never joined with neighbouring runs.
    """
    items = scan_script_items(code)
    standalone = standalone or set()

    def is_text(index: int) -> bool:
        kind, start, end = items[index]
        if kind != "text":
            return False
        try:
            text = code[start:end].decode("cp932")
        except UnicodeDecodeError:
            return False
        return all(ord(char) >= 0x20 for char in text) and any(ord(char) >= 0x80 for char in text)

    def is_inline(index: int) -> bool:
        kind, start, _ = items[index]
        return kind == "stmt" and (
            code[start : start + 4] == TEXT_NEWLINE_STATEMENT or _parse_ruby_statement(code, start) is not None
        )

    records: list[dict[str, Any]] = []
    count = len(items)
    index = 1
    while index < count:
        if not (is_text(index) and items[index - 1][0] == "stmt"):
            index += 1
            continue
        last = index
        cursor = index + 1
        while cursor < count and items[index][1] not in standalone:
            probe = cursor
            while probe < count and is_inline(probe):
                probe += 1
            if probe == cursor or probe >= count or not is_text(probe) or items[probe][1] in standalone:
                break
            last = probe
            cursor = probe + 1
        if last + 1 < count and items[last + 1][0] == "stmt":
            start, end = items[index][1], items[last][2]
            records.append({"offset": start, "length": end - start, "text": render_message_span(code, start, end)})
        index = last + 1
    return records


def extract_speaker_events(code: bytes) -> list[tuple[int, str]]:
    """(statement offset, character key) for each ``1b 12 00`` speaker call ``78 54 00 00 00``."""
    events: list[tuple[int, str]] = []
    for kind, start, _ in scan_script_items(code):
        if kind != "stmt" or code[start + 1 : start + 3] != b"\x12\x00":
            continue
        payloads = _parse_statement(code, start)[1]
        if not payloads or code[payloads[0][0] : payloads[0][0] + 5] != b"\x78\x54\x00\x00\x00":
            continue
        payload_start, payload_end = payloads[0]
        match = re.search(b"\\x7a\\x00", code[payload_start:payload_end])
        if match is None:
            continue
        text_start = payload_start + match.start() + 3
        text_end = text_start + code[text_start - 1]
        if code[text_end : text_end + 2] != b"B{":
            continue
        try:
            events.append((start, code[text_start:text_end].decode("cp932")))
        except UnicodeDecodeError:
            continue
    return events


def sec5_json_full(path: Path, chapter_dir: Path, map_output: Path) -> dict[str, Any]:
    """Extract every message (dialogue and narration) as VNTT chapter JSON.

    Entries already produced by ``sec5-json`` keep their exact message, name and
    chapter file so translation tools can inherit existing translations.
    """
    data = path.read_bytes()
    code_offset = None
    encrypted = None
    for tag, pos, _, block in sec5_blocks(data):
        if tag == "CODE":
            code_offset = pos + 8
            encrypted = block
            break
    if encrypted is None or code_offset is None:
        raise ValueError("SEC5 does not contain a CODE block")
    code = decrypt_code(encrypted)

    legacy, _ = enrich_text_records(code, extract_sjis_runs(code), data)
    records = extract_script_messages(code, {record["offset"] for record in legacy})
    by_offset = {record["offset"]: record for record in records}
    for old in legacy:
        new = by_offset.get(old["offset"])
        if new is None or new["length"] != old["length"] or new["text"] != old["text"]:
            raise ValueError(f"dialogue entry at CODE 0x{old['offset']:x} is not a standalone message")
    legacy_by_offset = {record["offset"]: record for record in legacy}

    records, chapters = enrich_text_records(code, records, data)
    # A speaker is set by a "78 54 00 00 00" call statement right before the
    # message; narration has none.  Legacy entries keep their sec5-json name.
    speakers = extract_speaker_events(code)
    speaker_offsets = [offset for offset, _ in speakers]
    previous_end = 0
    for record in records:
        old = legacy_by_offset.get(record["offset"])
        if old is not None:
            name = old.get("name")
        else:
            lo = bisect.bisect_right(speaker_offsets, previous_end)
            hi = bisect.bisect_left(speaker_offsets, record["offset"])
            name = speakers[hi - 1][1] if hi > lo else None
        record.pop("name", None)
        if name:
            record["name"] = name
        previous_end = record["offset"] + record["length"]

    chapter_dir.mkdir(parents=True, exist_ok=True)
    grouped: dict[str, list[dict[str, Any]]] = {chapter["file"]: [] for chapter in chapters}
    for record in records:
        entry: dict[str, Any] = {"name": record["name"]} if record.get("name") else {}
        entry["message"] = record["text"]
        grouped[record["chapter_file"]].append(entry)
    for filename, chapter_entries in grouped.items():
        (chapter_dir / filename).write_text(json.dumps(chapter_entries, ensure_ascii=False, indent=2), encoding="utf-8")

    map_output.parent.mkdir(parents=True, exist_ok=True)
    mapping = {
        "format": "sas5-sec5-code-map-v2",
        "source": str(path),
        "code_file_offset": code_offset,
        "encoding": "cp932",
        "chapters": chapters,
        "entries": [
            {
                "index": i,
                "file_offset": code_offset + record["offset"],
                "code_offset": record["offset"],
                "byte_length": record["length"],
                "message": record["text"],
                **({"name": record["name"]} if record.get("name") else {}),
                "source": record.get("source"),
                "chapter_file": record.get("chapter_file"),
                "legacy": record["offset"] in legacy_by_offset,
            }
            for i, record in enumerate(records)
        ],
    }
    map_output.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "entries": len(records),
        "legacy_entries": len(legacy),
        "new_entries": len(records) - len(legacy),
        "multiline_entries": sum(1 for record in records if "\n" in record["text"]),
        "ruby_entries": sum(1 for record in records if "<ruby>" in record["text"]),
        "chapters": len(chapters),
        "chapter_dir": str(chapter_dir),
        "map": str(map_output),
    }


# Display strings passed as 7a literals to script calls ``1b 12 00`` whose first
# payload starts with ``78 <function u32>``: 0x73 adds a choice button, 0x68
# sets the episode label (slot 0) / scene title (slot 2) shown in save slots.
LITERAL_FUNCTIONS = {0x73: "choices.json", 0x68: "scene_titles.json"}


def extract_call_literals(code: bytes) -> list[dict[str, Any]]:
    """Non-ASCII 7a string literals passed to LITERAL_FUNCTIONS calls."""
    records: list[dict[str, Any]] = []
    for kind, start, _ in scan_script_items(code):
        if kind != "stmt" or code[start + 1 : start + 3] != b"\x12\x00":
            continue
        payloads = _parse_statement(code, start)[1]
        if not payloads:
            continue
        payload_start, payload_end = payloads[0]
        if code[payload_start] != 0x78 or u32(code, payload_start + 1) not in LITERAL_FUNCTIONS:
            continue
        function = u32(code, payload_start + 1)
        tokens, ok = _tokenize_expression(code, payload_start, payload_end, False)
        if not ok:
            raise ValueError(f"cannot tokenize call 0x{function:x} at CODE 0x{start:x}")
        found = []
        for pos, token in tokens:
            if token != 0x7A or code[pos + 1] != 0:
                continue
            text_start = pos + 3
            text = code[text_start : text_start + code[pos + 2]].decode("cp932")
            if any(ord(char) >= 0x80 for char in text):
                found.append((text_start, text))
        if len(found) > 1:
            raise ValueError(f"call 0x{function:x} at CODE 0x{start:x} has several display literals")
        for text_start, text in found:
            records.append(
                {
                    "offset": text_start,
                    "length": code[text_start - 1],
                    "text": text,
                    "function": function,
                    "payload_length_offset": payload_start - 2,
                    "file": LITERAL_FUNCTIONS[function],
                }
            )
    return records


def sec5_json_literals(path: Path, chapter_dir: Path, map_output: Path) -> dict[str, Any]:
    """Extract choice texts and scene titles as VNTT JSON plus a literal map for sec5-patch --literals."""
    data = path.read_bytes()
    code_offset = None
    encrypted = None
    for tag, pos, _, block in sec5_blocks(data):
        if tag == "CODE":
            code_offset = pos + 8
            encrypted = block
            break
    if encrypted is None or code_offset is None:
        raise ValueError("SEC5 does not contain a CODE block")
    code = decrypt_code(encrypted)
    # enrich_text_records only adds the dialogue chapter file (informational).
    records, _ = enrich_text_records(code, extract_call_literals(code), data)

    files = list(dict.fromkeys(LITERAL_FUNCTIONS.values()))
    grouped: dict[str, list[dict[str, Any]]] = {filename: [] for filename in files}
    for record in records:
        grouped[record["file"]].append({"message": record["text"]})
    chapter_dir.mkdir(parents=True, exist_ok=True)
    for filename, entries in grouped.items():
        (chapter_dir / filename).write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")

    mapping = {
        "format": "sas5-sec5-literal-map-v1",
        "source": str(path),
        "code_file_offset": code_offset,
        "encoding": "cp932",
        "chapters": [{"file": filename, "entries": len(grouped[filename])} for filename in files],
        "entries": [
            {
                "index": i,
                "file_offset": code_offset + record["offset"],
                "code_offset": record["offset"],
                "byte_length": record["length"],
                "payload_length_offset": record["payload_length_offset"],
                "function": record["function"],
                "message": record["text"],
                "source": record.get("source"),
                "chapter": record.get("chapter_file"),
                "chapter_file": record["file"],
            }
            for i, record in enumerate(records)
        ],
    }
    map_output.parent.mkdir(parents=True, exist_ok=True)
    map_output.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "entries": len(records),
        **{filename: len(grouped[filename]) for filename in files},
        "chapter_dir": str(chapter_dir),
        "map": str(map_output),
    }


def encode_literal(text: str, mapping: list[str]) -> bytes:
    """Encode a one-line 7a string literal (no newline/ruby, at most 255 bytes)."""
    if "\n" in text or "\r" in text:
        raise ValueError("literal text cannot contain a line break")
    encoded = _encode_text_lines(text, mapping)
    if len(encoded) > 0xFF:
        raise ValueError(f"literal text is {len(encoded)} bytes, the limit is 255")
    return encoded


# msg.sal ``name(name, dname, expr, voice, vpan, vvol)``.  Slot 0 is the
# character key used for sprites, voice classes, colours and pan positions; the
# name plate and backlog show dname, which defaults to the key when omitted.
SPEAKER_FUNCTION = 0x54
DNAME_SLOT_PREFIX = b"\x79\x03\x7a\x00"
DNAME_SLOT_SUFFIX = b"\x42\x7b\x02"


def extract_speaker_calls(code: bytes) -> list[dict[str, Any]]:
    """name() calls: key literal, optional dname literal and where a dname slot goes."""
    calls: list[dict[str, Any]] = []
    for kind, start, _ in scan_script_items(code):
        if kind != "stmt" or code[start + 1 : start + 3] != b"\x12\x00":
            continue
        payloads = _parse_statement(code, start)[1]
        if not payloads:
            continue
        payload_start, payload_end = payloads[0]
        if code[payload_start] != 0x78 or u32(code, payload_start + 1) != SPEAKER_FUNCTION:
            continue
        tokens, ok = _tokenize_expression(code, payload_start, payload_end, False)
        key_header = payload_start + 7
        key_end = key_header + 3 + code[key_header + 2]
        if (
            not ok
            or code[payload_start + 5 : key_header] != b"\x79\x01"
            or code[key_header : key_header + 2] != b"\x7a\x00"
            or code[key_end : key_end + 3] != b"\x42\x7b\x00"
        ):
            raise ValueError(f"unexpected name() call layout at CODE 0x{start:x}")
        record: dict[str, Any] = {
            "statement": start,
            "payload_length_offset": payload_start - 2,
            "key": code[key_header + 3 : key_end].decode("cp932"),
            "dname_insert": key_end + 3,
        }
        after = key_end + 3
        if code[after : after + 4] == DNAME_SLOT_PREFIX:
            dname_offset = after + 5
            dname_end = dname_offset + code[after + 4]
            if code[dname_end : dname_end + 3] != DNAME_SLOT_SUFFIX:
                raise ValueError(f"unexpected dname slot at CODE 0x{start:x}")
            record["dname_offset"] = dname_offset
            record["dname"] = code[dname_offset:dname_end].decode("cp932")
        elif any(token == 0x7B and code[pos + 1] == 2 for pos, token in tokens):
            raise ValueError(f"name() call at CODE 0x{start:x} sets dname from an expression")
        calls.append(record)
    return calls


def load_translation_entries(path: Path, mapping_doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Load one VNTT JSON file, or chapter JSON files paired with map entries by chapter_file."""
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8-sig"))
    if not path.is_dir():
        raise FileNotFoundError(path)
    chapters = mapping_doc.get("chapters", [])
    files = [chapter["file"] for chapter in chapters]
    expected = {chapter["file"]: chapter.get("entries") for chapter in chapters}
    if not files:
        files = [item.name for item in sorted(path.glob("*.json"))]
    per_file: dict[str, list[Any]] = {}
    for filename in files:
        chapter_path = path / filename
        if not chapter_path.exists():
            # Translation tools often drop empty [] chapter files.
            if expected.get(filename) == 0:
                per_file[filename] = []
                continue
            raise FileNotFoundError(chapter_path)
        chapter_entries = json.loads(chapter_path.read_text(encoding="utf-8-sig"))
        if not isinstance(chapter_entries, list):
            raise ValueError(f"{chapter_path} is not a VNTT JSON array")
        if expected.get(filename) is not None and len(chapter_entries) != expected[filename]:
            raise ValueError(
                f"{chapter_path} has {len(chapter_entries)} entries, map expects {expected[filename]}"
            )
        per_file[filename] = chapter_entries
    map_entries = mapping_doc.get("entries", [])
    if map_entries and all(entry.get("chapter_file") in per_file for entry in map_entries):
        cursors = dict.fromkeys(per_file, 0)
        result = []
        for entry in map_entries:
            filename = entry["chapter_file"]
            rows = per_file[filename]
            if cursors[filename] >= len(rows):
                raise ValueError(f"{filename} has fewer entries than the map")
            result.append(rows[cursors[filename]])
            cursors[filename] += 1
        for filename, rows in per_file.items():
            if cursors[filename] != len(rows):
                raise ValueError(f"{filename} has {len(rows)} entries, map uses {cursors[filename]}")
        return result
    return [row for filename in files for row in per_file[filename]]


def patch_sec5(
    source: Path,
    translation_json: Path,
    mapping_json: Path,
    output: Path,
    sjis_ext: Path | None,
    output_map: Path | None,
    literal_json: Path | None = None,
    literal_map_json: Path | None = None,
    speaker_names_json: Path | None = None,
) -> dict[str, Any]:
    source_data = source.read_bytes()
    mapping_doc = json.loads(mapping_json.read_text(encoding="utf-8"))
    translation = load_translation_entries(translation_json, mapping_doc)
    map_entries = mapping_doc["entries"]
    if len(translation) != len(map_entries):
        raise ValueError(f"translation entry count {len(translation)} != map entry count {len(map_entries)}")

    code_start = mapping_doc.get("code_file_offset")
    if not isinstance(code_start, int):
        raise ValueError("mapping is missing code_file_offset")
    literal_doc: dict[str, Any] = {"entries": []}
    literal_translation: list[dict[str, Any]] = []
    if literal_map_json is not None:
        if literal_json is None:
            raise ValueError("literal translation is required with a literal map")
        literal_doc = json.loads(literal_map_json.read_text(encoding="utf-8"))
        if literal_doc.get("code_file_offset") != code_start:
            raise ValueError("literal map does not belong to the same SEC5 as the message map")
        literal_translation = load_translation_entries(literal_json, literal_doc)
        if len(literal_translation) != len(literal_doc["entries"]):
            raise ValueError(
                f"literal translation entry count {len(literal_translation)} != literal map entry count {len(literal_doc['entries'])}"
            )
    code_length = None
    czit_block = None
    for tag, pos, length, block in sec5_blocks(source_data):
        if tag == "CZIT":
            czit_block = (pos, block)
        elif tag == "CODE":
            if pos + 8 != code_start:
                raise ValueError("mapping CODE location does not match source SEC5")
            code_length = length
            encrypted_code = block
            code_block_pos = pos
    if code_length is None:
        raise ValueError("SEC5 does not contain a CODE block")

    original_code = decrypt_code(encrypted_code)
    tunnel_mapping = read_sjis_mapping(sjis_ext)
    validate_sjis_mapping(tunnel_mapping)
    # (old offset, old length, new bytes, new text, kind, entry index, text position inside new bytes)
    replacements: list[tuple[int, int, bytes, str, str, int, int]] = []
    for index, (row, record) in enumerate(zip(translation, map_entries)):
        old_offset = int(record["code_offset"])
        old_length = int(record["byte_length"])
        old_text = str(record["message"])
        if render_message_span(original_code, old_offset, old_offset + old_length) != old_text:
            raise ValueError(f"mapping mismatch at entry {index}, code offset 0x{old_offset:x}")
        if not isinstance(row, dict) or "message" not in row:
            raise ValueError(f"entry {index} must contain a message field")
        new_text = str(row["message"])
        try:
            new_bytes = encode_message(new_text, tunnel_mapping)
        except ValueError as error:
            raise ValueError(f"entry {index} ({record.get('chapter_file')}): {error}") from None
        replacements.append((old_offset, old_length, new_bytes, new_text, "message", index, 0))

    # A literal replacement spans from its payload's u16 length field to the
    # end of the string, so the length field and the 7a length byte move with it.
    for index, (row, record) in enumerate(zip(literal_translation, literal_doc["entries"])):
        text_offset = int(record["code_offset"])
        old_length = int(record["byte_length"])
        length_field = int(record["payload_length_offset"])
        header = text_offset - 3
        if (
            original_code[header : header + 3] != b"\x7a\x00" + bytes((old_length,))
            or original_code[text_offset : text_offset + old_length].decode("cp932", "replace") != record["message"]
            or not length_field + 2 <= header
        ):
            raise ValueError(f"literal mapping mismatch at entry {index}, code offset 0x{text_offset:x}")
        payload_length = struct.unpack_from("<H", original_code, length_field)[0]
        payload_end = length_field + 2 + payload_length
        if not text_offset + old_length < payload_end or original_code[payload_end - 1] != 0xFF:
            raise ValueError(f"literal entry {index} is outside its payload")
        prefix_tokens, prefix_ok = _tokenize_expression(original_code, length_field + 2, header, True)
        if not prefix_ok or any(token in EXPR_ABS_ADDRESS_TOKENS | EXPR_REL_ADDRESS_TOKENS for _, token in prefix_tokens):
            raise ValueError(f"literal entry {index} payload prefix is not a plain expression")
        if not isinstance(row, dict) or "message" not in row:
            raise ValueError(f"literal entry {index} must contain a message field")
        new_text = str(row["message"])
        try:
            literal = encode_literal(new_text, tunnel_mapping)
        except ValueError as error:
            raise ValueError(f"literal entry {index} ({record.get('chapter_file')}): {error}") from None
        new_payload_length = payload_length + len(literal) - old_length
        if not 0 < new_payload_length <= 0xFFFF:
            raise ValueError(f"literal entry {index} payload length out of range")
        new_bytes = (
            struct.pack("<H", new_payload_length)
            + original_code[length_field + 2 : header + 2]
            + bytes((len(literal),))
            + literal
        )
        old_span = text_offset + old_length - length_field
        replacements.append((length_field, old_span, new_bytes, new_text, "literal", index, len(new_bytes) - len(literal)))

    # Speaker display names: give every name() call a dname so the name plate
    # and backlog show the translation while the key keeps driving sprites,
    # voices and colours.  An existing dname literal is replaced instead.
    speaker_edits = 0
    if speaker_names_json is not None:
        table = json.loads(speaker_names_json.read_text(encoding="utf-8"))
        speakers = table.get("speakers", {})
        display_names = table.get("display_names", {})
        calls = extract_speaker_calls(original_code)
        missing = sorted(
            {call["key"] for call in calls if "dname" not in call and call["key"] not in speakers}
            | {call["dname"] for call in calls if "dname" in call and call["dname"] not in display_names}
        )
        if missing:
            raise ValueError(f"speaker name table is missing: {', '.join(missing)}")
        for index, call in enumerate(calls):
            length_field = call["payload_length_offset"]
            if "dname" in call:
                old_text, new_text = call["dname"], str(display_names[call["dname"]])
                cut = call["dname_offset"] - 1
                old_end = call["dname_offset"] + original_code[cut]
            else:
                old_text, new_text = call["key"], str(speakers[call["key"]])
                cut = old_end = call["dname_insert"]
            if new_text == old_text:
                continue
            try:
                literal = encode_literal(new_text, tunnel_mapping)
            except ValueError as error:
                raise ValueError(f"speaker name {old_text!r}: {error}") from None
            if "dname" in call:
                tail, text_end = bytes((len(literal),)) + literal, 0
            else:
                tail = DNAME_SLOT_PREFIX + bytes((len(literal),)) + literal + DNAME_SLOT_SUFFIX
                text_end = len(DNAME_SLOT_SUFFIX)
            payload_length = struct.unpack_from("<H", original_code, length_field)[0]
            new_payload_length = payload_length + len(tail) - (old_end - cut)
            if new_payload_length > 0xFFFF:
                raise ValueError(f"name() call at CODE 0x{call['statement']:x}: payload too long")
            new_bytes = struct.pack("<H", new_payload_length) + original_code[length_field + 2 : cut] + tail
            text_pos = len(new_bytes) - text_end - len(literal)
            replacements.append((length_field, old_end - length_field, new_bytes, new_text, "speaker", index, text_pos))
            speaker_edits += 1

    replacements.sort(key=lambda item: item[0])
    for left, right in zip(replacements, replacements[1:]):
        if left[0] + left[1] > right[0]:
            raise ValueError("overlapping text ranges in mapping")

    replacement_ranges = [(start, old_length, len(new_bytes)) for start, old_length, new_bytes, *_ in replacements]
    map_offset = _make_offset_mapper(replacement_ranges)
    new_code = bytearray()
    cursor = 0
    for old_offset, old_length, new_bytes, *_ in replacements:
        new_code.extend(original_code[cursor:old_offset])
        new_code.extend(new_bytes)
        cursor = old_offset + old_length
    new_code.extend(original_code[cursor:])

    # Relocate every CODE-address operand found by tokenizing statement
    # payloads and raw aemvm code: absolute 08/0b/0e/70 and relative
    # 09/0c/0f/12 (s32 from the end of the operand).  Relative branches that
    # skip over dialogue are what break when only 0x70 is fixed.
    text_ranges = [(start, start + old_length) for start, old_length, _, _, kind, _, _ in replacements if kind == "message"]
    refs, unresolved = find_code_address_refs(original_code, text_ranges)
    instruction_starts = {i for i, value in enumerate(original_code) if value == 0x1B}
    code_size = len(original_code)
    relocations = 0
    changed_refs = {"abs": 0, "rel": 0}
    for operand, kind, target in refs:
        if not 0 <= target <= code_size:
            raise ValueError(f"{kind} CODE reference at 0x{operand:x} points outside CODE: 0x{target:x}")
        new_operand = map_offset(operand)
        if kind == "abs":
            value = map_offset(target)
            struct.pack_into("<I", new_code, new_operand, value)
            changed_refs[kind] += value != target
        else:
            value = map_offset(target) - (new_operand + 4)
            struct.pack_into("<i", new_code, new_operand, value)
            changed_refs[kind] += value != target - (operand + 4)
        relocations += 1

    # Bytes that could not be tokenized must not hide a shifted reference.
    def maps_inside(offset: int) -> bool:
        try:
            map_offset(offset)
        except ValueError:
            return True
        return False

    suspicious = []
    for start, end in unresolved:
        for pos in range(start, max(start, end - 4)):
            token = original_code[pos]
            if token in EXPR_ABS_ADDRESS_TOKENS:
                target = u32(original_code, pos + 1)
                shifted = target in instruction_starts and (maps_inside(target) or map_offset(target) != target)
            elif token in EXPR_REL_ADDRESS_TOKENS:
                target = pos + 5 + struct.unpack_from("<i", original_code, pos + 1)[0]
                shifted = target in instruction_starts and (
                    maps_inside(target)
                    or maps_inside(pos + 5)
                    or map_offset(target) - map_offset(pos + 5) != target - (pos + 5)
                )
            else:
                continue
            if shifted:
                suspicious.append(f"0x{pos:x}")
    if suspicious:
        raise ValueError("possible untokenized CODE references would shift: " + ", ".join(suspicious[:20]))

    # CZIT maps each .sal source to its CODE start offset; the engine parses
    # it, so keep it in sync with the shifted CODE.  Its size is unchanged.
    prefix = bytearray(source_data[:code_block_pos])
    czit_relocations = 0
    if czit_block is not None:
        czit_pos, czit_data = czit_block
        if czit_pos > code_block_pos:
            raise ValueError("CZIT after CODE is not supported")
        new_czit, czit_relocations = relocate_czit(czit_data, map_offset, instruction_starts)
        prefix[czit_pos + 8 : czit_pos + 8 + len(new_czit)] = new_czit

    encrypted_new_code = encrypt_code(bytes(new_code))
    code_end = code_block_pos + 8 + code_length
    rebuilt = bytes(prefix) + b"CODE" + U32.pack(len(encrypted_new_code)) + encrypted_new_code + source_data[code_end:]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(rebuilt)

    if sjis_ext is not None:
        write_sjis_mapping(sjis_ext, tunnel_mapping)

    new_map_entries = []
    new_literal_entries = []
    for old_offset, _, new_bytes, new_text, kind, index, text_pos in replacements:
        new_offset = map_offset(old_offset) + text_pos
        if kind == "speaker":
            continue
        if kind == "literal":
            record = literal_doc["entries"][index]
            new_literal_entries.append(
                {
                    "index": index,
                    "file_offset": code_start + new_offset,
                    "code_offset": new_offset,
                    "byte_length": len(new_bytes) - text_pos,
                    "payload_length_offset": map_offset(old_offset),
                    "function": record.get("function"),
                    "message": new_text,
                    **({"chapter": record["chapter"]} if record.get("chapter") else {}),
                    **({"chapter_file": record["chapter_file"]} if record.get("chapter_file") else {}),
                }
            )
            continue
        row, record = translation[index], map_entries[index]
        new_map_entries.append(
            {
                "index": index,
                "file_offset": code_start + new_offset,
                "code_offset": new_offset,
                "byte_length": len(new_bytes),
                "message": new_text,
                **({"name": row["name"]} if isinstance(row, dict) and row.get("name") else {}),
                **({"source": record.get("source")} if record.get("source") else {}),
                **({"chapter_file": record.get("chapter_file")} if record.get("chapter_file") else {}),
            }
        )
    new_map_entries.sort(key=lambda item: item["index"])
    new_literal_entries.sort(key=lambda item: item["index"])
    if output_map is not None:
        output_map.parent.mkdir(parents=True, exist_ok=True)
        output_map.write_text(
            json.dumps(
                {
                    "format": mapping_doc.get("format", "sas5-sec5-code-map-v1"),
                    "source": str(output),
                    "code_file_offset": code_start,
                    "encoding": "cp932+sjis-tunnel",
                    "entries": new_map_entries,
                    **({"literals": new_literal_entries} if new_literal_entries else {}),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    return {
        "output": str(output),
        "old_code_bytes": len(original_code),
        "new_code_bytes": len(new_code),
        "code_delta": len(new_code) - len(original_code),
        "entries": len(new_map_entries),
        "literal_entries": len(new_literal_entries),
        **({"speaker_name_edits": speaker_edits} if speaker_names_json is not None else {}),
        "relocations": relocations,
        "changed_abs_refs": changed_refs["abs"],
        "changed_rel_refs": changed_refs["rel"],
        "untokenized_spans": len(unresolved),
        "czit_relocations": czit_relocations,
        "sjis_tunnel_entries": len(tunnel_mapping),
    }


def cmd_list(args: argparse.Namespace) -> None:
    print(json.dumps(inspect(Path(args.path)), ensure_ascii=False, indent=2))


def cmd_extract(args: argparse.Namespace) -> None:
    print(json.dumps(extract_archive(Path(args.path), Path(args.output)), ensure_ascii=False, indent=2))


def cmd_pack(args: argparse.Namespace) -> None:
    print(json.dumps(pack_archive(Path(args.source), Path(args.output)), ensure_ascii=False, indent=2))


def cmd_sec5_json(args: argparse.Namespace) -> None:
    print(
        json.dumps(
            sec5_json(
                Path(args.path),
                Path(args.output),
                Path(args.map) if args.map else None,
                Path(args.decoded) if args.decoded else None,
                Path(args.chapter_dir) if args.chapter_dir else None,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_sec5_json_full(args: argparse.Namespace) -> None:
    print(json.dumps(sec5_json_full(Path(args.path), Path(args.chapter_dir), Path(args.map)), ensure_ascii=False, indent=2))


def cmd_sec5_json_literals(args: argparse.Namespace) -> None:
    print(json.dumps(sec5_json_literals(Path(args.path), Path(args.chapter_dir), Path(args.map)), ensure_ascii=False, indent=2))


def cmd_sec5_patch(args: argparse.Namespace) -> None:
    print(
        json.dumps(
            patch_sec5(
                Path(args.path),
                Path(args.translation),
                Path(args.map),
                Path(args.output),
                Path(args.sjis_ext) if args.sjis_ext else None,
                Path(args.output_map) if args.output_map else None,
                Path(args.literals[0]) if args.literals else None,
                Path(args.literals[1]) if args.literals else None,
                Path(args.speaker_names) if args.speaker_names else None,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("list")
    p.add_argument("path")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("extract")
    p.add_argument("path")
    p.add_argument("output")
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("pack")
    p.add_argument("source", help="directory containing manifest.json")
    p.add_argument("output")
    p.set_defaults(func=cmd_pack)

    p = sub.add_parser("sec5-json")
    p.add_argument("path")
    p.add_argument("output")
    p.add_argument("--map")
    p.add_argument("--decoded")
    p.add_argument("--chapter-dir", help="also write one VNTT JSON array per .sal source")
    p.set_defaults(func=cmd_sec5_json)

    p = sub.add_parser("sec5-json-full")
    p.add_argument("path", help="original SEC5")
    p.add_argument("chapter_dir", help="output folder for one VNTT JSON array per .sal source")
    p.add_argument("--map", required=True, help="map JSON for sec5-patch")
    p.set_defaults(func=cmd_sec5_json_full)

    p = sub.add_parser("sec5-json-literals")
    p.add_argument("path", help="original SEC5")
    p.add_argument("chapter_dir", help="output folder for choices.json and scene_titles.json")
    p.add_argument("--map", required=True, help="literal map JSON for sec5-patch --literals")
    p.set_defaults(func=cmd_sec5_json_literals)

    p = sub.add_parser("sec5-patch")
    p.add_argument("path", help="original SEC5")
    p.add_argument("translation", help="VNTT JSON array with the same message count")
    p.add_argument("map", help="map JSON emitted by sec5-json or sec5-json-full")
    p.add_argument("output", help="patched SEC5")
    p.add_argument("--sjis-ext", help="write/update VNTextProxy sjis_ext.bin")
    p.add_argument("--output-map", help="write a map for the patched SEC5")
    p.add_argument(
        "--literals",
        nargs=2,
        metavar=("TRANSLATION", "MAP"),
        help="also patch choices/scene titles emitted by sec5-json-literals",
    )
    p.add_argument(
        "--speaker-names",
        metavar="NAMES",
        help='JSON {"speakers": {key: name}, "display_names": {dname: name}} shown on the name plate and backlog',
    )
    p.set_defaults(func=cmd_sec5_patch)
    return parser


if __name__ == "__main__":
    try:
        parsed = build_parser().parse_args()
        parsed.func(parsed)
    except Exception as exc:  # keep CLI errors readable in PowerShell
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
