"""Build a Kirikiri 2 loose-file translation beside an untouched install tree."""

from __future__ import annotations

import argparse
import hashlib
import json
import mmap
import shutil
import sys
from pathlib import Path, PurePosixPath

MISC_DIR = Path(__file__).resolve().parent
if str(MISC_DIR) not in sys.path:
    sys.path.insert(0, str(MISC_DIR))

from krkr_xp3 import parse_xp3  # noqa: E402


DISABLE_MSGMAP_TOKEN = b"disablemsgmap(1)"
FORCE_DATA_XP3_TOKEN = b"forcedataxp3(1)"
OLD_DATA_XP3_NAME = b"data.xp3\0"
NEW_DATA_XP3_NAME = b"dat_.xp3\0"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def resolve_under(root: Path, path: Path) -> Path:
    return path if path.is_absolute() else (root / path)


def find_unique(buf: bytearray, needle: bytes, label: str) -> int:
    first = buf.find(needle)
    if first < 0:
        raise ValueError(f"{label} not found")
    if buf.find(needle, first + 1) >= 0:
        raise ValueError(f"{label} matched multiple offsets; specify manually")
    return first


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="workspace root directory")
    parser.add_argument("--install", type=Path, default=Path("install"), help="read-only game install directory")
    parser.add_argument("--exe-name", default="Mercuria.exe", help="original game executable name inside --install")
    parser.add_argument("--archive-name", default="data.xp3", help="main XP3 archive name inside --install")
    parser.add_argument(
        "--base",
        type=Path,
        default=Path("tmp/data_plain_runtime"),
        help="decrypted plaintext runtime directory containing startup.tjs",
    )
    parser.add_argument("--translated", type=Path, required=True, help="directory containing translated .ks files")
    parser.add_argument("--output-data", type=Path, required=True, help="loose data directory to create")
    parser.add_argument("--output-exe", type=Path, required=True, help="modified executable copy to create")
    parser.add_argument("--expected-ks", type=int, default=None, help="optional expected translated .ks count")
    args = parser.parse_args()

    root = args.root.resolve()
    install = resolve_under(root, args.install).resolve()
    base = resolve_under(root, args.base).resolve()
    translated = resolve_under(root, args.translated).resolve()
    output_data = resolve_under(root, args.output_data).resolve()
    output_exe = resolve_under(root, args.output_exe).resolve()

    if output_data.is_relative_to(install) or output_exe.is_relative_to(install):
        raise ValueError("install is read-only; choose separate output paths")
    if not base.is_dir() or not (base / "startup.tjs").is_file():
        raise FileNotFoundError(f"missing plaintext runtime tree: {base}")
    if output_data.exists() or output_exe.exists():
        raise FileExistsError("output already exists; choose a new path or remove only the previous build")

    original_exe = install / args.exe_name
    original_data = install / args.archive_name
    if not original_exe.is_file() or not original_data.is_file():
        raise FileNotFoundError(f"missing original executable or archive in {install}")

    translated_files = sorted(translated.rglob("*.ks"))
    if not translated_files:
        raise ValueError(f"no translated .ks files found in {translated}")
    if args.expected_ks is not None and len(translated_files) != args.expected_ks:
        raise ValueError(f"expected {args.expected_ks} translated KS files, found {len(translated_files)}")

    # Auto paths only index the immediate children of a directory. Register
    # every directory from the original archive instead of just its root.
    with original_data.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as archive:
        parents = {
            PurePosixPath(entry.name).parent
            for entry in parse_xp3(archive, show_log=False)
            if entry.name and "protected archive" not in entry.name.lower()
        }
    fallback = [f"{args.archive_name}>" + (p.as_posix() + "/" if p.parts else "") for p in sorted(parents)]

    exe = bytearray(original_exe.read_bytes())
    disable_msgmap_pos = find_unique(exe, DISABLE_MSGMAP_TOKEN, "disablemsgmap(1)") + len(b"disablemsgmap(")
    force_data_xp3_pos = find_unique(exe, FORCE_DATA_XP3_TOKEN, "forcedataxp3(1)") + len(b"forcedataxp3(")
    selector_pos = find_unique(exe, OLD_DATA_XP3_NAME, "data.xp3 selector")

    shutil.copytree(base, output_data)
    for source in translated_files:
        relative = source.relative_to(translated)
        target = output_data / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)

    # Let the original archive supply images, audio and untranslated resources.
    # The loose data paths are registered by the original Initialize.tjs after
    # this archive fallback, so a translated loose file wins by search order.
    bootstrap = ["// Register original archive assets before the loose project auto paths."]
    bootstrap.extend(f"Storages.addAutoPath(System.exePath + {json.dumps(p, ensure_ascii=False)});" for p in fallback)
    bootstrap.append(f'Scripts.execStorage(System.exePath + "{args.archive_name}>system/Initialize.tjs");')
    (output_data / "system/Initialize.tjs").write_text("\r\n".join(bootstrap) + "\r\n", encoding="utf-16", newline="")

    exe[disable_msgmap_pos] = ord("0")
    exe[force_data_xp3_pos] = ord("0")
    exe[selector_pos : selector_pos + len(NEW_DATA_XP3_NAME)] = NEW_DATA_XP3_NAME
    output_exe.parent.mkdir(parents=True, exist_ok=True)
    output_exe.write_bytes(exe)

    loose_count = sum(1 for _ in output_data.rglob("*.ks"))
    translated_count = sum(
        1 for source in translated_files if (output_data / source.relative_to(translated)).read_bytes() == source.read_bytes()
    )
    manifest = {
        "data_directory": str(output_data),
        "modified_executable": str(output_exe),
        "loose_ks_files": loose_count,
        "translated_ks_files": translated_count,
        "bootstrap": f"data/system/Initialize.tjs registers {args.archive_name} next to the running executable, then executes its original initializer",
        "archive_fallback_paths": len(fallback),
        "modified_exe_byte_offsets": [
            f"0x{disable_msgmap_pos:X}",
            f"0x{force_data_xp3_pos:X}",
            f"0x{selector_pos + 3:X}",
        ],
        "original_exe_sha256": sha256(original_exe),
        "original_data_xp3_sha256": sha256(original_data),
        "modified_exe_sha256": sha256(output_exe),
        "modified_values": {
            "disablemsgmap": 0,
            "forcedataxp3": 0,
            "acceptfilenameargument": 0,
            "project_selector": "dat_.xp3",
        },
    }
    (output_exe.parent / "loose_build_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
