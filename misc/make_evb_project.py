#!/usr/bin/env python3
"""Generate an Enigma Virtual Box (.evb) project (and optionally build it via CLI).

Supports bundling loose files and directories under %DEFAULT FOLDER%. When --build
is given, stages inputs in a temporary ASCII directory so enigmavbconsole.exe works
even when the workspace path contains CJK or fullwidth characters.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape


def bool_str(flag: bool) -> str:
    return "true" if flag else "false"


def file_node(path: Path, name: str | None = None) -> str:
    resolved = path.resolve()
    node_name = name or resolved.name
    return (
        f"<File><Type>2</Type><Name>{escape(node_name)}</Name>"
        f"<File>{escape(str(resolved))}</File>"
        "<ActiveX>false</ActiveX><ActiveXInstall>false</ActiveXInstall><Action>0</Action>"
        "<OverwriteDateTime>false</OverwriteDateTime><OverwriteAttributes>false</OverwriteAttributes>"
        "<PassCommandLine>false</PassCommandLine></File>"
    )


def folder_node(name: str, children_xml: str) -> str:
    return (
        f"<File><Type>3</Type><Name>{escape(name)}</Name><Action>0</Action>"
        "<OverwriteDateTime>false</OverwriteDateTime><OverwriteAttributes>false</OverwriteAttributes>"
        f"<Files>{children_xml}</Files></File>"
    )


def entry_xml(path: Path) -> str:
    resolved = path.resolve()
    if resolved.is_file():
        return file_node(resolved)
    if resolved.is_dir():
        children = "".join(
            entry_xml(child) for child in sorted(resolved.iterdir(), key=lambda p: p.name.lower())
        )
        return folder_node(resolved.name, children)
    raise FileNotFoundError(f"Input path does not exist: {path}")


def registry_root(name: str) -> str:
    return (
        f"<Registry><Type>1</Type><Virtual>true</Virtual><Name>{name}</Name>"
        "<ValueType>0</ValueType><Value/><Registries/></Registry>"
    )


def build_evb_xml(
    input_exe: Path,
    output_exe: Path,
    items: list[Path],
    *,
    compress: bool = False,
    delete_on_exit: bool = False,
    share_virtual_system: bool = False,
    map_with_temp_file: bool = True,
    allow_virtual_exe: bool = True,
) -> bytes:
    entries = "".join(entry_xml(item) for item in items)
    registries = "".join(registry_root(n) for n in ("Classes", "User", "Machine", "Users", "Config"))
    xml = (
        '<?xml encoding="utf-16"?>\n<>'
        f"<InputFile>{escape(str(input_exe.resolve()))}</InputFile>"
        f"<OutputFile>{escape(str(output_exe.resolve()))}</OutputFile>"
        f"<Files><Enabled>true</Enabled><DeleteExtractedOnExit>{bool_str(delete_on_exit)}</DeleteExtractedOnExit>"
        f"<CompressFiles>{bool_str(compress)}</CompressFiles><Files>"
        f"{folder_node('%DEFAULT FOLDER%', entries)}"
        "</Files></Files>"
        f"<Registries><Enabled>false</Enabled><Registries>{registries}</Registries></Registries>"
        "<Packaging><Enabled>false</Enabled></Packaging>"
        f"<Options><ShareVirtualSystem>{bool_str(share_virtual_system)}</ShareVirtualSystem>"
        f"<MapExecutableWithTemporaryFile>{bool_str(map_with_temp_file)}</MapExecutableWithTemporaryFile>"
        f"<AllowRunningOfVirtualExeFiles>{bool_str(allow_virtual_exe)}</AllowRunningOfVirtualExeFiles></Options>"
        "</>"
    )
    return "\ufeff".encode("utf-16-le") + xml.encode("utf-16-le")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", "-i", type=Path, required=True, help="Original game EXE")
    parser.add_argument("--output", "-o", type=Path, required=True, help="Output packed EXE")
    parser.add_argument("--project", "-p", type=Path, help="Path to write .evb project file")
    parser.add_argument("--build", type=Path, nargs="?", const=Path(r"C:\Program Files (x86)\Enigma Virtual Box\enigmavbconsole.exe"),
                        help="Run enigmavbconsole.exe via an ASCII staging directory")
    parser.add_argument("--compress", action="store_true", help="Enable EVB file compression")
    parser.add_argument("--delete-on-exit", action="store_true", help="Delete extracted temporary files on exit")
    parser.add_argument("--share-virtual-system", action="store_true", help="Share virtual filesystem with child processes")
    parser.add_argument("items", type=Path, nargs="+", help="Files or folders to embed under %%DEFAULT FOLDER%%")
    return parser.parse_args()


def copy_item(src: Path, dst_dir: Path) -> Path:
    dst = dst_dir / src.name
    if src.is_dir():
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)
    return dst


def main() -> int:
    args = parse_args()
    if not args.input.is_file():
        raise FileNotFoundError(f"Input EXE not found: {args.input}")
    if args.project is None and args.build is None:
        raise SystemExit("Pass --project <file.evb>, --build [enigmavbconsole.exe], or both.")

    if args.project is not None:
        args.project.parent.mkdir(parents=True, exist_ok=True)
        args.project.write_bytes(
            build_evb_xml(
                args.input,
                args.output,
                args.items,
                compress=args.compress,
                delete_on_exit=args.delete_on_exit,
                share_virtual_system=args.share_virtual_system,
            )
        )
        print(f"project={args.project.resolve()}")

    if args.build is not None:
        console = args.build
        if not console.is_file():
            raise FileNotFoundError(f"enigmavbconsole.exe not found: {console}")
        with tempfile.TemporaryDirectory(prefix="evb_stage_") as tmp:
            stage = Path(tmp)
            staged_in = stage / "in" / args.input.name
            staged_out = stage / "out" / args.output.name
            staged_items_dir = stage / "items"
            staged_in.parent.mkdir(parents=True)
            staged_out.parent.mkdir(parents=True)
            staged_items_dir.mkdir(parents=True)
            shutil.copy2(args.input, staged_in)
            staged_items = [copy_item(item, staged_items_dir) for item in args.items]
            staged_proj = stage / "project.evb"
            staged_proj.write_bytes(
                build_evb_xml(
                    staged_in,
                    staged_out,
                    staged_items,
                    compress=args.compress,
                    delete_on_exit=args.delete_on_exit,
                    share_virtual_system=args.share_virtual_system,
                )
            )
            subprocess.run([str(console), str(staged_proj)], check=True)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(staged_out, args.output)
            print(f"output={args.output.resolve()} bytes={args.output.stat().st_size}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
