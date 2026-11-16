#!/usr/bin/env python3
"""Build and verify the CP932 borrowed-code-point font for まほ×ろば (yaneurao_v21455).

Produces output/yaneurao_v21455/font_borrow/MahoroCHS Gothic.ttf from Source Han Sans CN Medium:
the cmap position of every borrowed CP932 kanji (original_unicode) points at the glyph of
its Chinese replacement (replacement_unicode), taken from a cmap snapshot of the unmodified
base font. All other included positions keep the base font's own glyph. The font is
subset to the scanned game character set (font_required_chars.txt).

The original VNTextProxy d3d9.dll requests the font by its file name without extension; the
later forced-font d3d9.dll (font_borrow/FORCE_FONT_README.md) loads "MahoroCHS Gothic.ttf" and
requests that English family. So the file name must equal the English family name, and that
name must not collide with an installed font (see FAMILY_EN below). Build parameters and their
reasons are documented in docs/REPRODUCE.md section 10.4.

    python tools/mahoroba_borrow_font.py            build + static/FreeType/GDI checks + report
    python tools/mahoroba_borrow_font.py --skip-gdi
    python tools/mahoroba_borrow_font.py gdi-check ...   (internal; run in a separate process)

Read-only inputs: the fixed tables in font_borrow/, the base font and the old reference font.
Writes only: the output font, its OFL license text, previews, the report and tmp/font_borrow_build.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import io
import json
import math
import operator
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FB_DIR = ROOT / "output" / "yaneurao_v21455" / "font_borrow"
FINAL_DIR = ROOT / "output" / "yaneurao_v21455" / "final_patch"
REPLACE_TSV = FB_DIR / "cp932_font_replace.tsv"
PRESERVE_TSV = FB_DIR / "font_preserve.tsv"
REQUIRED_TXT = FB_DIR / "font_required_chars.txt"
VALIDATION_JSON = FB_DIR / "validation.json"
REFERENCE_FONT = FINAL_DIR / "MSGothic_WenQuanYi_cnjp.ttf"
OFL_TEXT = ROOT / "tools" / "licenses" / "SIL-OFL-1.1.txt"
INSTALL_CN_DLL = ROOT / "install" / "cn_まほ×ろば -Witches spiritual home-" / "d3d9.dll"
DEFAULT_BASE_FONT = Path(r"C:\Users\Admin\Downloads\SourceHanSansCN-Medium.otf")
EXPECTED_BASE_SHA256 = "f1c5928559cdd5c095122b63260e7d81ac104e5343eaf0bd30ff447c3996205c"
DEFAULT_REPORT = FB_DIR / "font_build_report.json"
PREVIEW_NAMES = {
    "borrowed": "font_preview_borrowed.png",
    "grid": "font_preview_borrow_grid.png",
    "preserved": "font_preview_preserved.png",
}
WORK_DIR = ROOT / "tmp" / "font_borrow_build"
GENERATOR = "tools/mahoroba_borrow_font.py"
BUILD_ID = "mahoroba-cp932-borrow-1"

EXPECTED_MAPPINGS = 1121
EXPECTED_PRESERVE = 6363
REPLACE_COLUMNS = ["cp932_hex", "original_char", "original_unicode", "replacement_char",
                   "replacement_unicode", "legacy_tunnel_hex"]

# The task originally asked for "MS Gothic.ttf" / family "MS Gothic". GDI tests showed that the
# installed msgothic.ttc wins over a private font of that name (always with fixed-pitch flags,
# and for FIXED_PITCH requests otherwise), so the DLL-derived face must be unique (user decision).
FAMILY_EN = "MahoroCHS Gothic"
FAMILY_JA = "ＭＳ ゴシック"
SYSTEM_COLLISION_FACE = "MS Gothic"
STYLE_NAME = "Regular"
LOCALIZED_NAME_LANGS = (0x0411, 0x0804)
# Default-ignorable code points absent from Source Han Sans; the reference font maps U+200B
# to an empty zero-advance glyph as well. Anything else missing is a hard error.
SYNTH_EMPTY_ZERO_WIDTH = {0x200B: "uni200B"}
WHITESPACE_CPS = {0x0020, 0x3000, 0x200B}
CU2QU_MAX_ERR = 1.0
MAC_EPOCH_OFFSET = 2082844800
FIXED_HEAD_MODIFIED = int(datetime.datetime(2026, 11, 8, tzinfo=datetime.timezone.utc).timestamp()) + MAC_EPOCH_OFFSET

SAMPLE_BORROWED = "弌丐丕丱丶丿"
SAMPLE_EXPECTED = "师蓝这传样闻"
SAMPLE_SENTENCE = "得知这个街道流传着这样的传闻，也是最近的事。"

# geometric tolerance between a CFF source glyph and its TrueType conversion (font units)
TOL_AREA_REL = 0.01
TOL_CENTROID = 2.0
TOL_BOUNDS = 2.0
SIM_SAME_MIN = 0.80

DESCRIPTION = (
    "Modified Version of Source Han Sans CN Medium {version} (Adobe, SIL Open Font License 1.1) "
    "made for the まほ×ろば Chinese patch: subset to the game's scanned character set, CFF outlines "
    "converted to TrueType, vertical metrics set to those of the previous patch font, and 1121 "
    "unused CP932 kanji code points remapped to Chinese glyphs per cp932_font_replace.tsv. "
    "The family name only serves the patch loader; this is not Microsoft's MS Gothic."
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rel(path) -> str:
    try:
        return str(Path(path).resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def u(cp: int) -> str:
    return f"U+{cp:04X}"


def ps_name(family: str) -> str:
    return "".join(c if c.isascii() and c.isalnum() else "-" for c in family).strip("-")


def parse_u(text: str) -> int:
    if not text.startswith("U+"):
        raise ValueError(f"bad code point field {text!r}")
    return int(text[2:], 16)


def file_info(path: Path):
    if not path.exists():
        return None
    return {"size": path.stat().st_size, "sha256": sha256_file(path)}


def protected_files(base_font: Path):
    files = [
        REPLACE_TSV, FB_DIR / "cp932_font_replace.json", PRESERVE_TSV, REQUIRED_TXT,
        FB_DIR / "font_replacement_source_chars.txt", FB_DIR / "font_replacement_slot_chars.txt",
        FB_DIR / "font_donor_check.json", VALIDATION_JSON, FB_DIR / "source_inventory.json",
        FB_DIR / "script_validation.json", FB_DIR / "patch9.dat", FB_DIR / "FONT_AGENT_README.md",
        FB_DIR / "d3d9.dll", FB_DIR / "FORCE_FONT_README.md", FB_DIR / "font_override_test.json",
        FB_DIR / "font_override_deployment.json",
    ]
    files += sorted(p for p in FINAL_DIR.iterdir() if p.is_file())
    files += [INSTALL_CN_DLL, base_font, OFL_TEXT]
    return files


def snapshot(files):
    return {rel(p): file_info(p) for p in files}


# --------------------------------------------------------------------------- inputs

def load_inputs():
    errors = []
    with open(REPLACE_TSV, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter="\t")
        if reader.fieldnames != REPLACE_COLUMNS:
            errors.append(f"unexpected replace columns {reader.fieldnames}")
        replace = list(reader)
    with open(PRESERVE_TSV, encoding="utf-8-sig", newline="") as f:
        preserve = list(csv.DictReader(f, delimiter="\t"))
    required_text = REQUIRED_TXT.read_text(encoding="utf-8-sig").rstrip("\r\n")
    required = {ord(c) for c in required_text}
    if len(required) != len(required_text):
        errors.append("font_required_chars.txt contains duplicate characters")

    rows = []
    for i, r in enumerate(replace, 2):
        try:
            slot, tgt = parse_u(r["original_unicode"]), parse_u(r["replacement_unicode"])
            raw = bytes.fromhex(r["cp932_hex"])
        except ValueError as e:
            errors.append(f"replace line {i}: {e}")
            continue
        if len(raw) != 2:
            errors.append(f"replace line {i}: cp932_hex {r['cp932_hex']} is not a double-byte code")
        if r["original_char"] != chr(slot) or r["replacement_char"] != chr(tgt):
            errors.append(f"replace line {i}: char/unicode columns disagree")
        try:
            if raw.decode("cp932") != chr(slot):
                errors.append(f"replace line {i}: {r['cp932_hex']} does not decode to {u(slot)}")
        except UnicodeDecodeError:
            errors.append(f"replace line {i}: {r['cp932_hex']} is not valid CP932")
        rows.append({"line": i, "cp932_hex": r["cp932_hex"], "slot": slot, "target": tgt,
                     "legacy_tunnel_hex": r["legacy_tunnel_hex"]})
    slots = [r["slot"] for r in rows]
    targets = [r["target"] for r in rows]
    if len(set(slots)) != len(slots):
        errors.append("duplicate original_unicode in replace table")
    if len(set(targets)) != len(targets):
        errors.append("duplicate replacement_unicode in replace table")

    pres = []
    for i, r in enumerate(preserve, 2):
        cp = parse_u(r["original_unicode"])
        if r["original_char"] != chr(cp):
            errors.append(f"preserve line {i}: char/unicode columns disagree")
        codes = [c.strip() for c in r["cp932_hex"].split("|")]
        for c in codes:
            try:
                if bytes.fromhex(c).decode("cp932") != chr(cp):
                    errors.append(f"preserve line {i}: {c} does not decode to {u(cp)}")
            except (ValueError, UnicodeDecodeError):
                errors.append(f"preserve line {i}: {c} is not valid CP932")
        pres.append({"cp": cp, "cp932": codes, "required": r["required_by_scanned_corpus"] == "yes"})
    pre_cps = {p["cp"] for p in pres}
    if len(pre_cps) != len(pres):
        errors.append("duplicate preserve code points")
    if pre_cps & set(slots):
        errors.append("borrowed slots overlap preserved positions")
    if pre_cps & set(targets) or set(slots) & set(targets):
        errors.append("replacement targets overlap CP932 positions")
    pre_required = {p["cp"] for p in pres if p["required"]}
    if required != set(slots) | pre_required:
        errors.append("font_required_chars.txt != borrowed slots + required preserved positions")
    if len(rows) != EXPECTED_MAPPINGS or len(pres) != EXPECTED_PRESERVE:
        errors.append(f"unexpected table sizes: {len(rows)} mappings / {len(pres)} preserved")
    validation = json.loads(VALIDATION_JSON.read_text(encoding="utf-8"))
    if validation.get("mapping_count") != len(rows) or validation.get("preserve_count") != len(pres):
        errors.append("table sizes disagree with validation.json")
    encodable_targets = []
    for r in rows:
        try:
            chr(r["target"]).encode("cp932")
            encodable_targets.append(u(r["target"]))
        except UnicodeEncodeError:
            pass
    if errors:
        raise SystemExit("input validation failed:\n  " + "\n  ".join(errors[:50]))
    return {"replace": rows, "preserve": pres, "required": required, "required_text": required_text,
            "validation": validation, "encodable_targets": encodable_targets}


def expected_cmap(inputs, keep_all_preserve: bool, aliases: bool):
    """cp -> (role, source code point whose snapshot glyph must be shown)."""
    exp = {}
    for p in inputs["preserve"]:
        if keep_all_preserve or p["required"]:
            exp[p["cp"]] = ("preserve", p["cp"])
    for r in inputs["replace"]:
        exp[r["slot"]] = ("borrow_slot", r["target"])
        if aliases:
            exp[r["target"]] = ("target_alias", r["target"])
    return exp


# --------------------------------------------------------------------------- outlines

def convert_glyph(glyphset, name):
    from fontTools.pens.cu2quPen import Cu2QuPen
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    pen = TTGlyphPen(None)
    glyphset[name].draw(Cu2QuPen(pen, CU2QU_MAX_ERR, reverse_direction=True))
    return pen.glyph(dropImpliedOnCurves=True)


def empty_glyph():
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    return TTGlyphPen(None).glyph()


def outline_stats(glyphset, name):
    from fontTools.pens.boundsPen import BoundsPen
    from fontTools.pens.statisticsPen import StatisticsPen
    sp = StatisticsPen(glyphset=glyphset)
    glyphset[name].draw(sp)
    bp = BoundsPen(glyphset)
    glyphset[name].draw(bp)
    return {"area": abs(sp.area), "mx": sp.meanX, "my": sp.meanY, "bounds": bp.bounds}


def stats_diff(a, b):
    if a["bounds"] is None or b["bounds"] is None:
        same_empty = a["bounds"] is None and b["bounds"] is None
        return {"area_rel": 0.0 if same_empty else 1.0, "centroid": 0.0 if same_empty else 1e9,
                "bounds": 0.0 if same_empty else 1e9}
    area_rel = abs(a["area"] - b["area"]) / max(a["area"], b["area"], 1.0)
    centroid = math.hypot(a["mx"] - b["mx"], a["my"] - b["my"])
    bounds = max(abs(x - y) for x, y in zip(a["bounds"], b["bounds"]))
    return {"area_rel": area_rel, "centroid": centroid, "bounds": bounds}


def stats_match(d):
    return d["area_rel"] <= TOL_AREA_REL and d["centroid"] <= TOL_CENTROID and d["bounds"] <= TOL_BOUNDS


# --------------------------------------------------------------------------- build

def build_font(base_path: Path, inputs, opts, out_path: Path):
    from fontTools.fontBuilder import FontBuilder
    from fontTools.misc.roundTools import otRound
    from fontTools.ttLib import TTFont, newTable
    from fontTools.ttLib.tables import ttProgram
    from fontTools.ttLib.tables.O_S_2f_2 import Panose

    base = TTFont(str(base_path))
    if "CFF " not in base or base["head"].unitsPerEm != 1000:
        raise SystemExit("base font must be a 1000-upem CFF OpenType font")
    # snapshot of the unmodified cmap; every glyph lookup below goes through this copy
    snapshot_cmap = dict(base.getBestCmap())
    sub31 = base["cmap"].getcmap(3, 1)
    sub310 = base["cmap"].getcmap(3, 10)
    snap_inconsistent = [u(cp) for cp, g in snapshot_cmap.items()
                         if cp <= 0xFFFF and sub31 is not None and sub31.cmap.get(cp) != g]

    exp = expected_cmap(inputs, opts.keep_all_preserve, not opts.no_target_aliases)
    plan, missing, synthesized = {}, [], {}
    for cp in sorted(exp):
        role, scp = exp[cp]
        g = snapshot_cmap.get(scp)
        if g is None and scp in SYNTH_EMPTY_ZERO_WIDTH and role != "preserve":
            g = SYNTH_EMPTY_ZERO_WIDTH[scp]
            synthesized[g] = scp
        if g is None:
            missing.append({"cp": u(cp), "role": role, "source": u(scp)})
            continue
        plan[cp] = {"role": role, "source_cp": scp, "glyph": g}
    if missing:
        raise SystemExit(f"base font lacks {len(missing)} required glyphs: {missing[:20]}")

    order = [".notdef"]
    seen = {".notdef"}
    for cp in sorted(plan):
        g = plan[cp]["glyph"]
        if g not in seen:
            seen.add(g)
            order.append(g)

    ref = TTFont(str(REFERENCE_FONT), lazy=True)
    ref_upem = ref["head"].unitsPerEm
    scale = base["head"].unitsPerEm / ref_upem
    win_asc = otRound(ref["OS/2"].usWinAscent * scale)
    win_desc = otRound(ref["OS/2"].usWinDescent * scale)
    hhea_asc = otRound(ref["hhea"].ascent * scale)
    hhea_desc = otRound(-ref["hhea"].descent * scale)
    x_avg = otRound(ref["OS/2"].xAvgCharWidth * scale)
    bos2, ros2 = base["OS/2"], ref["OS/2"]
    typo_gap = (hhea_asc + hhea_desc) - (bos2.sTypoAscender - bos2.sTypoDescender)
    if opts.pitch_flags == "reference":
        fixed_pitch, proportion = ref["post"].isFixedPitch, ros2.panose.bProportion
    else:
        fixed_pitch, proportion = 0, bos2.panose.bProportion

    glyphset = base.getGlyphSet()
    glyphs = {}
    for name in order:
        glyphs[name] = empty_glyph() if name in synthesized else convert_glyph(glyphset, name)

    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({cp: info["glyph"] for cp, info in plan.items()})
    fb.setupGlyf(glyphs)
    metrics = {}
    for name in order:
        adv = 0 if name in synthesized else base["hmtx"][name][0]
        g = fb.font["glyf"][name]
        metrics[name] = (adv, g.xMin if g.numberOfContours else 0)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=hhea_asc, descent=-hhea_desc, lineGap=0)

    version = f"{base['head'].fontRevision:.3f}"
    fam_en, fam_loc = opts.family_en, opts.family_localized
    src_names = {r.nameID: r.toUnicode() for r in base["name"].names
                 if r.platformID == 3 and r.platEncID == 1 and r.langID == 0x409}
    name = newTable("name")
    name.names = []
    put = lambda nid, text, lang=0x409: name.setName(text, nid, 3, 1, lang)
    put(0, src_names[0])
    put(1, fam_en)
    put(2, STYLE_NAME)
    put(3, f"{fam_en} {STYLE_NAME};{BUILD_ID}")
    put(4, fam_en)
    put(5, f"Version {version};{BUILD_ID}")
    put(6, ps_name(fam_en))
    for nid in (7, 8, 9, 11):
        if nid in src_names:
            put(nid, src_names[nid])
    put(10, DESCRIPTION.format(version=version))
    put(13, src_names[13])
    put(14, src_names[14])
    for lang in LOCALIZED_NAME_LANGS:
        put(1, fam_loc, lang)
        put(2, STYLE_NAME, lang)
        put(4, fam_loc, lang)
    fb.font["name"] = name

    panose = Panose()
    for attr, value in vars(bos2.panose).items():
        setattr(panose, attr, value)
    panose.bProportion = proportion
    fb.setupOS2(
        version=4, xAvgCharWidth=x_avg, usWeightClass=400, usWidthClass=5, fsType=0,
        ySubscriptXSize=bos2.ySubscriptXSize, ySubscriptYSize=bos2.ySubscriptYSize,
        ySubscriptXOffset=bos2.ySubscriptXOffset, ySubscriptYOffset=bos2.ySubscriptYOffset,
        ySuperscriptXSize=bos2.ySuperscriptXSize, ySuperscriptYSize=bos2.ySuperscriptYSize,
        ySuperscriptXOffset=bos2.ySuperscriptXOffset, ySuperscriptYOffset=bos2.ySuperscriptYOffset,
        yStrikeoutSize=bos2.yStrikeoutSize, yStrikeoutPosition=bos2.yStrikeoutPosition,
        sFamilyClass=bos2.sFamilyClass, panose=panose, achVendID="NONE", fsSelection=0x0040,
        sTypoAscender=bos2.sTypoAscender, sTypoDescender=bos2.sTypoDescender, sTypoLineGap=typo_gap,
        usWinAscent=win_asc, usWinDescent=win_desc,
        ulCodePageRange1=ros2.ulCodePageRange1, ulCodePageRange2=ros2.ulCodePageRange2,
        sxHeight=bos2.sxHeight, sCapHeight=bos2.sCapHeight, usDefaultChar=0, usBreakChar=0x20,
        usMaxContext=0,
    )
    fb.setupPost(keepGlyphNames=False, isFixedPitch=fixed_pitch, italicAngle=0,
                 underlinePosition=base["post"].underlinePosition,
                 underlineThickness=base["post"].underlineThickness)
    fb.setupMaxp()
    fb.font["maxp"].maxStackElements = 64

    # unhinted TrueType: smooth at all sizes and enable dropout control
    gasp = newTable("gasp")
    gasp.version = 1
    gasp.gaspRange = {0xFFFF: 0x000F}
    fb.font["gasp"] = gasp
    prep = newTable("prep")
    prep.program = ttProgram.Program()
    prep.program.fromAssembly(["PUSHW[ ]", "511", "SCANCTRL[ ]", "PUSHB[ ]", "4", "SCANTYPE[ ]"])
    fb.font["prep"] = prep

    head = fb.font["head"]
    head.fontRevision = base["head"].fontRevision
    head.flags = 0x000B
    head.created = base["head"].created
    head.modified = FIXED_HEAD_MODIFIED
    head.macStyle = 0
    head.lowestRecPPEM = 8
    head.fontDirectionHint = 2
    fb.font.recalcTimestamp = False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fb.save(str(out_path))

    roles = {}
    for info in plan.values():
        roles[info["role"]] = roles.get(info["role"], 0) + 1
    special = {}
    for r in inputs["replace"]:
        if not (0x3400 <= r["target"] <= 0x9FFF):
            info = plan[r["slot"]]
            special[u(r["target"])] = {
                "slot": u(r["slot"]), "cp932_hex": r["cp932_hex"], "glyph": info["glyph"],
                "advance": 0 if info["glyph"] in synthesized else base["hmtx"][info["glyph"]][0],
                "shares_glyph_with": [u(cp) for cp, i in plan.items()
                                      if i["glyph"] == info["glyph"] and cp not in (r["slot"], r["target"])],
                "synthesized": info["glyph"] in synthesized,
            }
    excluded = [p["cp"] for p in inputs["preserve"] if p["cp"] not in plan]
    return {
        "cmap_entries": len(plan),
        "glyph_count": len(order),
        "roles": roles,
        "synthesized_glyphs": {g: u(cp) for g, cp in synthesized.items()},
        "base_snapshot_cmap_entries": len(snapshot_cmap),
        "base_snapshot_format4_vs_best_mismatches": snap_inconsistent[:20],
        "base_has_format12": sub310 is not None,
        "preserve_excluded_by_subset": len(excluded),
        "preserve_excluded_required": [u(cp) for cp in excluded if cp in inputs["required"]],
        "preserve_excluded_missing_in_base": [u(cp) for cp in excluded if cp not in snapshot_cmap],
        "non_han_targets": special,
        "metrics": {
            "unitsPerEm": 1000, "hhea_ascent": hhea_asc, "hhea_descent": -hhea_desc, "hhea_lineGap": 0,
            "usWinAscent": win_asc, "usWinDescent": win_desc,
            "sTypoAscender": bos2.sTypoAscender, "sTypoDescender": bos2.sTypoDescender,
            "sTypoLineGap": typo_gap, "xAvgCharWidth": x_avg,
            "source": f"reference font ratios ({rel(REFERENCE_FONT)}, upem {ref_upem}: "
                      f"win {ros2.usWinAscent}/{ros2.usWinDescent}, hhea {ref['hhea'].ascent}/{ref['hhea'].descent}, "
                      f"xAvgCharWidth {ros2.xAvgCharWidth})",
            "base_font_original": {"hhea": [base["hhea"].ascent, base["hhea"].descent, base["hhea"].lineGap],
                                   "win": [bos2.usWinAscent, bos2.usWinDescent],
                                   "typo": [bos2.sTypoAscender, bos2.sTypoDescender, bos2.sTypoLineGap]},
        },
        "pitch_flags": {"mode": opts.pitch_flags, "post.isFixedPitch": fixed_pitch,
                        "panose.bProportion": proportion},
        "code_page_ranges": [hex(ros2.ulCodePageRange1), hex(ros2.ulCodePageRange2)],
        "cu2qu_max_err": CU2QU_MAX_ERR,
    }


# --------------------------------------------------------------------------- static verification

def whole_file_checksum(data: bytes) -> int:
    padded = data + b"\0" * (-len(data) % 4)
    return sum(struct.unpack(f">{len(padded) // 4}I", padded)) & 0xFFFFFFFF


def pearson(a: bytes, b: bytes, size=80):
    from PIL import Image, ImageFilter
    # a light blur makes the score robust to 1px hinting/rasterizer differences
    a = Image.frombytes("L", (size, size), a).filter(ImageFilter.GaussianBlur(1.5)).tobytes()
    b = Image.frombytes("L", (size, size), b).filter(ImageFilter.GaussianBlur(1.5)).tobytes()
    n = len(a)
    sa, sb = sum(a), sum(b)
    if sa == 0 or sb == 0:
        return None
    va = sum(map(operator.mul, a, a)) - sa * sa / n
    vb = sum(map(operator.mul, b, b)) - sb * sb / n
    if va <= 0 or vb <= 0:
        return None
    return (sum(map(operator.mul, a, b)) - sa * sb / n) / math.sqrt(va * vb)


def summarize(values):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    pick = lambda q: vals[min(len(vals) - 1, int(q * (len(vals) - 1)))]
    return {"count": len(vals), "min": round(vals[0], 4), "p01": round(pick(0.01), 4),
            "median": round(pick(0.5), 4), "max": round(vals[-1], 4)}


def verify_static(out_path: Path, base_path: Path, inputs, opts, metrics_expected):
    from fontTools.ttLib import TTFont
    from PIL import Image, ImageDraw, ImageFont

    errors, res = [], {}
    data = out_path.read_bytes()
    res["file"] = {"size": len(data), "sha256": sha256_bytes(data)}
    res["whole_file_checksum_ok"] = whole_file_checksum(data) == 0xB1B0AFBA
    if not res["whole_file_checksum_ok"]:
        errors.append("head.checkSumAdjustment does not validate")
    font = TTFont(io.BytesIO(data), checkChecksums=2)
    tags = sorted(t for t in font.keys() if t != "GlyphOrder")
    for t in tags:
        font[t]
    res["sfnt_version"] = font.sfntVersion.encode("latin-1").hex()
    res["tables"] = tags
    for t in ("cmap", "glyf", "head", "hhea", "hmtx", "loca", "maxp", "name", "OS/2", "post"):
        if t not in font:
            errors.append(f"missing table {t}")
    if font.sfntVersion != "\x00\x01\x00\x00":
        errors.append("not a TrueType-flavoured sfnt")

    order = font.getGlyphOrder()
    glyf, hmtx = font["glyf"], font["hmtx"]
    composites, bad_components, out_of_head_bbox = 0, [], []
    head = font["head"]
    for gname in order:
        g = glyf[gname]
        if g.isComposite():
            composites += 1
            for comp in g.components:
                if comp.glyphName not in glyf:
                    bad_components.append(gname)
        if g.numberOfContours:
            if g.xMin < head.xMin or g.yMin < head.yMin or g.xMax > head.xMax or g.yMax > head.yMax:
                out_of_head_bbox.append(gname)
    res["structure"] = {
        "glyphs": len(order), "maxp_numGlyphs": font["maxp"].numGlyphs, "hmtx_entries": len(hmtx.metrics),
        "loca_entries": len(font["loca"]), "composite_glyphs": composites,
        "broken_component_refs": bad_components, "glyphs_outside_head_bbox": out_of_head_bbox,
        "glyph_zero": order[0], "glyph_zero_contours": glyf[order[0]].numberOfContours,
    }
    if not (len(order) == font["maxp"].numGlyphs == len(hmtx.metrics) == len(font["loca"]) - 1):
        errors.append("glyph count mismatch between maxp/hmtx/loca")
    if bad_components or out_of_head_bbox:
        errors.append("component or bbox errors")

    subs = [(t.platformID, t.platEncID, t.format, dict(t.cmap)) for t in font["cmap"].tables]
    unicode_subs = [s for s in subs if s[0] == 0 or (s[0] == 3 and s[1] in (1, 10))]
    out_cmap = unicode_subs[0][3] if unicode_subs else {}
    res["cmap"] = {
        "subtables": [{"platform": p, "encoding": e, "format": f, "entries": len(m)} for p, e, f, m in subs],
        "unicode_subtables_identical": all(s[3] == out_cmap for s in unicode_subs),
        "has_3_1_format4": any(s[:3] == (3, 1, 4) for s in subs),
        "format12_present": any(s[2] == 12 for s in subs),
        "max_code_point": u(max(out_cmap)) if out_cmap else None,
    }
    if not res["cmap"]["unicode_subtables_identical"] or not res["cmap"]["has_3_1_format4"]:
        errors.append("cmap subtables inconsistent or missing (3,1,4)")
    if max(out_cmap) > 0xFFFF and not res["cmap"]["format12_present"]:
        errors.append("non-BMP code points without format 12")

    exp = expected_cmap(inputs, opts.keep_all_preserve, not opts.no_target_aliases)
    extra, absent = sorted(set(out_cmap) - set(exp)), sorted(set(exp) - set(out_cmap))
    if extra or absent:
        errors.append(f"cmap key set differs: extra {[u(c) for c in extra[:10]]} absent {[u(c) for c in absent[:10]]}")

    base = TTFont(str(base_path))
    base_cmap = dict(base.getBestCmap())
    bgs, bhmtx = base.getGlyphSet(), base["hmtx"]
    ogs = font.getGlyphSet()
    conv_cache, cff_stats, tt_stats = {}, {}, {}

    def cff(name):
        if name not in cff_stats:
            cff_stats[name] = outline_stats(bgs, name)
        return cff_stats[name]

    def tt(name):
        if name not in tt_stats:
            tt_stats[name] = outline_stats(ogs, name)
        return tt_stats[name]

    counts = {"preserve_ok": 0, "borrow_slot_ok": 0, "target_alias_ok": 0}
    failures, geo = [], {"area_rel": [], "centroid": [], "bounds": []}
    distinct_from_original, slot_alias_same_glyph = 0, 0
    for cp in sorted(exp):
        if cp not in out_cmap:
            continue
        role, scp = exp[cp]
        oname = out_cmap[cp]
        problems = []
        if font.getGlyphID(oname) == 0:
            problems.append("maps to glyph 0 (.notdef)")
        og = glyf[oname]
        adv, lsb = hmtx[oname]
        sname = base_cmap.get(scp)
        if sname is None:
            if scp not in SYNTH_EMPTY_ZERO_WIDTH or role == "preserve":
                problems.append(f"source {u(scp)} missing from base font")
            elif og.numberOfContours != 0 or adv != 0:
                problems.append("synthesized zero-width glyph is not empty/zero-advance")
        else:
            if sname not in conv_cache:
                conv_cache[sname] = convert_glyph(bgs, sname)
            cg = conv_cache[sname]
            if cg.numberOfContours != og.numberOfContours:
                problems.append("contour count differs from source conversion")
            elif og.numberOfContours:
                oc, oe, of = og.getCoordinates(glyf)
                cc, ce, cf = cg.getCoordinates(glyf)
                if list(oc) != list(cc) or list(oe) != list(ce) or [f & 1 for f in of] != [f & 1 for f in cf]:
                    problems.append("outline differs from source glyph conversion")
            if adv != bhmtx[sname][0]:
                problems.append(f"advance {adv} != source {bhmtx[sname][0]}")
            if lsb != (og.xMin if og.numberOfContours else 0):
                problems.append("lsb != xMin")
            if cp not in WHITESPACE_CPS and og.numberOfContours == 0 and cff(sname)["bounds"] is not None:
                problems.append("empty glyph for non-empty source")
            if og.numberOfContours:
                d = stats_diff(cff(sname), tt(oname))
                for k in geo:
                    geo[k].append(d[k])
                if not stats_match(d):
                    problems.append(f"geometry differs from source CFF glyph {d}")
        if role == "borrow_slot":
            if out_cmap.get(scp) == oname:
                slot_alias_same_glyph += 1
            orig = base_cmap.get(cp)
            if orig is not None and og.numberOfContours:
                if stats_match(stats_diff(cff(orig), tt(oname))):
                    problems.append("borrowed slot still looks like its original kanji")
                else:
                    distinct_from_original += 1
        if problems:
            failures.append({"cp": u(cp), "char": chr(cp), "role": role, "source": u(scp), "problems": problems})
        else:
            counts[f"{role}_ok"] += 1
    excluded = [p for p in inputs["preserve"] if p["cp"] not in exp]
    excluded_leaks = [u(p["cp"]) for p in excluded if p["cp"] in out_cmap]
    referenced = set(out_cmap.values())
    unreferenced = [g for g in order if g not in referenced]
    res["glyph_checks"] = {
        **counts,
        "failures": failures[:50], "failure_count": len(failures),
        "borrowed_slots_distinct_from_original_kanji": distinct_from_original,
        "borrowed_slot_and_real_unicode_alias_share_glyph": slot_alias_same_glyph,
        "preserve_excluded_by_subset": len(excluded),
        "preserve_excluded_but_present": excluded_leaks,
        "unreferenced_glyphs": unreferenced,
        "geometry_vs_source_cff": {k: summarize(v) for k, v in geo.items()},
        "method": "each glyph re-converted from the base font via an independent cmap lookup and compared "
                  "point-by-point; area/centroid/bbox compared against the original CFF outline",
    }
    if failures or excluded_leaks or unreferenced != [".notdef"]:
        errors.append(f"{len(failures)} glyph check failures / leaks {excluded_leaks[:5]} / unreferenced {unreferenced[:5]}")

    names = {(r.nameID, r.platformID, r.platEncID, r.langID): r.toUnicode() for r in font["name"].names}
    fam_en, fam_loc = opts.family_en, opts.family_localized
    want = {(1, 3, 1, 0x409): fam_en, (2, 3, 1, 0x409): STYLE_NAME, (4, 3, 1, 0x409): fam_en,
            (6, 3, 1, 0x409): ps_name(fam_en)}
    for lang in LOCALIZED_NAME_LANGS:
        want.update({(1, 3, 1, lang): fam_loc, (2, 3, 1, lang): STYLE_NAME, (4, 3, 1, lang): fam_loc})
    name_problems = [f"{k}: {names.get(k)!r} != {v!r}" for k, v in want.items() if names.get(k) != v]
    if Path(opts.output).stem not in (fam_en, fam_loc):
        name_problems.append(f"file name {Path(opts.output).name!r} does not match an internal family name")
    typo_ids = sorted({k[0] for k in names if k[0] in (16, 17, 21, 22)})
    with_rfn = sorted({k[0] for k, v in names.items() if k[0] in (1, 3, 4, 6) and "Source" in v})
    res["names"] = {
        "records": {f"{k[0]}/{k[1]}.{k[2]}/0x{k[3]:04X}": v for k, v in sorted(names.items())},
        "problems": name_problems, "typographic_name_ids_present": typo_ids,
        "reserved_font_name_in_font_name_ids": with_rfn,
        "license_ids_present": [nid for nid in (0, 13, 14) if (nid, 3, 1, 0x409) in names],
    }
    if name_problems or typo_ids or with_rfn or len(res["names"]["license_ids_present"]) != 3:
        errors.append("name table problems")

    os2, hhea, post = font["OS/2"], font["hhea"], font["post"]
    got = {"unitsPerEm": head.unitsPerEm, "hhea_ascent": hhea.ascent, "hhea_descent": hhea.descent,
           "hhea_lineGap": hhea.lineGap, "usWinAscent": os2.usWinAscent, "usWinDescent": os2.usWinDescent,
           "sTypoAscender": os2.sTypoAscender, "sTypoDescender": os2.sTypoDescender,
           "sTypoLineGap": os2.sTypoLineGap, "xAvgCharWidth": os2.xAvgCharWidth}
    res["metrics"] = {**got, "usWeightClass": os2.usWeightClass, "fsSelection": hex(os2.fsSelection),
                      "fsType": os2.fsType, "ulCodePageRange1": hex(os2.ulCodePageRange1),
                      "post.isFixedPitch": post.isFixedPitch, "panose.bProportion": os2.panose.bProportion,
                      "head_bbox": [head.xMin, head.yMin, head.xMax, head.yMax]}
    metric_problems = [k for k, v in got.items() if metrics_expected.get(k) != v]
    adv_hist = {}
    for cp, g in out_cmap.items():
        a = hmtx[g][0]
        adv_hist[a] = adv_hist.get(a, 0) + 1
    res["metrics"]["advance_histogram_top"] = sorted(adv_hist.items(), key=lambda x: -x[1])[:12]
    ideo = []
    for cp, g in out_cmap.items():
        role, scp = exp.get(cp, (None, cp))
        if 0x4E00 <= scp <= 0x9FFF:
            ideo.append(hmtx[g][0])
    res["metrics"]["cjk_ideograph_advances"] = sorted(set(ideo))
    beyond = [(u(cp), glyf[g].yMax, glyf[g].yMin) for cp, g in sorted(out_cmap.items())
              if glyf[g].numberOfContours and (glyf[g].yMax > os2.usWinAscent or glyf[g].yMin < -os2.usWinDescent)]
    res["metrics"]["glyphs_beyond_win_metrics"] = beyond
    if metric_problems or set(ideo) != {1000}:
        errors.append(f"metric problems {metric_problems}")

    # second parser: FreeType (through Pillow) renders the output and the base font
    def render(ft_font, ch, size=80, x=16, y=60):
        im = Image.new("L", (size, size), 0)
        ImageDraw.Draw(im).text((x, y), ch, font=ft_font, fill=255, anchor="ls")
        return im.tobytes()

    f_out = ImageFont.truetype(io.BytesIO(data), 48)
    f_base = ImageFont.truetype(io.BytesIO(base_path.read_bytes()), 48)
    ft_fail, sim_t, sim_o, sim_p, margin, ft_low = [], [], [], [], [], []
    for r in inputs["replace"]:
        slot, tgt = chr(r["slot"]), chr(r["target"])
        m_slot = render(f_out, slot)
        if r["target"] in SYNTH_EMPTY_ZERO_WIDTH:
            if any(m_slot):
                ft_fail.append({"cp": u(r["slot"]), "problem": "zero-width target rendered ink"})
            continue
        if not opts.no_target_aliases and m_slot != render(f_out, tgt):
            ft_fail.append({"cp": u(r["slot"]), "problem": "slot and real-Unicode alias render differently"})
        st, so = pearson(m_slot, render(f_base, tgt)), pearson(m_slot, render(f_base, slot))
        sim_t.append(st)
        sim_o.append(so)
        if st is None or st < SIM_SAME_MIN or (so is not None and so >= st):
            ft_fail.append({"cp": u(r["slot"]), "char": slot, "target": tgt, "sim_target": st, "sim_original": so})
        elif so is not None:
            margin.append(st - so)
    for p in inputs["preserve"]:
        if p["cp"] not in out_cmap or p["cp"] in WHITESPACE_CPS:
            continue
        ch = chr(p["cp"])
        mb = render(f_base, ch)
        if not any(mb):
            continue
        s = pearson(render(f_out, ch), mb)
        sim_p.append(s)
        if s is None or s < SIM_SAME_MIN:
            ft_low.append({"cp": u(p["cp"]), "char": ch, "sim": s})
    res["freetype_check"] = {
        "parser": "FreeType via Pillow " + __import__("PIL").__version__,
        "borrowed_checked": len(sim_t), "preserved_checked": len(sim_p),
        "similarity_slot_vs_base_target": summarize(sim_t),
        "similarity_slot_vs_base_original": summarize(sim_o),
        "margin_target_minus_original": summarize(margin),
        "similarity_preserved_vs_base": summarize(sim_p),
        "preserved_low_similarity_info": ft_low,
        "failures": ft_fail[:50], "failure_count": len(ft_fail),
        "criterion": f"Pearson similarity of 48px renders (Gaussian blur r=1.5). Borrowed slots (strict): "
                     f">= {SIM_SAME_MIN} to the base-font target and closer to it than to the base-font original "
                     "kanji. Preserved positions: informational only, their outlines are proven identical above",
    }
    if ft_fail:
        errors.append(f"{len(ft_fail)} FreeType render check failures")
    res["errors"] = errors
    return res


# --------------------------------------------------------------------------- GDI check (separate process)

def to_borrowed(text, inputs):
    by_target = {chr(r["target"]): chr(r["slot"]) for r in inputs["replace"]}
    slots = {chr(r["slot"]) for r in inputs["replace"]}
    out = []
    for ch in text:
        try:
            ch.encode("cp932")
            if ch in slots:
                raise SystemExit(f"sample text uses borrowed carrier {ch}")
            out.append(ch)
        except UnicodeEncodeError:
            if ch not in by_target:
                raise SystemExit(f"sample char {ch} ({u(ord(ch))}) has no CP932 code and no mapping")
            out.append(by_target[ch])
    return "".join(out)


def gdi_check(args):
    import ctypes
    from ctypes import wintypes as wt
    from fontTools.ttLib import TTFont
    from PIL import Image

    font_path = Path(args.font).resolve()
    base_path = Path(args.base_font).resolve()
    font_bytes = font_path.read_bytes()
    font_sha = sha256_bytes(font_bytes)
    base_sha = sha256_file(base_path)
    tt = TTFont(io.BytesIO(font_bytes))
    out_cmap = tt.getBestCmap()
    gid_of = {cp: tt.getGlyphID(n) for cp, n in out_cmap.items()}
    hmtx = tt["hmtx"]
    inputs = load_inputs()

    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    BYTE = ctypes.c_ubyte

    class LOGFONTW(ctypes.Structure):
        _fields_ = [("lfHeight", wt.LONG), ("lfWidth", wt.LONG), ("lfEscapement", wt.LONG),
                    ("lfOrientation", wt.LONG), ("lfWeight", wt.LONG), ("lfItalic", BYTE),
                    ("lfUnderline", BYTE), ("lfStrikeOut", BYTE), ("lfCharSet", BYTE),
                    ("lfOutPrecision", BYTE), ("lfClipPrecision", BYTE), ("lfQuality", BYTE),
                    ("lfPitchAndFamily", BYTE), ("lfFaceName", wt.WCHAR * 32)]

    class TEXTMETRICW(ctypes.Structure):
        _fields_ = [(n, wt.LONG) for n in ("tmHeight", "tmAscent", "tmDescent", "tmInternalLeading",
                                            "tmExternalLeading", "tmAveCharWidth", "tmMaxCharWidth",
                                            "tmWeight", "tmOverhang", "tmDigitizedAspectX",
                                            "tmDigitizedAspectY")] + \
                   [(n, wt.WCHAR) for n in ("tmFirstChar", "tmLastChar", "tmDefaultChar", "tmBreakChar")] + \
                   [(n, BYTE) for n in ("tmItalic", "tmUnderlined", "tmStruckOut", "tmPitchAndFamily",
                                        "tmCharSet")]

    class GLYPHMETRICS(ctypes.Structure):
        _fields_ = [("gmBlackBoxX", wt.UINT), ("gmBlackBoxY", wt.UINT), ("gmptGlyphOrigin", wt.POINT),
                    ("gmCellIncX", ctypes.c_short), ("gmCellIncY", ctypes.c_short)]

    class FIXED(ctypes.Structure):
        _fields_ = [("fract", wt.WORD), ("value", ctypes.c_short)]

    class MAT2(ctypes.Structure):
        _fields_ = [("eM11", FIXED), ("eM12", FIXED), ("eM21", FIXED), ("eM22", FIXED)]

    class ABC(ctypes.Structure):
        _fields_ = [("abcA", ctypes.c_int), ("abcB", wt.UINT), ("abcC", ctypes.c_int)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                    ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                    ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                    ("biClrImportant", wt.DWORD)]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 1)]

    def proto(fn, res, *argtypes):
        f = getattr(gdi32, fn)
        f.restype, f.argtypes = res, list(argtypes)
        return f

    vp = ctypes.c_void_p
    AddFontResourceExW = proto("AddFontResourceExW", ctypes.c_int, wt.LPCWSTR, wt.DWORD, vp)
    RemoveFontResourceExW = proto("RemoveFontResourceExW", wt.BOOL, wt.LPCWSTR, wt.DWORD, vp)
    CreateCompatibleDC = proto("CreateCompatibleDC", vp, vp)
    DeleteDC = proto("DeleteDC", wt.BOOL, vp)
    CreateFontIndirectW = proto("CreateFontIndirectW", vp, ctypes.POINTER(LOGFONTW))
    SelectObject = proto("SelectObject", vp, vp, vp)
    DeleteObject = proto("DeleteObject", wt.BOOL, vp)
    GetFontData = proto("GetFontData", wt.DWORD, vp, wt.DWORD, wt.DWORD, vp, wt.DWORD)
    GetTextFaceW = proto("GetTextFaceW", ctypes.c_int, vp, ctypes.c_int, wt.LPWSTR)
    GetTextMetricsW = proto("GetTextMetricsW", wt.BOOL, vp, ctypes.POINTER(TEXTMETRICW))
    GetTextCharset = proto("GetTextCharset", ctypes.c_int, vp)
    GetGlyphOutlineW = proto("GetGlyphOutlineW", wt.DWORD, vp, wt.UINT, wt.UINT, ctypes.POINTER(GLYPHMETRICS),
                             wt.DWORD, vp, ctypes.POINTER(MAT2))
    GetGlyphOutlineA = proto("GetGlyphOutlineA", wt.DWORD, vp, wt.UINT, wt.UINT, ctypes.POINTER(GLYPHMETRICS),
                             wt.DWORD, vp, ctypes.POINTER(MAT2))
    GetGlyphIndicesW = proto("GetGlyphIndicesW", wt.DWORD, vp, wt.LPCWSTR, ctypes.c_int,
                             ctypes.POINTER(wt.WORD), wt.DWORD)
    GetCharABCWidthsW = proto("GetCharABCWidthsW", wt.BOOL, vp, wt.UINT, wt.UINT, ctypes.POINTER(ABC))
    CreateDIBSection = proto("CreateDIBSection", vp, vp, ctypes.POINTER(BITMAPINFO), wt.UINT,
                             ctypes.POINTER(vp), vp, wt.DWORD)
    PatBlt = proto("PatBlt", wt.BOOL, vp, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.DWORD)
    SetBkMode = proto("SetBkMode", ctypes.c_int, vp, ctypes.c_int)
    SetTextColor = proto("SetTextColor", wt.DWORD, vp, wt.DWORD)
    SetTextAlign = proto("SetTextAlign", wt.UINT, vp, wt.UINT)
    ExtTextOutW = proto("ExtTextOutW", wt.BOOL, vp, ctypes.c_int, ctypes.c_int, wt.UINT, vp, wt.LPCWSTR,
                        wt.UINT, vp)
    ExtTextOutA = proto("ExtTextOutA", wt.BOOL, vp, ctypes.c_int, ctypes.c_int, wt.UINT, vp, ctypes.c_char_p,
                        wt.UINT, vp)
    GetTextExtentPoint32W = proto("GetTextExtentPoint32W", wt.BOOL, vp, wt.LPCWSTR, ctypes.c_int,
                                  ctypes.POINTER(wt.SIZE))
    CreatePen = proto("CreatePen", vp, ctypes.c_int, ctypes.c_int, wt.DWORD)
    MoveToEx = proto("MoveToEx", wt.BOOL, vp, ctypes.c_int, ctypes.c_int, vp)
    LineTo = proto("LineTo", wt.BOOL, vp, ctypes.c_int, ctypes.c_int)
    GdiFlush = proto("GdiFlush", wt.BOOL)

    FR_PRIVATE, GDI_ERROR, GGO_GRAY8 = 0x10, 0xFFFFFFFF, 6
    SHIFTJIS, DEFAULT, ANSI, GB2312 = 128, 1, 0, 134
    ANTIALIASED = 4
    mat = MAT2()
    mat.eM11.value = 1
    mat.eM22.value = 1
    level = bytes(min(255, v * 4) for v in range(256))

    def make_font(face, height, charset=SHIFTJIS, weight=400, pitch=0, quality=ANTIALIASED):
        lf = LOGFONTW()
        lf.lfHeight, lf.lfWeight, lf.lfCharSet = height, weight, charset
        lf.lfOutPrecision, lf.lfQuality, lf.lfPitchAndFamily = 4, quality, pitch  # OUT_TT_PRECIS
        lf.lfFaceName = face
        h = CreateFontIndirectW(ctypes.byref(lf))
        if not h:
            raise OSError(f"CreateFontIndirectW failed for {face}")
        return h

    hdc = CreateCompatibleDC(None)

    def probe(hfont):
        old = SelectObject(hdc, hfont)
        try:
            face = ctypes.create_unicode_buffer(64)
            GetTextFaceW(hdc, 64, face)
            tm = TEXTMETRICW()
            GetTextMetricsW(hdc, ctypes.byref(tm))
            size = GetFontData(hdc, 0, 0, None, 0)
            sha = None
            if size not in (GDI_ERROR, 0) and size <= 64 << 20:
                buf = ctypes.create_string_buffer(size)
                got = GetFontData(hdc, 0, 0, buf, size)
                sha = sha256_bytes(buf.raw[:got]) if got != GDI_ERROR else None
            return {"face": face.value, "data_size": None if size == GDI_ERROR else size, "data_sha256": sha,
                    "selected_output_font": sha == font_sha, "selected_base_font": sha == base_sha,
                    "charset": GetTextCharset(hdc), "tmHeight": tm.tmHeight, "tmAscent": tm.tmAscent,
                    "tmDescent": tm.tmDescent, "tmAveCharWidth": tm.tmAveCharWidth,
                    "tmMaxCharWidth": tm.tmMaxCharWidth, "tmWeight": tm.tmWeight,
                    "tmPitchAndFamily": tm.tmPitchAndFamily}
        finally:
            SelectObject(hdc, old)

    def glyph_canvas(code, ansi=False, size=80, bx=16, by=60):
        fn = GetGlyphOutlineA if ansi else GetGlyphOutlineW
        gm = GLYPHMETRICS()
        need = fn(hdc, code, GGO_GRAY8, ctypes.byref(gm), 0, None, ctypes.byref(mat))
        if need == GDI_ERROR:
            return None, None
        canvas = bytearray(size * size)
        if need:
            buf = (ctypes.c_ubyte * need)()
            if fn(hdc, code, GGO_GRAY8, ctypes.byref(gm), need, buf, ctypes.byref(mat)) == GDI_ERROR:
                return None, None
            raw = bytes(buf).translate(level)
            w, h = gm.gmBlackBoxX, gm.gmBlackBoxY
            pitch = (w + 3) & ~3
            x0, y0 = bx + gm.gmptGlyphOrigin.x, by - gm.gmptGlyphOrigin.y
            cs, ce = max(0, -x0), min(w, size - x0)
            for row in range(h):
                yy = y0 + row
                if 0 <= yy < size and cs < ce:
                    canvas[yy * size + x0 + cs: yy * size + x0 + ce] = raw[row * pitch + cs: row * pitch + ce]
        return bytes(canvas), gm.gmCellIncX

    def glyph_indices(text):
        out = (wt.WORD * len(text))()
        if GetGlyphIndicesW(hdc, text, len(text), out, 1) == GDI_ERROR:
            raise OSError("GetGlyphIndicesW failed")
        return list(out)

    result = {"process_id": os.getpid(), "font": str(font_path), "font_sha256": font_sha,
              "load_method": "AddFontResourceExW(path, FR_PRIVATE) in a separate test process",
              "requested_face": font_path.stem,
              "requested_face_rule": "VNTextProxy d3d9.dll replaces lfFaceName with the font file name "
                                     "without extension (first *.ttf/*.otf in the game folder)"}
    errors = []
    request_face = font_path.stem
    faces = list(dict.fromkeys([request_face, args.family_en, args.family_localized, SYSTEM_COLLISION_FACE]))
    mapper_cases = []
    for face in faces:
        mapper_cases += [
            (f"{face} / SHIFTJIS_CHARSET", dict(face=face, charset=SHIFTJIS)),
            (f"{face} / SHIFTJIS_CHARSET / FIXED_PITCH|FF_MODERN", dict(face=face, charset=SHIFTJIS, pitch=0x31)),
            (f"{face} / SHIFTJIS_CHARSET / VARIABLE_PITCH", dict(face=face, charset=SHIFTJIS, pitch=0x02)),
            (f"{face} / DEFAULT_CHARSET", dict(face=face, charset=DEFAULT)),
            (f"{face} / ANSI_CHARSET", dict(face=face, charset=ANSI)),
            (f"{face} / GB2312_CHARSET", dict(face=face, charset=GB2312)),
            (f"{face} / SHIFTJIS_CHARSET / FW_BOLD", dict(face=face, charset=SHIFTJIS, weight=700)),
        ]

    def run_mapper():
        out = {}
        for label, kw in mapper_cases:
            h = make_font(height=-24, **kw)
            out[label] = probe(h)
            DeleteObject(h)
        return out

    result["mapper_before_private_load"] = run_mapper()
    added = AddFontResourceExW(str(font_path), FR_PRIVATE, None)
    result["AddFontResourceExW_returned"] = added
    if added < 1:
        errors.append("AddFontResourceExW failed")
    base_added = 0
    try:
        result["mapper_after_private_load"] = run_mapper()
        not_selected = [k for k, v in result["mapper_after_private_load"].items()
                        if k.startswith(request_face + " /") and not v["selected_output_font"]]
        result["requested_face_selects_output_in_all_cases"] = not not_selected
        if not_selected:
            errors.append(f"face {request_face!r} (derived from the file name) did not select the output "
                          f"file for: {not_selected}")

        f48 = make_font(request_face, -48, SHIFTJIS)
        f1000 = make_font(request_face, -1000, SHIFTJIS)
        main_probe = probe(f48)
        result["main_font_probe"] = main_probe
        if not main_probe["selected_output_font"]:
            errors.append("main test font is not the output file")
        bf48 = make_font("Source Han Sans CN Medium", -48, DEFAULT)
        base_probe = probe(bf48)
        if not base_probe["selected_base_font"]:
            base_added = AddFontResourceExW(str(base_path), FR_PRIVATE, None)
            DeleteObject(bf48)
            bf48 = make_font("Source Han Sans CN Medium", -48, DEFAULT)
            base_probe = probe(bf48)
        result["base_font_probe"] = base_probe

        # cmap as seen by GDI
        SelectObject(hdc, f48)
        cps = sorted(out_cmap)
        gdi_gids = []
        for i in range(0, len(cps), 512):
            gdi_gids += glyph_indices("".join(chr(c) for c in cps[i:i + 512]))
        gid_mismatch = [u(cp) for cp, g in zip(cps, gdi_gids) if g != gid_of[cp]]
        excluded = [p["cp"] for p in inputs["preserve"] if p["cp"] not in out_cmap]
        excl_g = glyph_indices("".join(chr(c) for c in excluded)) if excluded else []
        result["gdi_cmap"] = {"code_points_checked": len(cps), "glyph_index_mismatches": gid_mismatch[:50],
                              "mismatch_count": len(gid_mismatch),
                              "excluded_preserve_reported_missing": sum(1 for g in excl_g if g == 0xFFFF),
                              "excluded_preserve_total": len(excluded)}
        if gid_mismatch:
            errors.append(f"{len(gid_mismatch)} GDI glyph index mismatches")

        # advances at 1000 ppem (= font units)
        SelectObject(hdc, f1000)
        tm = TEXTMETRICW()
        GetTextMetricsW(hdc, ctypes.byref(tm))
        adv_bad = []
        abc = ABC()
        for cp in cps:
            if GetCharABCWidthsW(hdc, cp, cp, ctypes.byref(abc)):
                gdi_adv = abc.abcA + abc.abcB + abc.abcC
                if abs(gdi_adv - hmtx[out_cmap[cp]][0]) > 1:
                    adv_bad.append((u(cp), gdi_adv, hmtx[out_cmap[cp]][0]))
            else:
                adv_bad.append((u(cp), None, hmtx[out_cmap[cp]][0]))
        result["gdi_metrics_1000ppem"] = {"tmAscent": tm.tmAscent, "tmDescent": tm.tmDescent,
                                          "tmHeight": tm.tmHeight, "tmAveCharWidth": tm.tmAveCharWidth,
                                          "tmMaxCharWidth": tm.tmMaxCharWidth,
                                          "tmPitchAndFamily": tm.tmPitchAndFamily, "tmCharSet": tm.tmCharSet,
                                          "advance_mismatches": adv_bad[:30], "advance_mismatch_count": len(adv_bad)}
        if adv_bad:
            errors.append(f"{len(adv_bad)} GDI advance mismatches")

        # glyph bitmaps: borrowed slots via Unicode (W) and CP932 bytes (A), against the base font
        def ansi_code(b):
            return b[0] if len(b) == 1 else (b[0] << 8) | b[1]

        bfail, sim_t, sim_o, sim_p = [], [], [], []
        a_mismatch, alias_mismatch = [], []
        for r in inputs["replace"]:
            SelectObject(hdc, f48)
            w_slot, inc = glyph_canvas(r["slot"])
            a_slot, _ = glyph_canvas(ansi_code(bytes.fromhex(r["cp932_hex"])), ansi=True)
            w_alias, _ = glyph_canvas(r["target"]) if r["target"] in out_cmap else (w_slot, None)
            if w_slot is None or a_slot != w_slot:
                a_mismatch.append(r["cp932_hex"])
            if w_alias != w_slot:
                alias_mismatch.append(u(r["slot"]))
            if r["target"] in SYNTH_EMPTY_ZERO_WIDTH:
                if w_slot is None or any(w_slot) or inc != 0:
                    bfail.append({"cp932": r["cp932_hex"], "problem": "zero-width target not empty/zero advance"})
                continue
            SelectObject(hdc, bf48)
            b_t, _ = glyph_canvas(r["target"])
            b_o, _ = glyph_canvas(r["slot"])
            st, so = pearson(w_slot, b_t), pearson(w_slot, b_o)
            sim_t.append(st)
            sim_o.append(so)
            if st is None or st < SIM_SAME_MIN or (so is not None and so >= st):
                bfail.append({"cp932": r["cp932_hex"], "slot": chr(r["slot"]), "target": chr(r["target"]),
                              "sim_target": st, "sim_original": so})
        pa_mismatch, low_p = [], []
        for p in inputs["preserve"]:
            if p["cp"] not in out_cmap:
                continue
            SelectObject(hdc, f48)
            w_p, _ = glyph_canvas(p["cp"])
            a_p, _ = glyph_canvas(ansi_code(bytes.fromhex(p["cp932"][0])), ansi=True)
            if w_p is None or a_p != w_p:
                pa_mismatch.append(p["cp932"][0])
            if p["cp"] in WHITESPACE_CPS or w_p is None:
                continue
            SelectObject(hdc, bf48)
            b_p, _ = glyph_canvas(p["cp"])
            s = pearson(w_p, b_p)
            sim_p.append(s)
            if s is None or s < SIM_SAME_MIN:
                low_p.append({"cp": u(p["cp"]), "char": chr(p["cp"]), "sim": s})
        result["gdi_bitmaps"] = {
            "size_px": 48, "format": "GetGlyphOutline GGO_GRAY8_BITMAP",
            "borrowed_checked": len(inputs["replace"]),
            "ansi_cp932_path_mismatches": a_mismatch[:30], "ansi_cp932_path_mismatch_count": len(a_mismatch),
            "preserved_ansi_path_mismatch_count": len(pa_mismatch), "preserved_ansi_path_mismatches": pa_mismatch[:30],
            "slot_vs_real_unicode_alias_mismatch_count": len(alias_mismatch),
            "similarity_slot_vs_base_target": summarize(sim_t),
            "similarity_slot_vs_base_original": summarize(sim_o),
            "similarity_preserved_vs_base": summarize(sim_p),
            "preserved_low_similarity_info": low_p,
            "base_font_selected": base_probe["selected_base_font"],
            "failures": bfail[:40], "failure_count": len(bfail),
            "criterion": "borrowed slots strict (>= %.2f to base target and closer than to base original); "
                         "preserved similarity informational (GDI glyph indices + static outline proof are "
                         "authoritative); W and A paths must produce identical bitmaps" % SIM_SAME_MIN,
        }
        if bfail or a_mismatch or alias_mismatch or pa_mismatch:
            errors.append("GDI bitmap checks failed")

        result["previews"] = render_previews(
            args, inputs, out_cmap, locals_for_preview=dict(
                make_font=make_font, probe=probe, SelectObject=SelectObject, DeleteObject=DeleteObject,
                CreateCompatibleDC=CreateCompatibleDC, DeleteDC=DeleteDC, CreateDIBSection=CreateDIBSection,
                BITMAPINFO=BITMAPINFO, PatBlt=PatBlt, SetBkMode=SetBkMode, SetTextColor=SetTextColor,
                SetTextAlign=SetTextAlign, ExtTextOutW=ExtTextOutW, ExtTextOutA=ExtTextOutA,
                GetTextExtentPoint32W=GetTextExtentPoint32W, CreatePen=CreatePen, MoveToEx=MoveToEx,
                LineTo=LineTo, GdiFlush=GdiFlush, TEXTMETRICW=TEXTMETRICW, GetTextMetricsW=GetTextMetricsW,
                Image=Image, ctypes=ctypes, wt=wt, font_sha=font_sha, SHIFTJIS=SHIFTJIS, DEFAULT=DEFAULT,
                request_face=request_face))
        for h in (f48, f1000, bf48):
            DeleteObject(h)
    finally:
        DeleteDC(hdc)
        result["RemoveFontResourceExW"] = bool(RemoveFontResourceExW(str(font_path), FR_PRIVATE, None))
        if base_added:
            RemoveFontResourceExW(str(base_path), FR_PRIVATE, None)
    result["errors"] = errors
    Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 1 if errors else 0


def render_previews(args, inputs, out_cmap, locals_for_preview):
    g = locals_for_preview
    ctypes, wt = g["ctypes"], g["wt"]
    SelectObject = g["SelectObject"]
    previews = {}

    class Canvas:
        def __init__(self, w, h):
            self.w, self.h = w, h
            self.dc = g["CreateCompatibleDC"](None)
            bmi = g["BITMAPINFO"]()
            hdr = bmi.bmiHeader
            hdr.biSize, hdr.biWidth, hdr.biHeight = ctypes.sizeof(hdr), w, -h
            hdr.biPlanes, hdr.biBitCount = 1, 32
            self.bits = ctypes.c_void_p()
            self.bmp = g["CreateDIBSection"](self.dc, ctypes.byref(bmi), 0, ctypes.byref(self.bits), None, 0)
            SelectObject(self.dc, self.bmp)
            g["PatBlt"](self.dc, 0, 0, w, h, 0x00FF0062)
            g["SetBkMode"](self.dc, 1)
            g["SetTextAlign"](self.dc, 24)  # TA_BASELINE | TA_LEFT

        def measure(self, hfont, s):
            SelectObject(self.dc, hfont)
            sz = wt.SIZE()
            g["GetTextExtentPoint32W"](self.dc, s, len(s), ctypes.byref(sz))
            return sz.cx

        def metrics(self, hfont):
            SelectObject(self.dc, hfont)
            tm = g["TEXTMETRICW"]()
            g["GetTextMetricsW"](self.dc, ctypes.byref(tm))
            return tm

        def text(self, hfont, x, y, s, color=0x000000, ansi=None):
            SelectObject(self.dc, hfont)
            g["SetTextColor"](self.dc, color)
            if ansi is not None:
                g["ExtTextOutA"](self.dc, x, y, 0, None, ansi, len(ansi), None)
            else:
                g["ExtTextOutW"](self.dc, x, y, 0, None, s, len(s), None)
            return self.measure(hfont, s) if ansi is None else None

        def hline(self, x0, x1, y, color):
            pen = g["CreatePen"](0, 1, color)
            old = SelectObject(self.dc, pen)
            g["MoveToEx"](self.dc, x0, y, None)
            g["LineTo"](self.dc, x1, y)
            SelectObject(self.dc, old)
            g["DeleteObject"](pen)

        def guides(self, hfont, x0, x1, base_y):
            tm = self.metrics(hfont)
            self.hline(x0, x1, base_y - tm.tmAscent, 0x00E0C8A0)
            self.hline(x0, x1, base_y + tm.tmDescent, 0x00E0C8A0)
            self.hline(x0, x1, base_y, 0x00A0A0F0)

        def save(self, path):
            g["GdiFlush"]()
            data = ctypes.string_at(self.bits, self.w * self.h * 4)
            img = g["Image"].frombuffer("RGB", (self.w, self.h), data, "raw", "BGRX", 0, 1)
            img.save(path, optimize=True)
            g["DeleteObject"](self.bmp)
            g["DeleteDC"](self.dc)
            previews[Path(path).name] = {"path": rel(path), "size": [self.w, self.h], "sha256": sha256_file(Path(path))}

    mk = g["make_font"]
    label = mk("Microsoft YaHei UI", -18, g["DEFAULT"])
    label_b = mk("Microsoft YaHei UI", -20, g["DEFAULT"], weight=700)
    label_big = mk("Microsoft YaHei UI", -40, g["DEFAULT"])
    small = mk("Consolas", -11, 0)
    tiny_label = mk("Microsoft YaHei UI", -13, g["DEFAULT"])
    face = g["request_face"]
    test44 = mk(face, -44, g["SHIFTJIS"])
    test32 = mk(face, -32, g["SHIFTJIS"])
    test34 = mk(face, -34, g["SHIFTJIS"])
    base32 = mk("Source Han Sans CN Medium", -32, g["DEFAULT"])
    probes = {"test44": g["probe"](test44), "test32": g["probe"](test32), "test34": g["probe"](test34),
              "base32": g["probe"](base32)}
    sel_ok = all(p["selected_output_font"] for k, p in probes.items() if k.startswith("test"))
    fname = Path(args.font).name
    sha_note = (f"请求字体名 “{face}”（= 文件名）→ 选中字体数据 SHA256 = {g['font_sha'][:16]}…"
                f"（GetFontData，{'与 ' + fname + ' 一致' if sel_ok else '与输出文件不一致！'}）")
    hexs = lambda s: " ".join(f"{b:02X}" for b in s.encode("cp932"))

    # 1) borrowed strings
    specials = [chr(r["target"]) for r in inputs["replace"] if not 0x3400 <= r["target"] <= 0x9FFF]
    special_src = "A"
    for letter, c in zip("BCDEFGHIJK", specials):
        special_src += (c * 2 if c == "\u2014" else c) + letter
    sections = [
        ("① 任务示例：传给渲染器的借字字符串", SAMPLE_BORROWED, SAMPLE_EXPECTED),
        ("② 序章句子（按 cp932_font_replace.tsv 转换后）", to_borrowed(SAMPLE_SENTENCE, inputs), SAMPLE_SENTENCE),
        ("③ 非汉字借码目标（— · U+200B 〜）", to_borrowed(special_src, inputs), special_src),
    ]
    cv = Canvas(1600, 170 + len(sections) * 360)
    y = 34
    cv.text(label_b, 20, y, f"{fname} 借码预览 · Windows GDI · AddFontResourceExW(FR_PRIVATE) · 独立测试进程")
    y += 28
    cv.text(label, 20, y, sha_note, 0x00505050)
    y += 24
    cv.text(label, 20, y, "字体/GDI 验证；游戏实测尚未进行", 0x00505050)
    y += 50
    for title, borrowed, expected in sections:
        cv.text(label_b, 20, y, title, 0x00803000)
        y += 32
        x = 40 + cv.text(label, 40, y, "传给渲染器的字符串（Unicode，用雅黑显示原样）：")
        cv.text(label, x, y, borrowed)
        y += 22
        cv.text(small, 40, y, "CP932 bytes: " + hexs(borrowed), 0x00606060)
        y += 30
        cv.text(label, 40, y, f"{fname} · ExtTextOutW（Unicode）实际渲染：", 0x00505050)
        y += 54
        cv.guides(test44, 60, 1580, y)
        cv.text(test44, 60, y, borrowed)
        y += 40
        cv.text(label, 40, y, f"{fname} · ExtTextOutA（SHIFTJIS_CHARSET，直接传 CP932 字节）实际渲染：", 0x00505050)
        y += 54
        cv.guides(test44, 60, 1580, y)
        cv.text(test44, 60, y, "", ansi=borrowed.encode("cp932"))
        y += 50
        x = 40 + cv.text(label, 40, y, "预期显示（雅黑绘制的目标文字）：")
        cv.text(label_big, x, y + 6, expected.replace("\u200b", ""), 0x00006000)
        y += 76
    cv.text(label, 20, y, "蓝线：tmAscent/tmDescent 单元格边界；红线：基线。③ 中 C 与 D 之间是 U+200B 零宽空格，预期不可见、不占宽度。", 0x00707070)
    cv.save(Path(args.preview_dir) / PREVIEW_NAMES["borrowed"])

    # 2) grid of all borrowed slots
    cols, cw, ch_ = 30, 48, 74
    rows = math.ceil(len(inputs["replace"]) / cols)
    cv = Canvas(cols * cw + 40, rows * ch_ + 90)
    cv.text(label_b, 20, 30, f"全部 {len(inputs['replace'])} 个借码位：上={fname} 渲染借字位（ExtTextOutW 传原日文汉字），下=预期目标字（雅黑）与 CP932 码")
    cv.text(label, 20, 56, sha_note, 0x00505050)
    for i, r in enumerate(inputs["replace"]):
        cx, cy = 20 + (i % cols) * cw, 80 + (i // cols) * ch_
        cv.text(test34, cx + 7, cy + 34, chr(r["slot"]))
        exp_label = "ZWSP" if r["target"] == 0x200B else chr(r["target"])
        cv.text(tiny_label if r["target"] != 0x200B else small, cx + 14 if r["target"] != 0x200B else cx + 10,
                cy + 54, exp_label, 0x00006000)
        cv.text(small, cx + 10, cy + 67, r["cp932_hex"], 0x00808080)
    cv.save(Path(args.preview_dir) / PREVIEW_NAMES["grid"])

    # 3) preserved characters
    req = inputs["required"]
    slots = {r["slot"] for r in inputs["replace"]}
    keep = lambda s: "".join(c for c in s if ord(c) in req and ord(c) not in slots)
    samples = [
        ("英文", keep("The quick brown fox jumps over the lazy dog.")),
        ("英文/符号", keep("ABCDEFGHIJKLMNOPQRSTUVWXYZ abcdefghijklmnopqrstuvwxyz !?#&()[]")),
        ("数字", keep("0123456789 ０１２３４５６７８９ 2026/11/08 12:34")),
        ("平假名", keep("あいうえお かきくけこ さしすせそ がぎぐげご ぱぴぷぺぽ ゃゅょっ")),
        ("片假名", keep("アイウエオ カキクケコ ガギグゲゴ パピプペポ ャュョッ ヴー")),
        ("汉字（日中共用）", keep("魔女 寮生 御影 学園 街道 最近 事件 感情 世界 時間 本当 大丈夫")),
        ("标点", keep("、。，．・：；？！「」『』（）【】《》〈〉…―～“”※★☆♪")),
    ]
    cv = Canvas(1500, 90 + len(samples) * 118)
    cv.text(label_b, 20, 30, f"保留字符预览：上={fname}（GDI 私有加载），下=Source Han Sans CN Medium 原字体（系统，对照）")
    cv.text(label, 20, 56, sha_note, 0x00505050)
    y = 110
    used = {}
    for title, s in samples:
        used[title] = s
        cv.text(label, 20, y, title, 0x00803000)
        cv.guides(test32, 170, 1480, y)
        cv.text(test32, 170, y, s)
        cv.text(base32, 170, y + 48, s, 0x00707070)
        y += 118
    cv.save(Path(args.preview_dir) / PREVIEW_NAMES["preserved"])
    for h in (label, label_b, label_big, small, tiny_label, test44, test32, test34, base32):
        g["DeleteObject"](h)
    return {"files": previews, "font_probes": probes, "samples": {
        "borrowed_example": {"passed_to_renderer": SAMPLE_BORROWED, "cp932": hexs(SAMPLE_BORROWED),
                             "expected_display": SAMPLE_EXPECTED},
        "sentence": {"source": SAMPLE_SENTENCE, "passed_to_renderer": to_borrowed(SAMPLE_SENTENCE, inputs),
                     "cp932": hexs(to_borrowed(SAMPLE_SENTENCE, inputs))},
        "non_han": {"expected_display": special_src, "passed_to_renderer": to_borrowed(special_src, inputs)},
        "preserved": used}}


def run_gdi_subprocess(font: Path, base: Path, preview_dir: Path, json_path: Path, opts):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    cmd = [sys.executable, str(Path(__file__).resolve()), "gdi-check", "--font", str(font),
           "--base-font", str(base), "--json", str(json_path), "--preview-dir", str(preview_dir),
           "--family-en", opts.family_en, "--family-localized", opts.family_localized]
    if json_path.exists():
        json_path.unlink()
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8")
    if not json_path.exists():
        return {"errors": [f"GDI subprocess failed (exit {proc.returncode})"], "stderr": proc.stderr[-4000:]}
    data = json.loads(json_path.read_text(encoding="utf-8"))
    data["subprocess_exit_code"] = proc.returncode
    data["parent_process_id"] = os.getpid()
    if proc.stderr.strip():
        data["stderr_tail"] = proc.stderr[-2000:]
    return data


# --------------------------------------------------------------------------- main

def owned_by_previous_report(report_path: Path, targets):
    if not report_path.exists():
        return not any(p.exists() for p in targets)
    try:
        rep = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if rep.get("generator") != GENERATOR:
        return False
    known = {v.get("path"): v.get("sha256") for v in rep.get("written_files", [])}
    return all(not p.exists() or known.get(rel(p)) == sha256_file(p) for p in targets)


def cmd_build(opts):
    base = Path(opts.base_font).resolve()
    out = Path(opts.output).resolve()
    report_path = Path(opts.report).resolve()
    preview_dir = Path(opts.preview_dir).resolve()
    license_path = out.parent / f"{out.stem}_OFL-LICENSE.txt"
    for p in (out, report_path, preview_dir):
        if FINAL_DIR in p.parents or (ROOT / "install") in p.parents:
            raise SystemExit(f"refusing to write into protected directory: {p}")
    outputs = [out, license_path] + [preview_dir / n for n in PREVIEW_NAMES.values()]
    if not opts.force and not owned_by_previous_report(report_path, outputs):
        raise SystemExit("output files already exist and are not recorded by a previous report of this "
                         "script; inspect them or pass --force")
    base_sha = sha256_file(base)
    if base_sha != EXPECTED_BASE_SHA256 and not opts.allow_other_base:
        raise SystemExit(f"base font sha256 {base_sha} differs from the expected Source Han Sans CN Medium 2.004")

    before = snapshot(protected_files(base))
    inputs = load_inputs()
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    tmp_font = WORK_DIR / f"{out.stem}.build.ttf"
    print("building ...", flush=True)
    build = build_font(base, inputs, opts, tmp_font)
    expected_metrics = {k: v for k, v in build["metrics"].items() if isinstance(v, int)}
    print("static + FreeType verification ...", flush=True)
    static = verify_static(tmp_font, base, inputs, opts, expected_metrics)

    report = {
        "generator": GENERATOR, "build_id": BUILD_ID,
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "command": " ".join([Path(sys.executable).name] + sys.argv),
        "tools": {"python": sys.version.split()[0], "fonttools": __import__("fontTools").version,
                  "pillow": __import__("PIL").__version__},
    }
    written = []
    if static["errors"]:
        report["status"] = "failed_static_verification"
        report["static_verification"] = static
        report["build"] = build
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        raise SystemExit("static verification failed:\n  " + "\n  ".join(static["errors"]))

    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(tmp_font, out)
    if sha256_file(out) != static["file"]["sha256"]:
        raise SystemExit("copied output differs from the verified build")
    written.append({"path": rel(out), **file_info(out)})
    from fontTools.ttLib import TTFont
    base_font = TTFont(str(base), lazy=True)
    bnames = {r.nameID: r.toUnicode() for r in base_font["name"].names if r.platformID == 3 and r.langID == 0x409}
    license_text = (f"{out.name} in this directory is a Modified Version of {bnames.get(4)} "
                    f"({bnames.get(5)}).\n\n{bnames[0]}\n{bnames.get(7, '')}\n\n"
                    f"{OFL_TEXT.read_text(encoding='utf-8')}")
    license_path.write_text(license_text, encoding="utf-8", newline="\n")
    written.append({"path": rel(license_path), **file_info(license_path)})

    gdi = None
    if not opts.skip_gdi:
        print("GDI verification (separate process) ...", flush=True)
        preview_dir.mkdir(parents=True, exist_ok=True)
        gdi = run_gdi_subprocess(out, base, preview_dir, WORK_DIR / "gdi_check.json", opts)
        for info in (gdi.get("previews") or {}).get("files", {}).values():
            written.append({"path": info["path"], "sha256": info["sha256"],
                            "size": (ROOT / info["path"]).stat().st_size})

    after = snapshot(protected_files(base))
    changed = [k for k in before if before[k] != after[k]]
    val = inputs["validation"]
    cross = {
        "patch9_dat_matches_validation_json": (after.get(rel(FB_DIR / "patch9.dat")) or {}).get("sha256")
        == val["build"]["patch9_dat"]["sha256"],
        "final_patch_d3d9_matches_validation_json": (after.get(rel(FINAL_DIR / "d3d9.dll")) or {}).get("sha256")
        == val["unchanged_files"]["output\\yaneurao_v21455\\final_patch\\d3d9.dll"]["sha256"],
    }
    # The cn_ copy's DLL is replaced on purpose by later deployments, so it is only identified here;
    # the before/after snapshot above proves this run did not touch it.
    install_dll = (after.get(rel(INSTALL_CN_DLL)) or {}).get("sha256")
    known_dlls = {val["unchanged_files"]["install\\cn_まほ×ろば -Witches spiritual home-\\d3d9.dll"]["sha256"]:
                  "validation.json (original VNTextProxy DLL)"}
    deployment = FB_DIR / "font_override_deployment.json"
    if deployment.exists():
        dep = json.loads(deployment.read_text(encoding="utf-8"))
        known_dlls[dep.get("deployed_dll_sha256")] = "font_override_deployment.json (forced-font DLL)"
    install_dll_info = {"path": rel(INSTALL_CN_DLL), "sha256": install_dll,
                        "identified_as": known_dlls.get(install_dll, "unknown")}
    gdi_ok = gdi is not None and not gdi.get("errors")
    mapper_summary = {}
    for label_, probe_ in ((gdi or {}).get("mapper_after_private_load") or {}).items():
        face_ = label_.split(" / ")[0]
        s = mapper_summary.setdefault(face_, {"cases": 0, "selected_output_font": 0, "selected_instead": set()})
        s["cases"] += 1
        if probe_["selected_output_font"]:
            s["selected_output_font"] += 1
        else:
            s["selected_instead"].add(f"{probe_['face']} ({probe_['data_size']} bytes)")
    for s in mapper_summary.values():
        s["selected_instead"] = sorted(s["selected_instead"])
    win = (build["metrics"]["usWinAscent"], build["metrics"]["usWinDescent"])
    overflow = max([0] + [max(ymax - win[0], -win[1] - ymin)
                          for _, ymax, ymin in static["metrics"]["glyphs_beyond_win_metrics"]])
    design = [
        {"topic": "file name / family name",
         "decision": f"file '{out.name}', English family '{opts.family_en}' (= face the DLL requests), "
                     f"ja-JP/zh-CN family '{opts.family_localized}'",
         "reason": "The original VNTextProxy d3d9.dll requests the private font by its file name, and the "
                   "later forced-font DLL loads 'MahoroCHS Gothic.ttf' and requests that English family. With "
                   "the originally requested 'MS Gothic' name GDI selected the installed msgothic.ttc instead "
                   "of the private font "
                   "(every case with fixed-pitch flags; FIXED_PITCH requests with proportional flags). "
                   "The user chose a unique name on 2026-11-08. The localized 'ＭＳ ゴシック' records are kept "
                   "so unhooked requests for the game's original face still reach this font on zh-CN systems "
                   "(except FIXED_PITCH requests).",
         "gdi_evidence_after_private_load": mapper_summary},
        {"topic": "pitch flags",
         "decision": f"{opts.pitch_flags}: post.isFixedPitch={build['pitch_flags']['post.isFixedPitch']}, "
                     f"panose.bProportion={build['pitch_flags']['panose.bProportion']}",
         "reason": "with the old font's fixed-pitch flags GDI forces every double-byte character to "
                   "2*xAvgCharWidth (1062/1000 em) instead of the hmtx advance; proportional flags give "
                   "GDI advances identical to hmtx"},
        {"topic": "vertical metrics and xAvgCharWidth",
         "decision": "ratios copied from the old patch font: win/hhea ascent 937, descent 236, xAvgCharWidth 531",
         "reason": "the game requests D3DX fonts with height=17 (positive = cell height) and width=10 "
                   "(install log yaneurao_v21455.log), so ascent+descent fixes the glyph size and "
                   "xAvgCharWidth the horizontal scale; matching the old font keeps the on-screen size. "
                   "Source Han Sans' own 1160/288 would render about 19% smaller"},
        {"topic": "outlines",
         "decision": f"CFF converted to TrueType quadratic outlines (cu2qu, max error {CU2QU_MAX_ERR} unit), "
                     "unhinted; gasp 0xFFFF:0x000F and a prep program enabling dropout control",
         "reason": "the old working font was TrueType and the DLL looks for *.ttf"},
        {"topic": "U+00B7 · (borrowed slot 9EF0)",
         "decision": "base font cmap glyph cid01644: full-width centred dot, same glyph as U+30FB ・",
         "reason": "rule: target glyph comes from the unmodified base cmap; this is Source Han Sans CN's design"},
        {"topic": "U+2014 — (borrowed slot 99ED)",
         "decision": "base font cmap glyph cid00722, advance 900 (two dashes show a small gap)",
         "reason": "rule: target glyph comes from the unmodified base cmap"},
        {"topic": "glyphs extending beyond win ascent/descent",
         "decision": "kept", "glyphs": static["metrics"]["glyphs_beyond_win_metrics"],
         "reason": f"renderers that clip to the cell may cut at most {overflow}/1000 em of these rarely "
                   "used glyphs"},
    ]
    all_ok = not static["errors"] and gdi_ok and not changed and all(cross.values())
    report.update({
        "status": ("font_and_gdi_verified_no_in_game_test" if all_ok else
                   "font_static_verified_gdi_skipped" if gdi is None and not changed else "verification_failed"),
        "statement": "字体/GDI 验证通过，游戏实测尚未进行" if all_ok else "验证未全部通过，见 errors",
        "output": {"path": rel(out), "size": out.stat().st_size, "sha256": sha256_file(out),
                   "license_file": rel(license_path)},
        "base_font": {"path": str(base), "sha256": base_sha, "full_name": bnames.get(4), "version": bnames.get(5),
                      "license": bnames.get(13), "license_url": bnames.get(14), "copyright": bnames.get(0),
                      "license_check": "SIL OFL 1.1 permits modification and redistribution with the copyright "
                                       "notice and license; the modified font must not use the Reserved Font "
                                       f"Name 'Source' as its name (it is named {opts.family_en} / {opts.family_localized}) and stays under OFL. "
                                       "OS/2 fsType of the base font is 0 (installable)."},
        "glyph_sources": {
            "U+301C": "native glyph of the base font (shared with U+FF5E); VL Gothic donor from data.dat not needed",
            "U+200B": "base font has no glyph; synthesized empty glyph with advance 0, same as the reference "
                      "font's uni200B (zero-width space is invisible by definition, not a .notdef substitute)",
            "donor_fonts_used": [],
        },
        "reference_font": {"path": rel(REFERENCE_FONT), "sha256": sha256_file(REFERENCE_FONT),
                           "used_for": "vertical metric ratios, xAvgCharWidth ratio, code page ranges"
                                       + (", pitch flags" if opts.pitch_flags == "reference" else "")},
        "internal_names": {"family_en": opts.family_en, "family_localized": opts.family_localized, "style": STYLE_NAME,
                           "postscript": ps_name(opts.family_en), "localized_name_langs": [hex(x) for x in LOCALIZED_NAME_LANGS],
                           "typographic_family_records": "omitted (identical to name ID 1/2)",
                           "file_name_matches_family": out.stem in (opts.family_en, opts.family_localized),
                           "dll_requested_face": out.stem},
        "counts": {
            "replace_rows": len(inputs["replace"]), "preserve_rows": len(inputs["preserve"]),
            "required_chars": len(inputs["required"]),
            "borrowed_slots_ok": static["glyph_checks"]["borrow_slot_ok"],
            "target_aliases_ok": static["glyph_checks"]["target_alias_ok"],
            "preserved_included_ok": static["glyph_checks"]["preserve_ok"],
            "preserved_excluded_by_subset": static["glyph_checks"]["preserve_excluded_by_subset"],
            "cmap_entries": build["cmap_entries"], "glyphs": build["glyph_count"],
        },
        "subset_policy": "only font_required_chars.txt (borrowed slots + preserved characters seen in the scanned "
                         "corpus) plus the real Unicode alias of each replacement character; preserved CP932 "
                         "characters not seen in the corpus are omitted at the user's request "
                         "(rebuild with --keep-all-preserve and a base font covering them to include all)",
        "design_decisions": design,
        "missing_glyphs": {"in_base_font": ["U+200B (synthesized as empty zero-width glyph)"],
                           "excluded_preserve_also_missing_in_base": build["preserve_excluded_missing_in_base"],
                           "in_output": []},
        "build": build,
        "static_verification": static,
        "gdi_verification": gdi,
        "inputs_and_protected_files": {"before": before, "after": after, "changed": changed,
                                       "validation_json_crosscheck": cross,
                                       "install_cn_d3d9": install_dll_info},
        "written_files": written,
        "not_done": ["游戏实测尚未进行（未部署到游戏目录、未运行游戏）",
                     f"本报告的 GDI 检查只在独立进程中按字体名 “{out.stem}”（= 文件名，= 强制字体 DLL 请求的 "
                     "family）请求字体，没有加载 d3d9.dll；DLL 的验证见 FORCE_FONT_README.md 和 font_override_test.json",
                     f"测试副本的游戏目录中应只保留 {out.name} 这一个 .ttf/.otf"] +
                    (["GDI 验证被 --skip-gdi 跳过"] if gdi is None else []),
        "errors": static["errors"] + ((gdi or {}).get("errors") or []) +
                  ([f"protected files changed: {changed}"] if changed else []) +
                  [k for k, v in cross.items() if not v],
    })
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": report["status"], "output": report["output"], "counts": report["counts"],
                      "errors": report["errors"]}, ensure_ascii=False, indent=2))
    return 0 if not report["errors"] else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    g = sub.add_parser("gdi-check")
    g.add_argument("--font", required=True)
    g.add_argument("--base-font", required=True)
    g.add_argument("--json", required=True)
    g.add_argument("--preview-dir", required=True)
    g.add_argument("--family-en", required=True)
    g.add_argument("--family-localized", required=True)
    ap.add_argument("--base-font", default=str(DEFAULT_BASE_FONT))
    ap.add_argument("--family-en", default=FAMILY_EN, help="English family name (name ID 1/4, 0x409)")
    ap.add_argument("--family-localized", default=FAMILY_JA,
                    help="family name for the ja-JP/zh-CN name records")
    ap.add_argument("--output", default=None,
                    help="output font; its file name (without extension) is the face name the DLL requests "
                         "and must equal one of the family names (default: <family-en>.ttf in font_borrow)")
    ap.add_argument("--report", default=str(DEFAULT_REPORT))
    ap.add_argument("--preview-dir", default=str(FB_DIR))
    ap.add_argument("--pitch-flags", choices=("proportional", "reference"), default="proportional",
                    help="proportional (default): GDI uses the real hmtx advances. reference: copy the old patch "
                         "font's fixed-pitch flags, which makes GDI force every double-byte character to "
                         "2*xAvgCharWidth (1062 instead of 1000 units)")
    ap.add_argument("--keep-all-preserve", action="store_true")
    ap.add_argument("--no-target-aliases", action="store_true")
    ap.add_argument("--skip-gdi", action="store_true")
    ap.add_argument("--allow-other-base", action="store_true")
    ap.add_argument("--force", action="store_true")
    opts = ap.parse_args(argv)
    if opts.cmd == "gdi-check":
        return gdi_check(opts)
    if opts.output is None:
        opts.output = str(FB_DIR / f"{opts.family_en}.ttf")
    if Path(opts.output).stem not in (opts.family_en, opts.family_localized):
        raise SystemExit("output file name must equal an internal family name (the DLL derives the face from it)")
    return cmd_build(opts)


if __name__ == "__main__":
    sys.exit(main())
