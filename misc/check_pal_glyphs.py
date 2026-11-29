#!/usr/bin/env python3
"""Offline check of SoftPal / PAL glyph placement with a configured font.

For every character used by the original and translated JSON scripts, render it
the way VNTextProxy does (em-sized font, FW_NORMAL, GGO_GRAY8_BITMAP) and apply
PAL's placement with the em-box ascent the proxy reports:
    top  = penY + ceil(em * typoAscender / unitsPerEm) - gmptGlyphOrigin.y
    left = penX + gmptGlyphOrigin.x
PAL's outline writes one pixel above/left of the bitmap, i.e. at row `top` and
column `left`, so both must be >= 0 at penX = penY = 0 (furigana, name box).
Also checks that full-width glyphs advance by exactly the em size.

Usage:
    uv run --no-project --with fonttools python misc/check_pal_glyphs.py <face> <font-file> <json-dir>...
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import glob
import json
import math
import os
import re
import sys
import unicodedata

from fontTools.ttLib import TTFont

gdi32 = ctypes.WinDLL("gdi32")


class GLYPHMETRICS(ctypes.Structure):
    _fields_ = [
        ("gmBlackBoxX", wintypes.UINT),
        ("gmBlackBoxY", wintypes.UINT),
        ("x", wintypes.LONG),
        ("y", wintypes.LONG),
        ("gmCellIncX", ctypes.c_short),
        ("gmCellIncY", ctypes.c_short),
    ]


class MAT2(ctypes.Structure):
    _fields_ = [("v", ctypes.c_int32 * 4)]


IDENTITY = MAT2((ctypes.c_int32 * 4)(0x10000, 0, 0, 0x10000))
gdi32.CreateFontW.restype = wintypes.HFONT
gdi32.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wintypes.DWORD] * 8 + [wintypes.LPCWSTR]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.GetGlyphOutlineW.restype = wintypes.DWORD
gdi32.GetGlyphOutlineW.argtypes = [
    wintypes.HDC,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(GLYPHMETRICS),
    wintypes.DWORD,
    ctypes.c_void_p,
    ctypes.POINTER(MAT2),
]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]

TAG = re.compile(r"<[^>]*>")
SIZES = (6, 20, 28, 32, 36)


def used_chars(folders: list[str]) -> list[str]:
    chars = set("♪♥♡“”‘’é%|")
    for folder in folders:
        paths = [folder] if os.path.isfile(folder) else glob.glob(os.path.join(folder, "**", "*.json"), recursive=True)
        for path in paths:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, list):
                continue
            for entry in data:
                for value in entry.values():
                    if isinstance(value, str):
                        chars.update(TAG.sub("", value))
    return sorted(chars - set("\r\n\t\0 "))


def main() -> int:
    if len(sys.argv) < 4:
        print("Usage: python misc/check_pal_glyphs.py <face> <font-file> <json-path>...", file=sys.stderr)
        return 1

    face, font_file, folders = sys.argv[1], sys.argv[2], sys.argv[3:]
    font = TTFont(font_file, lazy=True)
    typo, upem = font["OS/2"].sTypoAscender, font["head"].unitsPerEm
    chars = used_chars(folders)
    print(f"{face}: typoAscender={typo} unitsPerEm={upem}, {len(chars)} characters")

    dc = gdi32.CreateCompatibleDC(None)
    for em in SIZES:
        hfont = gdi32.CreateFontW(-em, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 0, 0, face)
        gdi32.SelectObject(dc, hfont)
        ascent = min(em, math.ceil(em * typo / upem))
        above, left_of, bad_advance = [], [], []
        for ch in chars:
            gm = GLYPHMETRICS()
            if gdi32.GetGlyphOutlineW(dc, ord(ch), 6, ctypes.byref(gm), 0, None, ctypes.byref(IDENTITY)) == 0xFFFFFFFF:
                continue
            if ascent - gm.y < 0:
                above.append((ch, ascent - gm.y))
            if gm.x < 0:
                left_of.append((ch, gm.x))
            if unicodedata.east_asian_width(ch) in "FW" and gm.gmCellIncX != em:
                bad_advance.append((ch, gm.gmCellIncX))
        print(
            f"  em={em:<2} ascent={ascent:<2} above row 0: {len(above):<3} {above[:6]}  "
            f"left of column 0: {len(left_of):<3} {left_of[:6]}  "
            f"full-width advance != em: {len(bad_advance)} {bad_advance[:6]}"
        )
        gdi32.SelectObject(dc, None)
        gdi32.DeleteObject(hfont)
    gdi32.DeleteDC(dc)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
