// Build as x86 and run next to the winmm proxy built with PrintableSjisTunnel.
// sjis_ext.bin must hold the UTF-16LE code units U+7231, U+94C3, U+7F2A (no BOM).
// With LE, check the result file rather than the exit code of the launcher.
#include <windows.h>
#include <mmsystem.h>
#include <cstdio>
#include <cwchar>
#include <vector>

static bool IsLocalFont(HDC dc)
{
    FILE* file = nullptr;
    if (_wfopen_s(&file, L"simhei.ttf", L"rb") != 0)
        return false;

    const DWORD size = GetFontData(dc, 0, 0, nullptr, 0);
    std::vector<BYTE> gdi, disk;
    if (size != GDI_ERROR && size != 0)
    {
        gdi.resize(size);
        disk.resize(size);
    }
    const bool match = !gdi.empty() && GetFontData(dc, 0, 0, gdi.data(), size) == size &&
        fread(disk.data(), 1, size, file) == size && fgetc(file) == EOF && disk == gdi;
    fclose(file);
    return match;
}

static bool SameGlyph(HDC dc, UINT tunnel, WCHAR unicode)
{
    MAT2 identity{ {0, 1}, {0, 0}, {0, 0}, {0, 1} };
    GLYPHMETRICS a{}, w{};
    const DWORD size = GetGlyphOutlineW(dc, unicode, GGO_GRAY8_BITMAP, &w, 0, nullptr, &identity);
    if (size == GDI_ERROR || size == 0 ||
        GetGlyphOutlineA(dc, tunnel, GGO_GRAY8_BITMAP, &a, 0, nullptr, &identity) != size)
        return false;

    std::vector<BYTE> ansi(size), wide(size);
    return GetGlyphOutlineA(dc, tunnel, GGO_GRAY8_BITMAP, &a, size, ansi.data(), &identity) == size &&
        GetGlyphOutlineW(dc, unicode, GGO_GRAY8_BITMAP, &w, size, wide.data(), &identity) == size &&
        ansi == wide && a.gmCellIncX == w.gmCellIncX && a.gmCellIncY == w.gmCellIncY &&
        a.gmptGlyphOrigin.x == w.gmptGlyphOrigin.x && a.gmptGlyphOrigin.y == w.gmptGlyphOrigin.y &&
        a.gmBlackBoxX == w.gmBlackBoxX && a.gmBlackBoxY == w.gmBlackBoxY;
}

static HFONT CreateGameFont(int height)
{
    return CreateFontA(height, 11, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE, SHIFTJIS_CHARSET,
        OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, DEFAULT_QUALITY, FIXED_PITCH, "MS Gothic");
}

static bool CheckSizeChanges(FILE* result)
{
    HDC dc = CreateCompatibleDC(nullptr);
    HFONT smallFont = CreateGameFont(-12);
    HFONT independent = CreateGameFont(-12);
    const bool separate = smallFont != nullptr && independent != nullptr && smallFont != independent;
    HGDIOBJ original = SelectObject(dc, smallFont);
    TEXTMETRICW smallMetrics{}, largeMetrics{};
    GetTextMetricsW(dc, &smallMetrics);

    // Same order as MONOMONO: delete the old font before creating and selecting
    // the new one, including when the old font is still selected into the DC.
    const bool deleted = DeleteObject(smallFont) != FALSE;
    HFONT large = deleted ? CreateGameFont(-26) : nullptr;
    if (large != nullptr)
        SelectObject(dc, large);
    GetTextMetricsW(dc, &largeMetrics);
    const bool grew = large != nullptr && GetCurrentObject(dc, OBJ_FONT) == large &&
        largeMetrics.tmHeight > smallMetrics.tmHeight;

    HDC stockDc = CreateCompatibleDC(nullptr);
    HGDIOBJ stockFont = GetCurrentObject(stockDc, OBJ_FONT);
    const bool stockKept = stockFont != nullptr && TextOutA(stockDc, 0, 0, "ABC", 3) &&
        GetCurrentObject(stockDc, OBJ_FONT) == stockFont;
    const bool pass = separate && deleted && grew && stockKept;
    fprintf(result, "independent=%d deleted=%d small=%ld large=%ld stockKept=%d sizesPass=%d\n",
        separate, deleted, smallMetrics.tmHeight, largeMetrics.tmHeight, stockKept, pass);

    DeleteDC(stockDc);
    SelectObject(dc, original);
    if (large != nullptr)
        DeleteObject(large);
    if (!deleted)
        DeleteObject(smallFont);
    if (independent != smallFont)
        DeleteObject(independent);
    DeleteDC(dc);
    return pass;
}

int wmain(int argc, wchar_t* argv[])
{
    timeGetTime(); // Force a normal WINMM import, just like the game.
    FILE* result = nullptr;
    if (fopen_s(&result, "simhei-probe.log", "wb") != 0)
        return 2;

    const bool noFont = argc > 1 && wcscmp(argv[1], L"--no-font") == 0;
    // Reproduce MONOMONO's CreateFontA request for a Shift-JIS font.
    HDC dc = CreateCompatibleDC(nullptr);
    HFONT font = CreateGameFont(-26);
    HGDIOBJ previous = SelectObject(dc, font);
    LOGFONTW lf{};
    GetObjectW(font, sizeof(lf), &lf);
    WCHAR face[LF_FACESIZE]{};
    GetTextFaceW(dc, LF_FACESIZE, face);
    char selectedFace[LF_FACESIZE * 3]{};
    WideCharToMultiByte(CP_UTF8, 0, face, -1, selectedFace, sizeof(selectedFace), nullptr, nullptr);
    const int charset = GetTextCharset(dc);
    const bool local = IsLocalFont(dc);
    const WCHAR chinese[] = L"\u7231\u94C3\u7F2A";
    WORD ids[3]{};
    const bool glyphs = GetGlyphIndicesW(dc, chinese, 3, ids, GGI_MARK_NONEXISTING_GLYPHS) == 3 &&
        ids[0] != 0xffff && ids[1] != 0xffff && ids[2] != 0xffff;
    const bool outlines = glyphs && SameGlyph(dc, 0x8121, chinese[0]) &&
        SameGlyph(dc, 0x8122, chinese[1]) && SameGlyph(dc, 0x8123, chinese[2]);
    const bool pass = noFont
        ? !local && wcscmp(lf.lfFaceName, L"MS Gothic") == 0 && lf.lfCharSet == SHIFTJIS_CHARSET && lf.lfWidth == 11
        : local && charset == GB2312_CHARSET && outlines;

    fprintf(result, "oem=%u requestedCharset=%u face=%s selectedCharset=%d localFile=%d glyphs=%d outlines=%d pass=%d\n",
        GetOEMCP(), lf.lfCharSet, selectedFace, charset, local, glyphs, outlines, pass);
    const bool sizesPass = CheckSizeChanges(result);
    fclose(result);
    SelectObject(dc, previous);
    DeleteObject(font);
    DeleteDC(dc);
    return pass && sizesPass ? 0 : 1;
}
