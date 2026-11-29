#!/usr/bin/env python3
"""Verify ShiinaRio scenario .TXT writeback and optional SJIS tunnel decoding.

Checks that:
- raw .TXT, patched .TXT, source VNTT JSON, and translated VNTT JSON file sets match;
- line counts and CRLF/LF endings are preserved line-by-line;
- non-message lines (blank lines, ';' comments, '$' commands, and unpatched speaker
  labels) remain byte-identical;
- every message (and speaker label when --apply-names is passed) decodes back to
  the exact translated JSON string without control characters or command prefixes.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Callable, Iterator


LEADS = [*range(0x81, 0xA0), *range(0xE0, 0xFC)]
PRINTABLE_AVOID = {0x2C}
DEFAULT_AVOID = {0x09, 0x0A, 0x0D, 0x20, 0x2C}


def build_decoder(tunnel_map: Path | None, default_tunnel: bool) -> tuple[Callable[[bytes], str], int]:
    if tunnel_map is None:
        return (lambda data: data.decode("cp932")), 0

    mapping = tunnel_map.read_bytes().decode("utf-16-le")
    if len(mapping) != len(set(mapping)):
        raise ValueError(f"Duplicate characters in tunnel map: {tunnel_map}")

    first_low = 0x01 if default_tunnel else 0x21
    avoid = DEFAULT_AVOID if default_tunnel else PRINTABLE_AVOID
    trails = [b for b in range(first_low, 0x40) if b not in avoid]
    slots = ((hi, lo) for hi in LEADS for lo in trails)
    tunnel = {bytes((hi, lo)): ch for (hi, lo), ch in zip(slots, mapping, strict=False)}
    if len(tunnel) != len(mapping):
        raise ValueError(f"Tunnel map exceeds capacity ({len(mapping)} > {len(tunnel)})")

    lead_set = frozenset(LEADS)

    def decode(data: bytes) -> str:
        out: list[str] = []
        i = 0
        while i < len(data):
            end = i + (2 if data[i] in lead_set else 1)
            key = data[i:end]
            out.append(tunnel[key] if key in tunnel else key.decode("cp932"))
            i = end
        return "".join(out)

    return decode, len(mapping)


def iter_lines(path: Path, decoder: Callable[[bytes], str]) -> Iterator[tuple[str, bytes, bytes]]:
    with path.open("rb") as handle:
        for raw_line in handle:
            stripped = raw_line.rstrip(b"\r\n")
            ending = raw_line[len(stripped):]
            yield decoder(stripped), ending, raw_line


def read_json(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, help="Work folder containing raw/, patched-raw/, and optional sjis_ext.bin")
    parser.add_argument("--raw", type=Path, help="Original CP932 .TXT folder (overrides --work/raw)")
    parser.add_argument("--patched", type=Path, help="Patched .TXT folder (overrides --work/patched-raw)")
    parser.add_argument("--source-json", type=Path, required=True, help="Untranslated VNTT JSON folder")
    parser.add_argument("--translated-json", type=Path, required=True, help="Translated VNTT JSON folder")
    parser.add_argument("--tunnel-map", type=Path, help="Path to sjis_ext.bin (auto-used from --work if present)")
    parser.add_argument("--no-tunnel", action="store_true", help="Decode patched .TXT as plain CP932")
    parser.add_argument("--default-tunnel", action="store_true", help="Use default 0x01..0x3F tunnel layout instead of printable 0x21..0x3F")
    parser.add_argument("--apply-names", action="store_true", help="Verify translated speaker labels (【name】) as well")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    raw_dir = args.raw or (args.work / "raw" if args.work else None)
    patched_dir = args.patched or (args.work / "patched-raw" if args.work else None)
    if raw_dir is None or patched_dir is None:
        raise SystemExit("Pass --work <dir> or both --raw <dir> and --patched <dir>.")

    tunnel_map: Path | None = None
    if not args.no_tunnel:
        if args.tunnel_map is not None:
            tunnel_map = args.tunnel_map
        elif args.work is not None and (args.work / "sjis_ext.bin").is_file():
            tunnel_map = args.work / "sjis_ext.bin"

    decoder, mapping_count = build_decoder(tunnel_map, args.default_tunnel)
    source_json = args.source_json.resolve()
    translated_json = args.translated_json.resolve()
    raw_dir = raw_dir.resolve()
    patched_dir = patched_dir.resolve()

    names = {p.stem.upper(): p.stem for p in translated_json.glob("*.json")}
    src_names = {p.stem.upper() for p in source_json.glob("*.json")}
    raw_names = {p.stem.upper() for p in raw_dir.glob("*.TXT")}
    patched_names = {p.stem.upper() for p in patched_dir.glob("*.TXT")}
    if set(names) != src_names or set(names) != raw_names or set(names) != patched_names:
        raise AssertionError("File stem mismatch across raw, patched, source JSON, and translated JSON folders.")

    raw_map = {p.stem.upper(): p for p in raw_dir.glob("*.TXT")}
    patched_map = {p.stem.upper(): p for p in patched_dir.glob("*.TXT")}
    src_map = {p.stem.upper(): p for p in source_json.glob("*.json")}
    dst_map = {p.stem.upper(): p for p in translated_json.glob("*.json")}

    messages = changed = nonmessage = raw_nonmessage_diff = 0
    speaker_labels = speaker_changed = 0
    nonmessage_diff: list[tuple] = []
    translation_diff: list[tuple] = []

    for key in sorted(names):
        stem = names[key]
        source = read_json(src_map[key])
        translated = read_json(dst_map[key])
        assert len(source) == len(translated), stem
        original = iter_lines(raw_map[key], lambda b: b.decode("cp932"))
        patched = iter_lines(patched_map[key], decoder)
        index = 0
        for row, ((old, e0, b0), (new, e1, b1)) in enumerate(zip(original, patched, strict=True), 1):
            assert e0 == e1, (stem, row)
            body = old.strip()
            if args.apply_names and body.startswith("【"):
                match = re.fullmatch(r"【([^】]+)】", old)
                assert match and match[1] == source[index].get("name"), (stem, row)
                entry = translated[index]
                label = entry.get("name") or next(iter(entry.get("names") or []), None)
                expected = f"【{label}】" if label else old
                if new != expected:
                    translation_diff.append((stem, row, index + 1, ascii(expected), ascii(new)))
                speaker_labels += 1
                speaker_changed += expected != old
                continue
            if not body or body.startswith((";", "$", "【")):
                if new != old:
                    nonmessage_diff.append((stem, row, ascii(old), ascii(new)))
                raw_nonmessage_diff += b0 != b1
                nonmessage += 1
                continue
            assert old == source[index]["message"], (stem, row, index + 1)
            expected = translated[index]["message"]
            assert expected.strip() and not re.search(r"[\x00-\x1f]", expected), (stem, index + 1)
            assert not expected.lstrip().startswith((";", "$", "【")), (stem, index + 1)
            if new != expected:
                translation_diff.append((stem, row, index + 1, ascii(expected), ascii(new)))
            changed += expected != old
            index += 1
        assert index == len(translated), (stem, index, len(translated))
        messages += index

    print(f"files={len(names)} messages={messages} changed={changed} mappings={mapping_count}")
    if args.apply_names:
        print(f"speaker_labels={speaker_labels} changed={speaker_changed}")
    print(f"nonmessage={nonmessage} nonmessage_diff={len(nonmessage_diff)} raw_nonmessage_diff={raw_nonmessage_diff}")
    print(f"translation_diff={len(translation_diff)}")
    for item in (translation_diff + nonmessage_diff)[:10]:
        print(item)
    return 0 if not (translation_diff or nonmessage_diff or raw_nonmessage_diff) else 1


if __name__ == "__main__":
    sys.exit(main())
