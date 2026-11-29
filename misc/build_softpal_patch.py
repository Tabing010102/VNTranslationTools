#!/usr/bin/env python3
"""Rebuild a SoftPal data.pac, sjis_ext.bin, and proxy config from VNTT JSON.

Supports both flat JSON files and chapter-split directories (with chapters.json).
Normalizes closing size tags like </s32> to SoftPal's native </s>, runs
VNTextPatch insertlocal, re-encrypts TEXT.DAT ($TEXT_LIST__), repacks data.pac
via SoftPalTool, and verifies round-trip archive integrity.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

MISC_DIR = Path(__file__).resolve().parent
VNTT_ROOT = MISC_DIR.parent
if str(MISC_DIR) not in sys.path:
    sys.path.insert(0, str(MISC_DIR))

from decrypt_softpal_text import decrypt, encrypt  # noqa: E402


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def normalize_entries(
    src: list[dict[str, str]],
    dst: list[dict[str, str]],
    label: str,
    edits: list[dict[str, object]],
) -> list[dict[str, str]]:
    if len(src) != len(dst):
        raise ValueError(f"{label}: line count mismatch (original={len(src)}, translation={len(dst)})")
    out: list[dict[str, str]] = []
    for line, (original, entry) in enumerate(zip(src, dst), 1):
        if entry.keys() != original.keys() or not all(isinstance(x, str) for x in entry.values()):
            raise ValueError(f"{label}:{line}: unexpected translation fields")
        updated = dict(entry)
        for field, before in updated.items():
            # SoftPal recognizes </s>, not </s32> etc. Restore a missing size
            # wrapper when the Japanese source wrapped the entire field.
            after = re.sub(r"</s\d+>", "</s>", before)
            wrapper = re.fullmatch(r"(<s\d+>).*?</s>", original[field], re.DOTALL)
            if wrapper and not re.search(r"</?s(?:\d+)?>", after):
                after = wrapper[1] + after + "</s>"
            if after != before:
                edits.append({"file": label, "line": line, "field": field, "before": before, "after": after})
                updated[field] = after
        out.append(updated)
    return out


def prepare_translation(source: Path, translation: Path, output: Path) -> Path:
    edits: list[dict[str, object]] = []
    if source.is_dir():
        manifest_path = source / "chapters.json"
        manifest_data = manifest_path.read_bytes()
        manifest = json.loads(manifest_data)
        expected = {item["file"] for item in manifest["chapters"]}
        actual = {p.relative_to(translation).as_posix() for p in (translation / "scenario").rglob("*.json")}
        if actual != expected or len(expected) != len(manifest["chapters"]):
            raise ValueError(f"Chapter list mismatch: missing={expected - actual}; extra={actual - expected}")

        merged: list[dict[str, str]] = []
        files: list[dict[str, object]] = []
        for item in manifest["chapters"]:
            name = item["file"]
            path = translation / name
            data = path.read_bytes()
            src = json.loads((source / name).read_bytes())
            dst = json.loads(data)
            if len(src) != item["lines"] or len(dst) != item["lines"]:
                raise ValueError(f"{name}: expected {item['lines']} lines, got original={len(src)} translation={len(dst)}")
            files.append(
                {
                    "file": name,
                    "sha256": sha256(data),
                    "modified": datetime.fromtimestamp(path.stat().st_mtime).isoformat(),
                }
            )
            merged.extend(normalize_entries(src, dst, name, edits))

        if len(merged) != manifest["sourceLines"]:
            raise ValueError("Merged translation line count does not match manifest")
        merged_path = output / "translated_merged.json"
        write_json(merged_path, merged)
        write_json(
            output / "translation_audit.json",
            {
                "translation_root": str(translation),
                "manifest_sha256": sha256(manifest_data),
                "chapters": len(files),
                "lines": len(merged),
                "files": files,
                "size_tag_normalizations": edits,
            },
        )
        print(f"Merged {len(files)} chapters and {len(merged)} rows; normalized {len(edits)} size tags.", flush=True)
        return merged_path

    src = json.loads(source.read_bytes())
    dst = json.loads(translation.read_bytes())
    merged = normalize_entries(src, dst, translation.name, edits)
    merged_path = output / "translated_merged.json"
    write_json(merged_path, merged)
    write_json(
        output / "translation_audit.json",
        {
            "translation_root": str(translation),
            "chapters": 1,
            "lines": len(merged),
            "size_tag_normalizations": edits,
        },
    )
    print(f"Loaded {len(merged)} rows; normalized {len(edits)} size tags.", flush=True)
    return merged_path


def run(log: Path, cwd: Path, exe: Path, *args: object) -> bytes:
    proc = subprocess.run(
        [str(x) for x in (exe, *args)],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    log.write_bytes(proc.stdout)
    proc.check_returncode()
    return proc.stdout


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original-pac", type=Path, required=True, help="untranslated SoftPal data.pac")
    parser.add_argument("--source-json", type=Path, required=True, help="extracted original JSON file or chapter directory")
    parser.add_argument("--translated-json", type=Path, required=True, help="translated JSON file or chapter directory")
    parser.add_argument("--output", type=Path, required=True, help="new output directory")
    parser.add_argument("--packer", type=Path, required=True, help="path to SoftPalTool.exe")
    parser.add_argument(
        "--vntt",
        type=Path,
        default=VNTT_ROOT / "Build" / "Release" / "VNTextPatch.exe",
        help="path to VNTextPatch.exe",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=VNTT_ROOT / "VNTranslationToolsConstants.json",
        help="path to VNTranslationToolsConstants.json",
    )
    parser.add_argument("--font", type=Path, action="append", default=[], help="font file(s) referenced by fontFiles in config")
    parser.add_argument("--expected-pac-sha256", type=str, default=None, help="optional SHA-256 check on original data.pac")
    args = parser.parse_args()

    original_pac = args.original_pac.resolve()
    output = args.output.resolve()
    if output.exists():
        raise ValueError(f"Output directory already exists: {output}")

    orig_pac_sha = sha256(original_pac.read_bytes())
    if args.expected_pac_sha256 and orig_pac_sha.lower() != args.expected_pac_sha256.lower():
        raise ValueError(f"Original PAC SHA-256 mismatch: expected {args.expected_pac_sha256}, got {orig_pac_sha}")

    output.mkdir(parents=True)
    merged_json = prepare_translation(args.source_json.resolve(), args.translated_json.resolve(), output)

    packer = args.packer.resolve()
    vntt = args.vntt.resolve()
    config = args.config.resolve()
    raw, template, runtime, packed, reextract = (
        output / name for name in ("raw", "script_original", "vntt_work", "script_patched", "reextract")
    )
    for path in (raw, template, runtime, packed, reextract):
        path.mkdir()

    run(output / "extract.log", output, packer, "-ea", original_pac, raw)
    shutil.copyfile(config, runtime / config.name)
    shutil.copyfile(config, output / config.name)
    for font_path in args.font:
        resolved_font = font_path.resolve()
        shutil.copyfile(resolved_font, runtime / resolved_font.name)

    for name in ("SCRIPT.SRC", "POINT.DAT"):
        shutil.copyfile(raw / name, template / name)
    original_text = decrypt((raw / "TEXT.DAT").read_bytes())
    (template / "TEXT.DAT").write_bytes(original_text)

    pac, mapping = output / "data.pac", output / "sjis_ext.bin"
    log = run(
        output / "vntt_insert.log",
        runtime,
        vntt,
        "insertlocal",
        template / "SCRIPT.SRC",
        merged_json,
        packed / "SCRIPT.SRC",
        mapping,
    )
    m = re.search(rb"Processed (\d+) operands", log)
    if not m:
        raise ValueError("VNTextPatch did not report processed operand count")
    operands = int(m.group(1))

    map_data = mapping.read_bytes()
    chars = map_data.decode("utf-16le")
    if "\0" in chars or len(chars) != len(set(chars)):
        raise ValueError("sjis_ext.bin contains NUL or duplicate entries")

    plaintext = (packed / "TEXT.DAT").read_bytes()
    if not plaintext.startswith(b"_" + original_text[1:16]):
        raise ValueError("Unexpected modification to the original TEXT.DAT 16-byte header")

    pack_source = output / "pack_source"
    shutil.copytree(raw, pack_source)
    shutil.copyfile(packed / "SCRIPT.SRC", pack_source / "SCRIPT.SRC")
    (pack_source / "TEXT.DAT").write_bytes(encrypt(plaintext))
    run(output / "pack.log", output, packer, "-wa", pack_source, pac)
    run(output / "reextract.log", output, packer, "-ea", pac, reextract)

    def file_hashes(folder: Path) -> dict[str, str]:
        return {p.name: sha256(p.read_bytes()) for p in folder.iterdir() if p.is_file()}

    before, after = file_hashes(raw), file_hashes(reextract)
    changed = sorted(name for name in before if before[name] != after.get(name))
    if before.keys() != after.keys() or changed != ["SCRIPT.SRC", "TEXT.DAT"]:
        raise ValueError(f"Unexpected PAC entries: count={len(after)} (orig={len(before)}) changed={changed}")
    if after != file_hashes(pack_source):
        raise ValueError("Round-trip archive contents differ from pack inputs")
    packed_text = (reextract / "TEXT.DAT").read_bytes()
    if packed_text[:12] != b"$TEXT_LIST__" or decrypt(packed_text)[1:] != plaintext[1:]:
        raise ValueError("TEXT.DAT encryption did not round-trip")

    write_json(
        output / "verification.json",
        {
            "entries": len(after),
            "changed_entries": changed,
            "operands": operands,
            "original_pac_sha256": orig_pac_sha,
            "pac_size": pac.stat().st_size,
            "pac_sha256": sha256(pac.read_bytes()),
            "mapping_entries": len(chars),
            "mapping_size": len(map_data),
            "mapping_sha256": sha256(map_data),
            "merged_translation_sha256": sha256(merged_json.read_bytes()),
            "script_sha256": after["SCRIPT.SRC"],
            "text_encrypted_sha256": after["TEXT.DAT"],
            "config_sha256": sha256(config.read_bytes()),
        },
    )
    print(f"Verified: {len(after)} PAC entries, {operands} operands, {len(chars)} tunnel mappings -> {output}")


if __name__ == "__main__":
    main()
