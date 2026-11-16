#!/usr/bin/env python3
"""Build an audited, ordinary-CP932 font-borrowing map (does not build a font).

The mapping is a build-time input to VNTextPatch --fontmap. No mapping file is
needed by the game. Existing archives, DLLs and installation files are read-only.
"""
from __future__ import annotations

import argparse
import collections
import csv
import ctypes
from ctypes import wintypes as wt
import functools
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import unicodedata

import mahoroba_arc as arc


ROOT = Path(__file__).resolve().parents[1]
TEXT_EXTENSIONS = {'.ks', '.txt', '.csv', '.asd', '.sli', '.ini', '.cfg', '.xml', '.tjs'}
RESERVED = set('龠籥鑰')  # Existing VNTextProxy formatting switches.
AVOID_LOW_BYTES = {0x5C}  # Also avoid a bytewise backslash/escape ambiguity.
TUNNEL_SKIPS = (9, 10, 13, 32, 44)

kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
mbtowc = kernel32.MultiByteToWideChar
mbtowc.argtypes = [wt.UINT, wt.DWORD, ctypes.c_char_p, ctypes.c_int, wt.LPWSTR, ctypes.c_int]
mbtowc.restype = ctypes.c_int
wctomb = kernel32.WideCharToMultiByte
wctomb.argtypes = [wt.UINT, wt.DWORD, wt.LPCWSTR, ctypes.c_int, wt.LPSTR, ctypes.c_int, ctypes.c_char_p, ctypes.POINTER(wt.BOOL)]
wctomb.restype = ctypes.c_int


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def cp932_decode(data: bytes) -> str:
    if not data:
        return ''
    n = mbtowc(932, 8, data, len(data), None, 0)
    if n == 0:
        raise UnicodeError(f'Invalid CP932 byte sequence (Win32 error {ctypes.get_last_error()})')
    result = ctypes.create_unicode_buffer(n)
    if mbtowc(932, 8, data, len(data), result, n) != n:
        raise UnicodeError('CP932 conversion failed')
    return result[:n]


@functools.lru_cache(maxsize=None)
def native_bytes(c: str) -> bytes | None:
    if len(c) != 1 or ord(c) > 0xFFFF or 0xD800 <= ord(c) <= 0xDFFF:
        return None
    output = ctypes.create_string_buffer(8)
    used_default = wt.BOOL()
    n = wctomb(932, 0x400, c, 1, output, len(output), None, ctypes.byref(used_default))
    if not n or used_default.value:
        return None
    data = output.raw[:n]
    return data if cp932_decode(data) == c else None


def tunnel_bytes(index: int) -> bytes:
    high_index, low_index = divmod(index, 58)
    high = 0x81 + high_index if high_index < 31 else 0xE0 + high_index - 31
    low = low_index + 1
    for skip in TUNNEL_SKIPS:
        if low >= skip:
            low += 1
    return bytes((high, low))


def decode_legacy(data: bytes, mapping: str) -> str:
    lookup = {tunnel_bytes(i): c for i, c in enumerate(mapping)}
    result = []
    i = 0
    while i < len(data):
        lead = data[i]
        length = 2 if 0x81 <= lead <= 0x9F or 0xE0 <= lead <= 0xFC else 1
        chunk = data[i:i + length]
        if len(chunk) != length:
            raise ValueError('Truncated legacy script character')
        result.append(lookup[chunk] if chunk in lookup else cp932_decode(chunk))
        i += length
    return ''.join(result)


def json_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from json_strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from json_strings(item)


def text_decode(data: bytes) -> tuple[str, str]:
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        return data.decode('utf-16'), 'utf-16'
    if data.startswith(b'\xef\xbb\xbf'):
        return data.decode('utf-8-sig'), 'utf-8-sig'
    return cp932_decode(data), 'cp932'


def is_glyph(c: str) -> bool:
    return ord(c) >= 0x20 and not unicodedata.category(c).startswith('C')


def write_tsv(path: Path, fields: list[str], rows: list[dict]) -> None:
    with path.open('w', encoding='utf-8-sig', newline='') as output:
        writer = csv.DictWriter(output, fields, delimiter='\t', lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def cp932_characters() -> dict[str, list[bytes]]:
    result = collections.defaultdict(list)
    sequences = [bytes((b,)) for b in range(256)]
    sequences += [bytes((hi, lo)) for hi in list(range(0x81, 0xA0)) + list(range(0xE0, 0xFD))
                  for lo in range(0x40, 0xFD) if lo != 0x7F]
    for data in sequences:
        try:
            text = cp932_decode(data)
        except UnicodeError:
            continue
        if len(text) == 1 and is_glyph(text):
            result[text].append(data)
    return dict(result)


def japanese_literal(text: str) -> bool:
    return (len(text) >= 4 and all(c.isprintable() or c in '\r\n\t' for c in text)
            and sum(0x3000 <= ord(c) <= 0x9FFF or 0xFF66 <= ord(c) <= 0xFF9D for c in text) >= 2)


def build_scripts(output: Path, source: Path, executable: Path, legacy: str, rows: list[dict]) -> dict:
    scripts = output / 'scripts_cp932'
    scripts.mkdir(exist_ok=True)
    if (scripts / 'sjis_ext.bin').exists():
        raise ValueError('Refusing to reuse a script output folder containing sjis_ext.bin')
    command = [str(executable.resolve()), 'insertlocal', str(source / 'original_scripts_cp932'),
               str(source / 'translation_json'), str(scripts), '--format=YaneuraoKs',
               '--fontmap=' + str(output / 'cp932_font_replace.tsv')]
    run = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
    (output / 'vntt_build.log').write_bytes(run.stdout)
    if run.returncode:
        raise RuntimeError(f'VNTT failed with exit code {run.returncode}; see vntt_build.log')
    previous = source / 'translated_scripts_cp932_tunnel'
    paths = sorted(scripts.glob('*.ks'))
    if {p.name for p in paths} != {p.name for p in previous.glob('*.ks')}:
        raise ValueError('The rebuilt script set does not match the original script set')
    reverse = {row['original_char']: row['replacement_char'] for row in rows}
    checks = []
    for p in paths:
        blob = p.read_bytes()
        native = cp932_decode(blob)
        restored = ''.join(reverse.get(c, c) for c in native)
        if restored != decode_legacy((previous / p.name).read_bytes(), legacy):
            raise ValueError(f'Rebuilt script content differs from the existing translation: {p.name}')
        checks.append({'name': p.name, 'size': len(blob), 'sha256': sha(blob)})
    if (scripts / 'sjis_ext.bin').exists():
        raise ValueError('Font mode unexpectedly produced sjis_ext.bin')
    script_result = {'script_count': len(paths), 'differences': [], 'sjis_ext_bin_created': False, 'scripts': checks}
    (output / 'script_validation.json').write_text(json.dumps(script_result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    patch = output / 'patch9.dat'
    arc.command_pack(scripts, patch, '.ks')
    # command_pack has already verified every payload through the archive reader.
    entries = arc.read_embedded_index(patch)
    return {'script_count': len(paths), 'all_decoded_scripts_match_existing_translation': True,
            'strict_windows_cp932_decode': True, 'sjis_ext_bin_created': False,
            'archive_entries': len(entries), 'archive_all_payloads_roundtrip': True,
            'patch9_dat': {'size': patch.stat().st_size, 'sha256': sha(patch.read_bytes())},
            'vntt_executable': str(executable.resolve()), 'vntt_sha256': sha(executable.read_bytes())}


def check_font_sources(game: Path, rows: list[dict], preserve: list[dict]) -> dict:
    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        return {'status': 'not_checked_fonttools_unavailable', 'font_created': False}
    source = ROOT / 'output/yaneurao_v21455/final_patch/MSGothic_WenQuanYi_cnjp.ttf'
    with TTFont(source) as font:
        cmap = font.getBestCmap()
        missing = [r['replacement_char'] for r in rows if cmap.get(ord(r['replacement_char'])) in (None, '.notdef')]
        missing_preserved = [r['original_char'] for r in preserve if cmap.get(ord(r['original_char'])) in (None, '.notdef')]
    fallbacks = []
    archive = game / 'data.dat'
    for entry in arc.archive_index(archive, game):
        if entry['name'] not in {'VL-Gothic-Regular.ttf', 'VL-PGothic-Regular.ttf'}:
            continue
        with TTFont(io.BytesIO(arc.read_entry(archive, entry))) as font:
            cmap = font.getBestCmap()
            covered = [c for c in missing if cmap.get(ord(c)) not in (None, '.notdef')]
            if covered:
                fallbacks.append({'archive': str(archive.relative_to(ROOT)), 'entry': entry['name'],
                                  'covered_characters': covered, 'covered_unicode': [f'U+{ord(c):04X}' for c in covered]})
    return {'status': 'font_sources_inspected', 'source_font': str(source.relative_to(ROOT)),
            'source_font_sha256': sha(source.read_bytes()), 'target_count': len(rows),
            'missing_target_glyphs': missing, 'preserve_count': len(preserve),
            'missing_preserved_glyphs': missing_preserved, 'available_fallback_sources': fallbacks,
            'font_created': False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'output/yaneurao_v21455/font_borrow')
    parser.add_argument('--vntt', type=Path, help='Also insert translations and pack a verified patch9.dat with this VNTextPatch.exe')
    args = parser.parse_args()
    output = args.output.resolve()
    source = ROOT / 'output/yaneurao_v21455/source'
    game = ROOT / 'install/まほ×ろば -Witches spiritual home-'
    legacy_path = ROOT / 'output/yaneurao_v21455/final_patch/sjis_ext.bin'
    legacy = legacy_path.read_bytes().decode('utf-16le')
    used: dict[str, set[str]] = collections.defaultdict(set)
    inventory = []
    translations = set()
    translated_texts = {}
    warnings = []

    def add(text: str, category: str, name: str, blob: bytes | None = None, encoding: str | None = None):
        for c in text:
            used[c].add(category)
        record = {'source': name, 'category': category, 'characters': len(text), 'encoding': encoding}
        if blob is not None:
            record.update(bytes=len(blob), sha256=sha(blob))
        inventory.append(record)

    for p in sorted((source / 'original_scripts_cp932').glob('*.ks')):
        blob = p.read_bytes()
        add(cp932_decode(blob), 'original_script', p.name, blob, 'cp932')
    for p in sorted((source / 'translation_json').glob('*.json')):
        blob = p.read_bytes()
        text = '\n'.join(json_strings(json.loads(blob.decode('utf-8-sig'))))
        translations.update(text)
        add(text, 'translation', p.name, blob, 'utf-8')
    for p in sorted((source / 'translated_scripts_cp932_tunnel').glob('*.ks')):
        blob = p.read_bytes()
        text = decode_legacy(blob, legacy)
        translated_texts[p.name] = text
        translations.update(text)
        add(text, 'translated_script', p.name, blob, 'legacy_tunnel')

    archives = [p for p in sorted(game.glob('*.dat')) if p.name not in {'patch.dat', 'unins000.dat'}]
    archives += sorted((game / 'arc').glob('*.dat'))
    index_cache = arc.load_lst_indexes(game)
    for archive in archives:
        listed = archive.name.lower() == 'data.dat' or archive.parent.name.lower() == 'arc'
        entries = (index_cache.get(archive.stem.lower() + '.lst') if listed and archive.name.lower() != 'init.dat' else None)
        if entries is None:
            entries = arc.read_embedded_index(archive)
        label = archive.relative_to(game).as_posix()
        add('\n'.join(e['name'] for e in entries), 'archive_filename', label + ':filenames')
        for entry in entries:
            if Path(entry['name']).suffix.lower() not in TEXT_EXTENSIONS:
                continue
            try:
                blob = arc.read_entry(archive, entry)
            except ValueError:
                # A pre-existing, single-script patch9.dat has a stale size
                # field. Scan its available text too, but never repack from it.
                if archive.name != 'patch9.dat' or not (source / 'original_scripts_cp932' / entry['name']).is_file():
                    raise
                with archive.open('rb') as original_archive:
                    original_archive.seek(entry['offset'])
                    blob = arc.decrypt(original_archive.read(entry['size']))
                warnings.append({'source': label + ':' + entry['name'],
                                 'declared_bytes': entry['size'], 'available_bytes': len(blob),
                                 'action': 'Scan available strictly decoded text; full original script is separately protected. Not a rebuild source.'})
            text, encoding = text_decode(blob)
            add(text, 'original_resource', label + ':' + entry['name'], blob, encoding)

    # Supplement the text assets with original executable string literals.
    # This is deliberately conservative; absence is not a proof about every
    # possible generated string, user-entered name or operating-system message.
    memory = ROOT / 'tmp/game_mem_45300.bin'
    if memory.exists():
        section = memory.read_bytes()[0x1E2000:0x275000]
        literals = []
        for chunk in section.split(b'\0'):
            if not 4 <= len(chunk) <= 4096:
                continue
            try:
                text = cp932_decode(chunk)
            except UnicodeError:
                continue
            if japanese_literal(text):
                literals.append(text)
        for offset in (0, 1):
            text = section[offset:len(section) - ((len(section) - offset) % 2)].decode('utf-16le', errors='surrogatepass')
            for match in re.finditer(r'[\x20-\x7e\u3000-\u9fff\uff01-\uffef]{4,}\x00', text):
                literal = match.group()[:-1]
                if japanese_literal(literal):
                    literals.append(literal)
        add('\n'.join(literals), 'exe_static_literal', str(memory.relative_to(ROOT)) + ':rdata', section, 'cp932/utf-16le string scan')

    add(''.join(chr(i) for i in range(0x20, 0x7F)), 'ascii_baseline', 'printable ASCII')
    add(''.join(RESERVED), 'proxy_reserved', 'VNTextProxy formatting switches')

    needed = {c for c in translations if native_bytes(c) is None}
    if any(ord(c) > 0xFFFF or 0xD800 <= ord(c) <= 0xDFFF for c in needed):
        raise ValueError('Supplementary/surrogate characters need a separate policy')
    order = [c for c in legacy if c in needed]
    order += sorted(needed - set(order), key=ord)
    if len(order) != len(set(order)):
        raise ValueError('Duplicate target characters')

    # Prefer unused standard JIS second-level kanji, in increasing CP932 order.
    # Do not use undefined bytes, private-use slots, NEC/IBM extensions or symbols.
    candidates = []
    for hi in list(range(0x98, 0xA0)) + list(range(0xE0, 0xEB)):
        for lo in range(0x40, 0xFD):
            code = (hi << 8) | lo
            if not 0x989F <= code <= 0xEAA4 or lo == 0x7F or lo in AVOID_LOW_BYTES:
                continue
            data = bytes((hi, lo))
            try:
                c = data.decode('shift_jis')
                if cp932_decode(data) != c:
                    continue
            except UnicodeError:
                continue
            if len(c) == 1 and 0x4E00 <= ord(c) <= 0x9FFF and c not in used and native_bytes(c) == data:
                candidates.append((c, data))
    if len(candidates) < len(order):
        raise ValueError(f'Not enough unused standard kanji slots: {len(candidates)} for {len(order)} targets')

    legacy_index = {c: i for i, c in enumerate(legacy)}
    rows = []
    for c, (carrier, data) in zip(order, candidates):
        rows.append({'cp932_hex': data.hex().upper(), 'original_char': carrier,
                     'original_unicode': f'U+{ord(carrier):04X}', 'replacement_char': c,
                     'replacement_unicode': f'U+{ord(c):04X}',
                     'legacy_tunnel_hex': tunnel_bytes(legacy_index[c]).hex().upper() if c in legacy_index else ''})
    carriers = {row['original_char'] for row in rows}
    assert not carriers.intersection(used)
    assert len(carriers) == len(rows) == len(needed)
    output.mkdir(parents=True, exist_ok=True)
    table_path = output / 'cp932_font_replace.tsv'
    if table_path.exists():
        with table_path.open(encoding='utf-8-sig', newline='') as existing:
            old_rows = list(csv.DictReader(existing, delimiter='\t'))
        if old_rows != rows:
            raise ValueError('Refusing to silently reassign an existing font map; choose a new versioned output directory')
    write_tsv(output / 'cp932_font_replace.tsv', list(rows[0]), rows)
    (output / 'cp932_font_replace.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    all_cp932 = cp932_characters()
    preserve = []
    for c in sorted(set(all_cp932) - carriers, key=ord):
        preserve.append({'original_char': c, 'original_unicode': f'U+{ord(c):04X}',
                         'cp932_hex': ' | '.join(b.hex().upper() for b in all_cp932[c]),
                         'required_by_scanned_corpus': 'yes' if c in used else 'no',
                         'sources': ','.join(sorted(used.get(c, set())))})
    write_tsv(output / 'font_preserve.tsv', list(preserve[0]), preserve)
    required = ''.join(sorted({c for c in used if is_glyph(c) and native_bytes(c) is not None} | carriers, key=ord))
    (output / 'font_required_chars.txt').write_text(required, encoding='utf-8')
    (output / 'font_replacement_source_chars.txt').write_text(''.join(order), encoding='utf-8')
    (output / 'font_replacement_slot_chars.txt').write_text(''.join(row['original_char'] for row in rows), encoding='utf-8')
    (output / 'source_inventory.json').write_text(json.dumps(inventory, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    encode_map = {row['replacement_char']: bytes.fromhex(row['cp932_hex']) for row in rows}
    reverse = {row['original_char']: row['replacement_char'] for row in rows}
    script_checks = []
    for name, text in translated_texts.items():
        encoded = b''.join(encode_map[c] if c in encode_map else native_bytes(c) for c in text)
        visible = cp932_decode(encoded)
        restored = ''.join(reverse.get(c, c) for c in visible)
        if restored != text:
            raise ValueError(f'Font-map roundtrip failed for {name}')
        script_checks.append({'name': name, 'size': len(encoded), 'sha256': sha(encoded)})

    summary = {'scheme': 'ordinary_cp932_unused_standard_kanji_font_borrowing',
               'status': 'mapping_verified_no_font_created_no_in_game_validation',
               'mapping_count': len(rows), 'unused_candidate_count': len(candidates),
               'preserve_count': len(preserve), 'required_font_codepoint_count': len(required),
               'protected_character_count': len(used), 'source_record_count': len(inventory),
               'legacy_tunnel_count': len(legacy),
               'legacy_characters_now_kept_as_native_cp932': [c for c in legacy if c not in needed],
               'carriers_absent_from_scanned_corpus': not bool(carriers.intersection(used)),
               'all_mapping_bytes_valid_windows_cp932': True,
               'legacy_script_roundtrip_count': len(script_checks),
               'runtime_sjis_ext_bin_required': False,
               'warnings': warnings,
               'unchanged_files': {str(p.relative_to(ROOT)): {'size': p.stat().st_size, 'sha256': sha(p.read_bytes())}
                                   for p in [ROOT / 'output/yaneurao_v21455/final_patch/d3d9.dll',
                                             ROOT / 'install/cn_まほ×ろば -Witches spiritual home-/d3d9.dll']},
               'limitations': ['Static text/filename/literal coverage, not arbitrary future translations or user input.',
                              'Original compiled patch.dat and uninstaller data are not game text archives.',
                              'The custom font must still be built, selected by the game and visually tested.'],
               'script_preflight': script_checks}
    if args.vntt:
        summary['build'] = build_scripts(output, source, args.vntt, legacy, rows)
        summary['status'] = 'scripts_and_archive_verified_font_pending_no_in_game_validation'
    donor_check = check_font_sources(game, rows, preserve)
    (output / 'font_donor_check.json').write_text(json.dumps(donor_check, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    summary['font_sources'] = donor_check
    (output / 'validation.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    instructions = f'''# まほ×ろば CP932 借码字体交接

> 2026-11-08 发行记录：该次交付已由用户验证通过。最终无日志包位于工作区根目录 `patch/`、`patch.zip`；本目录保留字体、固定字表和带日志构建等历史产物。根目录 `d3d9_with_log.dll` 是已验证的带日志备用 DLL。安装与源码提交见 [最终补丁说明](../../../patch/README.md)。

## 方案

仅修改专用字体与构建期脚本编码，不修改系统 CP932 码表。
字体中借用“原字”的 Unicode 位置，显示“替换字”的字形；不是把 CP932 原始字节数值当 Unicode。
映射已固定：{len(rows)} 个替换位。不要排序后重新配对，不要另行分配位置。

## 交付位置与工作边界

实际交付字体为本目录的 `MahoroCHS Gothic.ttf`，英文 family 为 `MahoroCHS Gothic`；构建脚本、`font_build_report.json` 和预览图已生成。原 [字体制作任务书](../../../docs/FONT_AGENT_PROMPT.md) 保留作历史记录，旧 `MS Gothic.ttf` 命名约定不再适用。当前强制加载与部署状态见 [强制字体 DLL](FORCE_FONT_README.md)。
本说明由 `tools/mahoroba_fontmap.py` 生成；该工具不制作字体、不部署补丁，也不执行游戏显示验证。字体是否完成须结合实际文件和构建报告判断，不能仅凭本说明或脚本验证状态认定完成。
不要修改现有 DLL、VNTT 源码、字表、`patch9.dat`、旧 `final_patch` 或 `install` 中的文件。若发现既有字体或构建脚本，先核对来源并保留他人的工作，不要盲目覆盖。

## 输入

- cp932_font_replace.tsv：UTF-8 BOM、制表符分隔。original_char/original_unicode 是要替换的 cmap 位置，replacement_char/replacement_unicode 是所需字形来源。
- font_preserve.tsv：{len(preserve)} 个其余 CP932 字符保留原字形。required_by_scanned_corpus=yes 表示已在静态语料中使用。
- font_required_chars.txt：最小已知运行时字符集合，包含原字保留位和借用位。建议先不裁剪其余 CP932 保留字，验证后再缩小。
- font_replacement_source_chars.txt 与 font_replacement_slot_chars.txt：字符数量相同、按位置一一对应。
- source_inventory.json 与 validation.json：统计范围、哈希与验证结果。

当前字体按所需字符制作子集：包含 3463 个已扫描语料使用的原字符，未收入其余 2900 个保留表位置；1121 个借用位和目标 Unicode 别名已收入。不要把完整保留表的行数当成当前字体包含全部 CP932 字符的证明，具体以 font_build_report.json 为准。

## 字体制作要求

1. 先复制源字体 cmap。将每行 original_unicode 映射到 replacement_unicode 的字形；读取字形来源时使用修改前的 cmap 快照。优先修改 cmap 引用，不要覆盖共享轮廓而连带改变保留字形。
2. 不要改变 font_preserve.tsv 所列位置的字形。也可为替换中文字保留其真实 Unicode 别名。
3. 所有 Unicode cmap 子表必须一致，至少包含 Windows 平台 3 / 编码 1 / Format 4；若保留 Format 12，同样同步修改。
4. 度量不能沿用基底字体自身的值：游戏以 D3DX `height=17`（正值，即单元格高度）、`width=10` 请求字体，ascent+descent 决定字身大小，xAvgCharWidth 决定横向缩放。当前字体按旧字体比例使用 win/hhea ascent 937、descent 236、xAvgCharWidth 531（upem 1000），CJK 汉字 advance 均为 1000，并使用比例宽度标志（固定宽度标志会让 GDI 把双字节字符宽度强制为 2×xAvgCharWidth）。源字体缺少目标字形时必须报错，不可拿 .notdef、问号或中点代替；唯一例外是本身不可见的 U+200B，按旧字体做法生成零宽空字形。
5. 当前文件名与英文 family 均使用唯一名称 `MahoroCHS Gothic`，日文 family 保留 `ＭＳ ゴシック`。不要改回公共的 `MS Gothic` 名称；新版 DLL 会优先加载该文件，并在 GDI/D3DX 字体创建时强制请求其英文 family。
6. 仅在后续授权的独立测试副本中保留这一份候选外置字体，避免 DLL 的“第一个 .ttf”搜索选中旧字体；旧字体移出该副本并保留备份。字体制作任务本身不授权修改现有游戏安装目录。不要安装或覆盖系统字体。
7. 实际已交付字体基于 Source Han Sans CN Medium，附带 OFL 许可；旧 ../final_patch/MSGothic_WenQuanYi_cnjp.ttf 仅为历史/度量参考。重建前先检查现有制作脚本和报告，不要盲目更换基底；自行确认修改和分发许可。
8. 制作完成后逐行确认借用位的字形等于目标字形、保留位不变、引用字形仍有效，并用 GDI/游戏运行验证。静态编码成功不等于正文一定选中了该字体。

### 历史参考字体的缺字

参考字体缺少 `U+301C 〜`，不能直接用缺字方框或中点顶替。原版 `data.dat` 中的 `VL-Gothic-Regular.ttf` 和 `VL-PGothic-Regular.ttf` 均含有该字形。
可用 tools/mahoroba_arc.py 提取相应字体后，从其中补入真实 U+301C 字形；合并时要处理复合字形依赖与 unitsPerEm/advance 缩放，并保留相应许可信息。
检查结果见 font_donor_check.json。本工具只检查字形来源，不生成或修改字体。
当前已交付字体的 Source Han 基底已含真实 U+301C，未使用上述 VL Gothic 补字；当前字形来源及缺字结果以 font_build_report.json 为准。

## 字体级验证与报告

- 重建并重新验证：`python tools/mahoroba_borrow_font.py`。基底须为 Source Han Sans CN Medium 2.004，哈希不符时脚本拒绝构建；输入不变时输出字节相同。依赖、参数原因及特殊字形说明见 [复现说明](../../../docs/REPRODUCE.md) 第 10.4 节。
- 重新打开输出字体，逐行核验替换位、保留位、度量、复合字形引用和 Unicode cmap 一致性；字形重排后不能只比较 glyph ID。
- 用独立进程私有加载字体，核对实际选中的字体文件或字体表，不能只凭相同 family 名称判断。
- 生成真正的借字预览：传给渲染器“{''.join(row['original_char'] for row in rows[:6])}”，应显示“{''.join(row['replacement_char'] for row in rows[:6])}”。只直接绘制真实中文不能验证借码。
- 将序章句子“得知这个街道流传着这样的传闻，也是最近的事。”先按本表转换成借字字符串，再验证显示；同时测试保留的英文、数字、假名、汉字和标点。
- 报告输入哈希、补字来源、字体名称、替换/保留验证数量、缺字、输出大小和 SHA256，并附预览。确认 DLL、字表及脚本包没有被修改。
- 未执行游戏实测时，明确记录“字体/GDI 验证通过，游戏实测尚未进行”，不得声称点号问题已解决。

## 脚本与 DLL

VNTT 使用 `--format=YaneuraoKs --fontmap=cp932_font_replace.tsv`。构建后的 patch9.dat 必须与本表配套；旧 tunnel 版 patch9.dat 不适用。
可重现构建命令：`python tools/mahoroba_fontmap.py --vntt "tmp/translation_build/fontborrow_vntt/VNTextPatch.exe"`。工具会拒绝无版本地改写既有映射；译文或资源更新导致映射变化时应使用新的 --output 目录。
运行时不需要本表、JSON 或 sjis_ext.bin；只有构建工具/字体制作需要本表。当前 DLL 仍可能记录“sjis_ext.bin missing”，这是残留日志，不代表借码方案需要该文件。
VNTT 的 --fontmap 模式不读写 sjis_ext.bin，但当前工作区的 mahoroba_fontmap.py 仍读取旧 final_patch/sjis_ext.bin 和历史 tunnel 脚本进行译文还原、顺序保持及完整比对；不要删除这些构建/回归输入。
初始借码构建没有修改 DLL；后续已新增 MahoroCHS Gothic 的强制加载、GDI 原生导出及 D3DX 创建覆盖，未改认证 bypass 和认证敏感导入逻辑，也未精简其他旧功能。旧 final_patch 仍是 tunnel 诊断包，不能与新字体混用；当前代理版本及部署记录见 FORCE_FONT_README.md。
当前工具不生成字体、不进行游戏实测，也不将产物自动部署为发行包。最新字体进度看实际 MahoroCHS Gothic.ttf 与 font_build_report.json；代理独立测试看 font_override_test.json，游戏显示状态需要单独的运行验证记录。

## 扫描边界

已保留原文脚本、译文、原版资源文本、归档文件名以及旧解包模块 .rdata 中识别到的字符串所用字符。
“未使用”只指这些静态语料，不能保证未来新增译文、自定义姓名、外部文字或未识别的二进制字符串永不使用这些借用字。
出现新字符或更新译文时须重跑冲突检查；已交付字体后不要无版本地重新分配映射。
'''
    (output / 'FONT_AGENT_README.md').write_text(instructions, encoding='utf-8')
    print(json.dumps({k: v for k, v in summary.items() if k != 'script_preflight'}, ensure_ascii=False, indent=2))
    print('OUTPUT', output)


if __name__ == '__main__':
    main()
