"""Build the three-file non-EVB edition from an existing loose translation package."""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path


HERE = Path(__file__).resolve().parent


def sha(file: Path) -> str:
    return hashlib.sha256(file.read_bytes()).hexdigest()


def build(loose: Path, out: Path, name: str, temp_root: Path | None = None) -> None:
    files = [p for p in (loose / "data").rglob("*") if p.is_file()]
    if loose / "data/startup.tjs" not in files:
        raise RuntimeError(f"Missing loose project in {loose}")
    unsupported = [p for p in files if p.suffix.lower() not in {".ks", ".tjs", ".csv", ".txt"}]
    if unsupported:
        raise RuntimeError("Unexpected translation asset type: " + str(unsupported[0]))
    files += [
        loose / item
        for item in (
            "Mercuria_loose.exe",
            "Mercuria_loose.exe.emb",
            "LoaderDll.dll",
            "LocaleEmulator.dll",
            "Locale-Emulator-COPYING",
            "Locale-Emulator-COPYING.LESSER",
        )
    ]
    artifacts = [name + ".dat", name + ".exe", "version.dll"]
    if out.exists() and any(p.name not in artifacts for p in out.iterdir()):
        raise RuntimeError("Unexpected files in output directory: " + str(out))
    if temp_root is not None:
        temp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=temp_root) as temp:
        stage = Path(temp)
        dat = stage / artifacts[0]
        with zipfile.ZipFile(dat, "w") as z:
            for p in sorted(files):
                entry = zipfile.ZipInfo(p.relative_to(loose).as_posix())
                z.writestr(entry, p.read_bytes(), zipfile.ZIP_DEFLATED, compresslevel=9)
        with zipfile.ZipFile(dat) as z:
            if len(z.namelist()) != len(files):
                raise RuntimeError("File count mismatch")
            for p in files:
                if z.read(p.relative_to(loose).as_posix()) != p.read_bytes():
                    raise RuntimeError("Round-trip mismatch: " + str(p))
        package = stage / "Package.cs"
        package.write_text(
            'internal static class Package { internal const string Sha256 = "' + sha(dat) + '"; }',
            encoding="ascii",
        )
        csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework/v4.0.30319/csc.exe"
        subprocess.run(
            [
                csc,
                "/nologo",
                "/target:winexe",
                "/platform:anycpu",
                "/optimize+",
                "/codepage:65001",
                "/reference:System.IO.Compression.dll",
                "/reference:System.IO.Compression.FileSystem.dll",
                "/reference:System.Windows.Forms.dll",
                "/out:" + str(stage / artifacts[1]),
                HERE / "Launcher.cs",
                package,
            ],
            check=True,
        )
        shutil.copy2(loose / "version.dll", stage / "version.dll")
        out.mkdir(parents=True, exist_ok=True)
        print(f"Verified {len(files)} archive entries byte-for-byte")
        for item in artifacts:
            os.replace(stage / item, out / item)
            print(item, (out / item).stat().st_size, sha(out / item))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loose", type=Path, default=Path("补丁包_新译文"), help="loose patch directory")
    parser.add_argument("--out", type=Path, default=Path("补丁包_新译文_三文件"), help="three-file output directory")
    parser.add_argument("--name", default="Mercuria_chs_mt_v0_1_0", help="output EXE/DAT stem")
    args = parser.parse_args()
    build(args.loose.resolve(), args.out.resolve(), args.name)


if __name__ == "__main__":
    main()
