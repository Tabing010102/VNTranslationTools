"""Reinsert the VNTT translation and export loose scripts or a test XP3."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

MISC_DIR = Path(__file__).resolve().parent
if str(MISC_DIR) not in sys.path:
    sys.path.insert(0, str(MISC_DIR))

from krkr_xp3 import pack_xp3, unpack_xp3  # noqa: E402


def file_map(root: Path, extension: str) -> dict[Path, Path]:
    return {p.relative_to(root): p for p in sorted(root.rglob(f"*.{extension}"))}


def read_json(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def resolve_under(root: Path, path: Path) -> Path:
    return path if path.is_absolute() else (root / path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="workspace root directory")
    parser.add_argument("--work", type=Path, required=True, help="new build directory")
    parser.add_argument("--loose", action="store_true", help="export only translated KS files under data/, without XP3")
    parser.add_argument(
        "--vntt-dir",
        type=Path,
        default=Path("tools"),
        help="directory containing VNTextPatch.exe and its DLLs/config",
    )
    parser.add_argument(
        "--ks-input",
        type=Path,
        default=Path("tmp/vntt_input_ks"),
        help="clean original .ks input directory",
    )
    parser.add_argument(
        "--reference-json",
        type=Path,
        default=Path("vntt_json_new"),
        help="reference JSON root, relative to --root unless absolute",
    )
    parser.add_argument(
        "--translations",
        type=Path,
        default=Path("vntt_json_new_译文/vntt_json_new"),
        help="translated JSON root, relative to --root unless absolute",
    )
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    root = args.root.resolve()
    work = resolve_under(root, args.work).resolve()
    vntt_source = resolve_under(root, args.vntt_dir).resolve()
    ks_input = resolve_under(root, args.ks_input).resolve()
    reference_root = resolve_under(root, args.reference_json).resolve()
    translations_root = resolve_under(root, args.translations).resolve()

    work.mkdir(parents=True, exist_ok=False)
    vntt = work / "vntt"
    vntt.mkdir()
    for pattern in ("*.dll", "VNTextPatch.exe", "VNTextPatch.exe.config", "names.xml"):
        for source in vntt_source.glob(pattern):
            shutil.copyfile(source, vntt / source.name)
    config = vntt / "VNTextPatch.exe.config"
    # The game already wraps text. VNTT's generic wrapper can split the game's
    # native [base'ruby] tags, which it doesn't recognize as a single unit.
    settings, count = re.subn(
        r'(key="ProportionalLineWidth" value=")[0-9]+',
        r"\g<1>1000000",
        config.read_text(encoding="utf-8-sig"),
    )
    if count != 1:
        raise ValueError("Expected one ProportionalLineWidth setting")
    config.write_text(settings, encoding="utf-8")

    reference = file_map(reference_root, "json")
    translations = file_map(translations_root, "json")
    if not reference or reference.keys() != translations.keys():
        raise ValueError("Translation paths do not match the original JSON paths")
    normalized = work / "normalized_json"
    translated_entries = normalized_fields = 0
    for relative, path in translations.items():
        original = read_json(reference[relative])
        rows = read_json(path)
        if len(original) != len(rows) or any(left.keys() != right.keys() for left, right in zip(original, rows)):
            raise ValueError(f"Translation structure mismatch: {relative}")
        if not (ks_input / relative.with_suffix(".ks")).is_file():
            raise FileNotFoundError(relative.with_suffix(".ks"))
        translated_entries += len(rows)
        for row in rows:
            message = row.get("message")
            if isinstance(message, str):
                row["message"] = re.sub(r"\r\n|\r|\n", "\r\n", message)
                normalized_fields += row["message"] != message
        target = normalized / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    def run_vntt(operation: str, *paths: Path) -> None:
        with (work / f"{operation}.log").open("wb") as log:
            subprocess.run(
                [str(vntt / "VNTextPatch.exe"), operation, *map(str, paths)],
                cwd=vntt,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
            )

    patched = work / "ks"
    patched.mkdir()
    run_vntt("insertlocal", ks_input, normalized, patched)
    originals = file_map(ks_input, "ks")
    staged = file_map(patched, "ks")
    if not originals or originals.keys() != staged.keys():
        raise ValueError("VNTT output scripts do not match input paths; see insertlocal.log")
    modified = {relative for relative, path in staged.items() if path.read_bytes() != originals[relative].read_bytes()}
    if modified != {p.with_suffix(".ks") for p in translations}:
        raise ValueError("Modified KS paths do not match the translation files")
    for path in (staged[relative] for relative in modified):
        if not path.read_bytes().startswith(b"\xff\xfe"):
            raise ValueError(f"Missing UTF-16LE BOM: {path}")
        path.read_text(encoding="utf-16")

    if args.loose:
        verify_root = work / "data"
        for relative in sorted(modified):
            target = verify_root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(staged[relative], target)
        expected = modified
    else:
        archive = work / "patch.xp3"
        verify_root = work / "unpacked"
        with (work / "pack.log").open("w", encoding="utf-8") as log, contextlib.redirect_stdout(log):
            pack_xp3(patched, archive, "all", protected=False)
        with (work / "unpack.log").open("w", encoding="utf-8") as log, contextlib.redirect_stdout(log):
            unpack_xp3(archive, verify_root)
        expected = set(staged)
    readback = file_map(verify_root, "ks")
    if set(readback) != expected or any(readback[p].read_bytes() != staged[p].read_bytes() for p in expected):
        raise ValueError("Exported files do not match staged scripts byte for byte")

    reextracted = work / "reextracted_json"
    reextracted.mkdir()
    run_vntt("extractlocal", verify_root, reextracted)
    reextraction = file_map(reextracted, "json")
    if reextraction.keys() != translations.keys():
        raise ValueError("Re-extracted JSON paths do not match the translation files")
    different = [p.as_posix() for p, path in reextraction.items() if read_json(path) != read_json(normalized / p)]
    report = {
        "translation_files": len(translations),
        "translation_entries": translated_entries,
        "normalized_message_line_endings": normalized_fields,
        "modified_utf16le_scripts": len(modified),
        "reextraction_different_files": different,
    }
    if args.loose:
        report.update(
            loose_files=len(readback),
            loose_bytes=sum(p.stat().st_size for p in readback.values()),
        )
        hashes = [f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {rel.as_posix()}" for rel, path in readback.items()]
        (work / "loose_files.sha256").write_text("\n".join(hashes) + "\n", encoding="utf-8")
    else:
        report.update(
            archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
            archive_size=archive.stat().st_size,
            xp3_roundtrip_identical_files=len(readback),
        )
    (work / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
