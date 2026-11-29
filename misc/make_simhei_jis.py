#!/usr/bin/env python3
"""Make a SimHei copy that GDI accepts for SHIFTJIS_CHARSET requests.

When a game runs under Locale Emulator (ACP 932), VNTextProxy requests its font
with DEFAULT_CHARSET == SHIFTJIS_CHARSET. Stock SimHei only declares Latin-1 and
GBK in OS/2.ulCodePageRange1, so GDI lists no Shift-JIS charset for it and
substitutes MS PGothic. This script sets the JIS/Japan bit (bit 17, code page
932) and renames the family so it cannot collide with an installed SimHei,
which lacks the bit. Glyph data and every other table are copied unchanged.

Usage:
    uv run --with fonttools python misc/make_simhei_jis.py <simhei.ttf> <out.ttf> [FamilyName]
"""

import sys

from fontTools.ttLib import TTFont

JIS_BIT = 1 << 17
RENAME_IDS = (1, 3, 4, 6)  # family, unique ID, full name, PostScript name
CHANGED_TABLES = {"name", "OS/2", "head"}


def main() -> int:
    src, dst = sys.argv[1], sys.argv[2]
    family = sys.argv[3] if len(sys.argv) > 3 else "SimHeiJIS"

    font = TTFont(src, recalcTimestamp=False)
    font["OS/2"].ulCodePageRange1 |= JIS_BIT
    for record in font["name"].names:
        if record.nameID in RENAME_IDS:
            record.string = family.encode("utf-16-be") if record.platformID == 3 else family.encode("latin-1")
    font.save(dst)

    before, after = TTFont(src, lazy=True), TTFont(dst, lazy=True)
    assert set(before.reader.tables) == set(after.reader.tables), "table set changed"
    same = [t for t in before.reader.tables if t not in CHANGED_TABLES]
    for tag in same:
        assert before.reader[tag] == after.reader[tag], f"table {tag} changed"
    print(
        f"{dst}: family={family!r}, ulCodePageRange1={after['OS/2'].ulCodePageRange1:#x}, "
        f"{len(same)} tables byte-identical (all except {sorted(CHANGED_TABLES)})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
