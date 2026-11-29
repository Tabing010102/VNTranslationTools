#include "pch.h"

#include <string>
#include <sstream>
#include <iomanip>
#include <intrin.h>
#include <usp10.h>
#include <vector>

#include "PALHooks.h"
#include "PALStateDetection.h"
#include "SharedConstants.h"
#include "Util/Logger.h"

#pragma comment(lib, "usp10.lib")

#define ENLARGE_FONT 1
#define LEGACY_KERNING 0

using namespace std;

// File-scope trampoline pointers for functions whose originals are only needed in this file
static decltype(&::CreateFontA) OrigCreateFontA = &::CreateFontA;
static decltype(&::GetGlyphOutlineA) OrigGetGlyphOutlineA = &::GetGlyphOutlineA;
static uintptr_t palModuleBase = 0;
static DWORD palModuleSize = 0;
// tmAscent from PAL's last GetTextMetricsA call. PalFontBegin stores the
// metrics and later places glyphs relative to this ascent.
static bool palTextAscentKnown = false;
static LONG palTextAscent = 0;

static bool IsPalCaller(void* returnAddress)
{
    return reinterpret_cast<uintptr_t>(returnAddress) - palModuleBase < palModuleSize;
}

void GdiProportionalizer::SetPalModule(HMODULE module)
{
    palModuleBase = reinterpret_cast<uintptr_t>(module);
    palModuleSize = DetourGetModuleSize(module);
}

/*
SoftPal uses GDI methods only to create the font and to compute the metrics and bitmap of one character at a time.
Then on its end (and beyond our control here), it adds a black outline around the bitmap and prints it onscreen itself.
It uses the GDI-returned gmCellIncX to advance its internal "pen position".
Since GDI never sees more than one letter per function call, its native kerning support doesn't do anything.

Example call sequence from SoftPal:

GdiProportionalizer::CreateFontAHook()
GdiProportionalizer::CreateFontWHook()
GdiProportionalizer::CreateFontIndirectWHook()
GdiProportionalizer::SelectObjectHook()
GdiProportionalizer::GetGlyphOutlineAHook() char: W, 0x57
GdiProportionalizer::GetGlyphOutlineAHook() char: W, 0x57
GdiProportionalizer::GetGlyphOutlineAHook() char: W, 0x57
GdiProportionalizer::GetGlyphOutlineAHook() char: h, 0x68
GdiProportionalizer::GetGlyphOutlineAHook() char: h, 0x68
GdiProportionalizer::GetGlyphOutlineAHook() char: h, 0x68
GdiProportionalizer::GetGlyphOutlineAHook() char: a, 0x61
GdiProportionalizer::GetGlyphOutlineAHook() char: a, 0x61
GdiProportionalizer::GetGlyphOutlineAHook() char: a, 0x61
GdiProportionalizer::GetGlyphOutlineAHook() char: t, 0x74
GdiProportionalizer::GetGlyphOutlineAHook() char: t, 0x74
GdiProportionalizer::GetGlyphOutlineAHook() char: t, 0x74
GdiProportionalizer::GetGlyphOutlineAHook() char: ?, 0x3f
GdiProportionalizer::GetGlyphOutlineAHook() char: ?, 0x3f
GdiProportionalizer::GetGlyphOutlineAHook() char: ?, 0x3f
GdiProportionalizer::SelectObjectHook()
GdiProportionalizer::DeleteObjectHook()
*/

#if LEGACY_KERNING
static std::unordered_map<uint32_t, int> kernAmounts;
#endif
static int currentTextOffset = 0;
static int totalAdvOut = 0;

// Cache for GetStringAdvance results, keyed by (HFONT, text).
struct StringAdvanceCacheKey {
    HFONT font;
    std::wstring text;
    bool operator==(const StringAdvanceCacheKey& other) const {
        return font == other.font && text == other.text;
    }
};
struct StringAdvanceCacheHash {
    size_t operator()(const StringAdvanceCacheKey& k) const {
        size_t h1 = std::hash<HFONT>{}(k.font);
        size_t h2 = std::hash<std::wstring>{}(k.text);
        return h1 ^ (h2 * 2654435761u);
    }
};
static std::unordered_map<StringAdvanceCacheKey, int, StringAdvanceCacheHash> stringAdvanceCache;

// Maps each custom HFONT back to the game's original font name and height,
// so the Japanese fallback can use the correct original per font handle.
struct OriginalFontInfo { std::wstring name; LONG height; };
static std::unordered_map<HFONT, OriginalFontInfo> originalFontMap;
// Sprite text: engine renders '<' via GDI then skips the tag body.
// Set when we detect '<' at the next position; cleared after '<' is rendered
// and we skip the body to stay in sync.
static bool spriteSkipToCloseBracket = false;

void GdiProportionalizer::ResetTextTracking()
{
    currentTextOffset = 0;
    totalAdvOut = 0;
    spriteSkipToCloseBracket = false;
}

// Check if a single character is a full-width Japanese/CJK character
static bool IsJapaneseCharacter(UINT ch)
{
    return (ch >= 0x3040 && ch <= 0x309F) ||  // Hiragana
           (ch >= 0x30A0 && ch <= 0x30FF) ||  // Katakana
           (ch >= 0x4E00 && ch <= 0x9FFF) ||  // CJK Unified Ideographs
           (ch >= 0x3400 && ch <= 0x4DBF) ||  // CJK Extension A
           (ch >= 0x3000 && ch <= 0x303F) ||  // CJK Symbols and Punctuation
           (ch >= 0xFF00 && ch <= 0xFFEF);    // Fullwidth Forms
}

// Check if text contains Japanese script characters (Hiragana, Katakana, CJK ideographs).
// Intentionally excludes CJK punctuation and fullwidth forms since those can appear in
// translated English text and should not trigger a switch to the Japanese font.
bool GdiProportionalizer::ContainsJapaneseCharacters(const wchar_t* text)
{
    if (text == nullptr)
        return false;

    for (const wchar_t* p = text; *p != L'\0'; ++p)
    {
        wchar_t ch = *p;
        if ((ch >= 0x3040 && ch <= 0x309F) ||  // Hiragana
            (ch >= 0x30A0 && ch <= 0x30FF) ||  // Katakana
            (ch >= 0x4E00 && ch <= 0x9FFF) ||  // CJK Unified Ideographs
            (ch >= 0x3400 && ch <= 0x4DBF))    // CJK Extension A
            return true;
    }
    return false;
}

void GdiProportionalizer::Init()
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::Init()");

    Proportionalizer::Init();
    ImportHooker::Hook(
        {
            { "EnumFontsA", EnumFontsAHook },
            { "EnumFontFamiliesExA", EnumFontFamiliesExAHook },
            { "CreateFontA", CreateFontAHook },
            { "CreateFontIndirectA", CreateFontIndirectAHook },
            { "CreateFontW", CreateFontWHook },
            { "CreateFontIndirectW", CreateFontIndirectWHook },
            { "SelectObject", SelectObjectHook },
            { "DeleteObject", DeleteObjectHook },
            { "GetTextExtentPointA", GetTextExtentPointAHook },
            { "GetTextExtentPoint32A", GetTextExtentPoint32AHook },
            { "TextOutA", TextOutAHook },
            { "GetGlyphOutlineA", GetGlyphOutlineAHook },
            { "GetTextMetricsA", GetTextMetricsAHook }
        }
    );

    // Also hook via DetourAttach on the actual GDI function bodies.
    // This catches callers that bypass the IAT (e.g. PAL.dll in Yureaka).
    DetourTransactionBegin();
    DetourUpdateThread(GetCurrentThread());
    DetourAttach(&(PVOID&)OrigCreateFontA, (PVOID)CreateFontAHook);
    DetourAttach(&(PVOID&)OrigSelectObject, (PVOID)SelectObjectHook);
    DetourAttach(&(PVOID&)OrigDeleteObject, (PVOID)DeleteObjectHook);
    DetourAttach(&(PVOID&)OrigGetGlyphOutlineA, (PVOID)GetGlyphOutlineAHook);
    LONG err = DetourTransactionCommit();
    proxy_log(LogCategory::TEXT, "GdiProportionalizer: DetourAttach on GDI functions result=%d", err);
}

int GdiProportionalizer::EnumFontsAHook(HDC hdc, LPCSTR lpLogfont, FONTENUMPROCA lpProc, LPARAM lParam)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::EnumFontsAHook()");

    EnumFontsContext context;
    context.OriginalProc = lpProc;
    context.OriginalContext = lParam;
    context.Extended = false;
    return EnumFontsW(hdc, lpLogfont != nullptr ? SjisTunnelEncoding::Decode(lpLogfont).c_str() : nullptr, &EnumFontsProc, (LPARAM)&context);
}

int GdiProportionalizer::EnumFontFamiliesExAHook(HDC hdc, LPLOGFONTA lpLogfont, FONTENUMPROCA lpProc, LPARAM lParam, DWORD dwFlags)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::EnumFontFamiliesExAHook()");

    LOGFONTW logFontW = ConvertLogFontAToW(*lpLogfont);
    EnumFontsContext context;
    context.OriginalProc = lpProc;
    context.OriginalContext = lParam;
    context.Extended = true;
    return EnumFontFamiliesExW(hdc, &logFontW, &EnumFontsProc, (LPARAM)&context, dwFlags);
}

int GdiProportionalizer::EnumFontsProc(const LOGFONTW* lplf, const TEXTMETRICW* lptm, DWORD dwType, LPARAM lpData)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::EnumFontsProc()");

    EnumFontsContext* pContext = (EnumFontsContext*)lpData;
    ENUMLOGFONTEXDVA logFontExA;
    logFontExA.elfEnumLogfontEx.elfLogFont = ConvertLogFontWToA(*lplf);
    if (pContext->Extended)
    {
        ENUMLOGFONTEXDVW* pLogFontExW = (ENUMLOGFONTEXDVW*)lplf;
        strcpy_s((char*)logFontExA.elfEnumLogfontEx.elfFullName, sizeof(logFontExA.elfEnumLogfontEx.elfFullName), SjisTunnelEncoding::Encode(pLogFontExW->elfEnumLogfontEx.elfFullName).c_str());
        strcpy_s((char*)logFontExA.elfEnumLogfontEx.elfScript,   sizeof(logFontExA.elfEnumLogfontEx.elfScript),   SjisTunnelEncoding::Encode(pLogFontExW->elfEnumLogfontEx.elfScript).c_str());
        strcpy_s((char*)logFontExA.elfEnumLogfontEx.elfStyle,    sizeof(logFontExA.elfEnumLogfontEx.elfStyle),    SjisTunnelEncoding::Encode(pLogFontExW->elfEnumLogfontEx.elfStyle).c_str());
        logFontExA.elfDesignVector = pLogFontExW->elfDesignVector;
    }

    TEXTMETRICA textMetricA = ConvertTextMetricWToA(*lptm);
    return pContext->OriginalProc(&logFontExA.elfEnumLogfontEx.elfLogFont, &textMetricA, dwType, pContext->OriginalContext);
}

HFONT GdiProportionalizer::CreateFontAHook(int cHeight, int cWidth, int cEscapement, int cOrientation, int cWeight,
    DWORD bItalic, DWORD bUnderline, DWORD bStrikeOut, DWORD iCharSet, DWORD iOutPrecision, DWORD iClipPrecision,
    DWORD iQuality, DWORD iPitchAndFamily, LPCSTR pszFaceName)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::CreateFontAHook()");

    return CreateFontWHook(
        cHeight,
        cWidth,
        cEscapement,
        cOrientation,
        cWeight,
        bItalic,
        bUnderline,
        bStrikeOut,
        iCharSet,
        iOutPrecision,
        iClipPrecision,
        iQuality,
        iPitchAndFamily,
        StringUtil::ToWString(pszFaceName).c_str()
    );
}

HFONT GdiProportionalizer::CreateFontIndirectAHook(LOGFONTA* pFontInfo)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::CreateFontIndirectAHook()");

    return CreateFontWHook(
        pFontInfo->lfHeight,
        pFontInfo->lfWidth,
        pFontInfo->lfEscapement,
        pFontInfo->lfOrientation,
        pFontInfo->lfWeight,
        pFontInfo->lfItalic,
        pFontInfo->lfUnderline,
        pFontInfo->lfStrikeOut,
        pFontInfo->lfCharSet,
        pFontInfo->lfOutPrecision,
        pFontInfo->lfClipPrecision,
        pFontInfo->lfQuality,
        pFontInfo->lfPitchAndFamily,
        StringUtil::ToWString(pFontInfo->lfFaceName).c_str()
    );
}

HFONT GdiProportionalizer::CreateFontWHook(int cHeight, int cWidth, int cEscapement, int cOrientation, int cWeight,
    DWORD bItalic, DWORD bUnderline, DWORD bStrikeOut, DWORD iCharSet, DWORD iOutPrecision, DWORD iClipPrecision,
    DWORD iQuality, DWORD iPitchAndFamily, LPCWSTR pszFaceName)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::CreateFontWHook()");

    LOGFONTW fontInfo;
    fontInfo.lfHeight = cHeight;
    fontInfo.lfWidth = cWidth;
    fontInfo.lfEscapement = cEscapement;
    fontInfo.lfOrientation = cOrientation;
    fontInfo.lfWeight = cWeight;
    fontInfo.lfItalic = (BYTE) bItalic;
    fontInfo.lfUnderline = (BYTE) bUnderline;
    fontInfo.lfStrikeOut = (BYTE) bStrikeOut;
    fontInfo.lfCharSet = (BYTE) iCharSet;
    fontInfo.lfOutPrecision = (BYTE) iOutPrecision;
    fontInfo.lfClipPrecision = (BYTE) iClipPrecision;
    fontInfo.lfQuality = (BYTE) iQuality;
    fontInfo.lfPitchAndFamily = (BYTE) iPitchAndFamily;
    wcscpy_s(fontInfo.lfFaceName, pszFaceName);
    return CreateFontIndirectWHook(&fontInfo);
}

std::string WideToUTF8(const wchar_t* wstr)
{
    int size = WideCharToMultiByte(
        CP_UTF8, 0, wstr, -1, nullptr, 0, nullptr, nullptr);

    std::string result(size - 1, '\0');
    WideCharToMultiByte(
        CP_UTF8, 0, wstr, -1, result.data(), size, nullptr, nullptr);

    return result;
}

HFONT GdiProportionalizer::CreateFontIndirectWHook(LOGFONTW* pFontInfo)
{
    if (CustomFontName.empty())
    {
        LastFontName = pFontInfo->lfFaceName;
        proxy_log(LogCategory::TEXT, "GdiProportionalizer::CreateFontIndirectWHook(): engineRequestedFaceName: %s, height: %d",
            WideToUTF8(pFontInfo->lfFaceName).c_str(), pFontInfo->lfHeight);

        return FontManager.FetchFont(*pFontInfo)->GetGdiHandle();
    }

    wstring origName = pFontInfo->lfFaceName;
    LONG origHeight = pFontInfo->lfHeight;
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::CreateFontIndirectWHook(): game original font: '%s', height: %d",
        WideToUTF8(origName.c_str()).c_str(), origHeight);

    LONG increase = 0;
#if ENLARGE_FONT
    increase = RuntimeConfig::FontHeightIncrease();
#endif
    LONG height = origHeight + increase; // normally 21

    // The game's MS Gothic/MS Mincho fonts have no internal leading, so their
    // cell height is also the em size, and KOISOKU1 advances full-width text
    // by exactly that size. The configured CJK font has a much taller cell, so ask
    // for the em size instead to keep glyph size and width the same.
    if (RuntimeConfig::UseFontFaces())
        height = -(abs(origHeight) + increase);

    LastFontName = CustomFontName;

    proxy_log(LogCategory::TEXT, "GdiProportionalizer::CreateFontIndirectWHook(): CustomFontName: %ls, height: %d",
        CustomFontName.c_str(), height);

    Font* pFont = FontManager.FetchFont(CustomFontName, height, Bold, Italic, Underline);
    HFONT hFont = pFont->GetGdiHandle();

    // Store the original font info keyed by the custom HFONT we return
    originalFontMap[hFont] = { origName, origHeight };

    proxy_log(LogCategory::TEXT, "GdiProportionalizer::CreateFontIndirectWHook(): returning HFONT 0x%p", hFont);
    return hFont;
}

HGDIOBJ GdiProportionalizer::SelectObjectHook(HDC hdc, HGDIOBJ obj)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::SelectObjectHook() ENTER: hdc=0x%p, obj=0x%p", hdc, obj);
    const unsigned char* currentText;
    if ((isChoice || isSaveScreen) && spriteText)
        currentText = spriteText;
    else
        currentText = fontBeginText;
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::SelectObjectHook(): currentText: %s", currentText);

    // Check if this is a font we manage and if text contains Japanese characters
    Font* pFont = FontManager.GetFont(static_cast<HFONT>(obj));
    if (RuntimeConfig::JapaneseFontFallback() && pFont != nullptr && !CustomFontName.empty() && currentText != nullptr)
    {
        auto it = originalFontMap.find(static_cast<HFONT>(obj));
        if (it != originalFontMap.end())
        {
            // Extended Chinese characters are transported as SJIS tunnel
            // pairs.  They decode to CJK code points too, but must stay on
            // the custom GDI font path: the original MS Gothic fallback may
            // not contain them, and PAL type 4 cannot render tunnel pairs.
            const char* text = reinterpret_cast<const char*>(currentText);
            if (!SjisTunnelEncoding::ContainsTunnelCharacters(text)
                && ContainsJapaneseCharacters(SjisTunnelEncoding::Decode(text).c_str()))
            {
                const auto& orig = it->second;
                pFont = FontManager.FetchFont(orig.name, orig.height, false, false, false);
                obj = pFont->GetGdiHandle();
                proxy_log(LogCategory::TEXT, "GdiProportionalizer::SelectObjectHook(): Switching to game font '%s' (height %d) for Japanese text: %s",
                    WideToUTF8(orig.name.c_str()).c_str(), orig.height, currentText);
            }
        }
    }

    if (pFont != nullptr)
        CurrentFonts[hdc] = pFont;

    HGDIOBJ ret = OrigSelectObject(hdc, obj);

#if LEGACY_KERNING
    DWORD count = GetKerningPairsW(hdc, 0, nullptr);
    if (count == 0) {
        proxy_log(LogCategory::TEXT, "A: 0 kerning pairs");
        // No pairs or error; optionally check GetLastError()
        return ret;
    }

    // Allocate and fetch the pairs
    std::vector<KERNINGPAIR> pairs(count);
    DWORD got = GetKerningPairsW(hdc, count, pairs.data());
    proxy_log(LogCategory::TEXT, "B: %d kerning pairs", got);
    if (got == 0) {
        // Failed; optionally check GetLastError()
        return ret;
    }

    // Store as key = wFirst | (wSecond << 16), value = iKernAmount
    kernAmounts.reserve(kernAmounts.size() + got);
    for (DWORD i = 0; i < got; ++i) {
        const KERNINGPAIR& kp = pairs[i];
        uint32_t key = static_cast<uint32_t>(kp.wFirst)
            | (static_cast<uint32_t>(kp.wSecond) << 16);
        kernAmounts[key] = static_cast<int>(kp.iKernAmount);
    }
#endif

    return ret;
}

BOOL GdiProportionalizer::DeleteObjectHook(HGDIOBJ obj)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::DeleteObjectHook()");

    currentTextOffset = 0;
    totalAdvOut = 0;
    spriteSkipToCloseBracket = false;
    Italic = false;
    Bold = false;
    Monospace = false;

    Font* pFont = FontManager.GetFont(static_cast<HFONT>(obj));
    if (pFont != nullptr)
        return false;

    return OrigDeleteObject(obj);
}

BOOL GdiProportionalizer::GetTextExtentPointAHook(HDC hdc, LPCSTR lpString, int c, LPSIZE lpsz)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::GetTextExtentPointAHook()");

    wstring str = SjisTunnelEncoding::Decode(lpString, c);
    return GetTextExtentPointW(hdc, str.c_str(), str.size(), lpsz);
}

BOOL GdiProportionalizer::GetTextExtentPoint32AHook(HDC hdc, LPCSTR lpString, int c, LPSIZE psizl)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::GetTextExtentPoint32AHook()");

    wstring str = SjisTunnelEncoding::Decode(lpString, c);
    return GetTextExtentPoint32W(hdc, str.c_str(), str.size(), psizl);
}

BOOL GdiProportionalizer::TextOutAHook(HDC dc, int x, int y, LPCSTR pString, int count)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::TextOutAHook()");

    wstring text = SjisTunnelEncoding::Decode(pString, count);
    Font* pFont = CurrentFonts[dc];
    if (pFont == nullptr)
    {
        pFont = RuntimeConfig::UseFontFaces()
            ? FontManager.FetchFont(CustomFontName, -12, false, false, false)
            : FontManager.FetchFont(L"System", 12, false, false, false);
        SelectObjectHook(dc, pFont->GetGdiHandle());
    }

    if (!AdaptRenderArgs(text.c_str(), text.size(), pFont->GetHeight(), x, y))
        return false;

    if (!CustomFontName.empty() && (pFont->IsBold() != Bold || pFont->IsItalic() != Italic || pFont->IsUnderline() != Underline))
    {
        pFont = FontManager.FetchFont(CustomFontName, pFont->GetHeight(), Bold, Italic, Underline);
        SelectObjectHook(dc, pFont->GetGdiHandle());
    }

    return TextOutW(dc, x, y, text.data(), text.size());
}

BOOL GdiProportionalizer::GetTextMetricsAHook(HDC hdc, LPTEXTMETRICA lptm)
{
    BOOL result = GetTextMetricsA(hdc, lptm);
    if (!result || lptm == nullptr)
        return result;

    // PAL uses tmHeight as the width of a full-width space and as the step of
    // an embedded line break, and places glyphs below tmAscent. Report the em
    // box, as MS Gothic/MS Mincho do, instead of the configured font's tall cell.
    Font* pFont = FontManager.GetFont(static_cast<HFONT>(GetCurrentObject(hdc, OBJ_FONT)));
    if (RuntimeConfig::UseFontFaces() && pFont != nullptr && pFont->GetHeight() < 0)
    {
        LONG em = -pFont->GetHeight();
        lptm->tmHeight = em;
        lptm->tmAscent = pFont->GetEmBoxAscent();
        lptm->tmDescent = em - lptm->tmAscent;
        lptm->tmInternalLeading = 0;
        lptm->tmExternalLeading = 0;
    }

    if (IsPalCaller(_ReturnAddress()))
    {
        palTextAscent = lptm->tmAscent;
        palTextAscentKnown = true;
    }
    return result;
}

std::string FuFormatToString(UINT fuFormat)
{
    std::ostringstream oss;

    // --- Main formats (mutually exclusive) ---
    switch (fuFormat & 0xFF) { // low byte stores the main mode
    case GGO_METRICS:       oss << "GGO_METRICS"; break;
    case GGO_BITMAP:        oss << "GGO_BITMAP"; break;
    case GGO_NATIVE:        oss << "GGO_NATIVE"; break;
    case GGO_BEZIER:        oss << "GGO_BEZIER"; break;
    case GGO_GRAY2_BITMAP:  oss << "GGO_GRAY2_BITMAP"; break;
    case GGO_GRAY4_BITMAP:  oss << "GGO_GRAY4_BITMAP"; break;
    case GGO_GRAY8_BITMAP:  oss << "GGO_GRAY8_BITMAP"; break;
    default:                oss << "UNKNOWN_FORMAT(" << (fuFormat & 0xFF) << ")"; break;
    }

    // --- Option flags (may combine) ---
    if (fuFormat & GGO_GLYPH_INDEX)
        oss << " | GGO_GLYPH_INDEX";

    if (fuFormat & GGO_UNHINTED)
        oss << " | GGO_UNHINTED";

    return oss.str();
}


std::string GlyphMetricsToString(const GLYPHMETRICS* gm)
{
    if (!gm) return "NULL";

    std::ostringstream oss;
    oss << "GLYPHMETRICS { "
        << "gmBlackBoxX=" << gm->gmBlackBoxX << ", "
        << "gmBlackBoxY=" << gm->gmBlackBoxY << ", "
        << "gmptGlyphOrigin=("
        << gm->gmptGlyphOrigin.x << ", "
        << gm->gmptGlyphOrigin.y << "), "
        << "gmCellIncX=" << gm->gmCellIncX << ", "
        << "gmCellIncY=" << gm->gmCellIncY
        << " }";

    return oss.str();
}

static const unsigned char* sjis_next_char(const unsigned char* p) {
    if (!p || *p == '\0') return p; // Null or end of string

    unsigned char c = *p;

    if (SjisTunnelEncoding::IsSjisHighByte(c)) {
        // Ensure next byte exists before advancing
        if (*(p + 1) != '\0')
            return p + 2;
        else
            return p + 1; // Avoid reading past string end
    }

    // Otherwise, single-byte character (ASCII or half-width kana)
    return p + 1;
}

// PAL occasionally calls PalFontBegin with a pointer to a temporary render
// structure rather than a NUL-terminated text string.  Treating that pointer
// as text makes currentTextOffset walk into arbitrary memory and eventually
// causes PAL to receive a zero/invalid glyph.  Keep the check deliberately
// conservative: translated text, control tags and SJIS tunnel pairs all pass,
// while binary structures and isolated control bytes do not.
static bool LooksLikeSjisText(const unsigned char* text)
{
    if (text == nullptr)
        return false;

    __try
    {
        bool sawCharacter = false;
        for (int i = 0; i < 4096; )
        {
            unsigned char c = text[i];
            if (c == '\0')
                return sawCharacter;

            // Text may contain ordinary whitespace, but an isolated control
            // byte (for example 0x08 in a render structure) is not text.
            if (c < 0x20 && c != '\t' && c != '\r' && c != '\n')
                return false;

            if (SjisTunnelEncoding::IsSjisHighByte(c))
            {
                if (i == 4095 || text[i + 1] == '\0')
                    return false;
                // Tunnel pairs intentionally use low bytes below 0x40, so
                // only zero is invalid here.
                i += 2;
            }
            else
            {
                ++i;
            }

            sawCharacter = true;
        }
    }
    __except (EXCEPTION_EXECUTE_HANDLER)
    {
        return false;
    }

    return false;
}

// Advance currentTextOffset past all characters up to and including the next '>'.
static const unsigned char* SkipPastCloseBracket(const unsigned char* pos) {
    while (*pos != '>' && *pos != '\0') {
        int len = sjis_next_char(pos) - pos;
        currentTextOffset += len;
        pos += len;
    }
    if (*pos == '>') {
        int len = sjis_next_char(pos) - pos;
        currentTextOffset += len;
        pos += len;
    }
    return pos;
}

static UINT SJISCharToUnicode(const string& sjisStr, bool mapPipeToSpace) {

    wstring wstr = SjisTunnelEncoding::Decode(sjisStr);

    // An empty string is used for the look-ahead at the end of a line.  Keep
    // that distinct from a malformed non-empty SJIS sequence, which Decode()
    // maps to '?'.
    UINT ch = wstr.empty() ? 0 : (UINT)wstr[0];

    // Workarounds for characters that don't appear correctly if plumbed through via normal SJIS character codes.
    // This code is intended to reverse the replacements into the half-width katakana range in SoftpalScript.WritePatched().
    // Note that this code relies on /source-charset:utf-8 /execution-charset:.932
    if (sjisStr.size() == 1)
    {
        switch (sjisStr[0]) {
        case MAP_SJIS_1:
            ch = MAP_UNICODE_1; break;
        case MAP_SJIS_2:
            ch = MAP_UNICODE_2; break;
        case MAP_SJIS_3:
            ch = MAP_UNICODE_3; break;
        case MAP_SJIS_4:
            ch = MAP_UNICODE_4; break;
        case MAP_SJIS_5:
            ch = MAP_UNICODE_5; break;
        case MAP_SJIS_6:
            ch = MAP_UNICODE_6; break;
        case MAP_SJIS_7:
            ch = MAP_UNICODE_7; break;
        case MAP_SJIS_8:
            ch = MAP_UNICODE_8; break;
        }
    }

    if (mapPipeToSpace && ch == MAP_SPACE_CHARACTER) {
        ch = ' ';
    }

    return ch;
}

static int GetStringAdvance(HDC hdc, SCRIPT_CACHE* psc, const wchar_t* text, int count)
{
    HFONT hFont = (HFONT)GetCurrentObject(hdc, OBJ_FONT);
    StringAdvanceCacheKey key{ hFont, std::wstring(text, count) };
    auto it = stringAdvanceCache.find(key);
    if (it != stringAdvanceCache.end())
        return it->second;

    SCRIPT_ITEM items[4];
    int numItems = 0;
    if (FAILED(ScriptItemize(text, count, _countof(items), nullptr, nullptr, items, &numItems)))
        return 0;

    int runLen = (numItems >= 1) ? (count - items[0].iCharPos) : count;

    std::vector<WORD> glyphs(count * 3);
    std::vector<WORD> logClust(count);
    std::vector<SCRIPT_VISATTR> visAttr(glyphs.size());
    int numGlyphs = 0;

    HRESULT hr = ScriptShape(hdc, psc, text, count, (int)glyphs.size(),
        &items[0].a, glyphs.data(), logClust.data(),
        visAttr.data(), &numGlyphs);
    if (FAILED(hr) || numGlyphs <= 0) return 0;

    std::vector<int> advances(numGlyphs);
    std::vector<GOFFSET> offsets(numGlyphs);
    ABC abc = {};

    hr = ScriptPlace(hdc, psc, glyphs.data(), numGlyphs,
        visAttr.data(), &items[0].a,
        advances.data(), offsets.data(), &abc);
    if (FAILED(hr)) return 0;

    int total = 0;
    for (int i = 0; i < numGlyphs; ++i) total += advances[i];
    stringAdvanceCache[key] = total;
    return total;
}

static int GetKerningAdjustment(HDC hdc, SCRIPT_CACHE* psc, wchar_t c1, wchar_t c2) {
    // 1. Setup the pair string
    wchar_t pair[2] = { c1, c2 };

    proxy_log(LogCategory::TEXT, "GdiProportionalizer::GetKerningAdjustment A: c1: %lc, c2: %lc", c1, c2);

    int wPair = GetStringAdvance(hdc, psc, pair, 2);
    int w1 = GetStringAdvance(hdc, psc, &c1, 1);
    int w2 = GetStringAdvance(hdc, psc, &c2, 1);

    proxy_log(LogCategory::TEXT, "GdiProportionalizer::GetKerningAdjustment B: wPair: %d, w1: %d, w2: %d", wPair, w1, w2);

    return wPair - (w1 + w2);
}

// Helper: Check for control codes at current position and update font state flags
// Returns true if any font-affecting control code was found
bool GdiProportionalizer::ProcessControlCode(const unsigned char* pos)
{
    bool fontChanged = false;

    if (!strncmp((const char*)pos, "<i>", 3) && Italic != true) {
        Italic = true;
        fontChanged = true;
    }
    if (!strncmp((const char*)pos, "</i>", 4) && Italic != false) {
        Italic = false;
        fontChanged = true;
    }
    if (!strncmp((const char*)pos, "<b>", 3) && Bold != true) {
        Bold = true;
        fontChanged = true;
    }
    if (!strncmp((const char*)pos, "</b>", 4) && Bold != false) {
        Bold = false;
        fontChanged = true;
    }
    if (!strncmp((const char*)pos, "<monospace>", 11) && Monospace != true) {
        Monospace = true;
        fontChanged = true;
    }
    if (!strncmp((const char*)pos, "</monospace>", 12) && Monospace != false) {
        Monospace = false;
        fontChanged = true;
    }

    return fontChanged;
}

// Helper: Apply current font state to HDC
void GdiProportionalizer::ApplyFontState(HDC hdc)
{
    Font* pFont = CurrentFonts[hdc];
    if (pFont != nullptr)
    {
        if (Monospace && !MonospaceFontName.empty()) {
            pFont = FontManager.FetchFont(MonospaceFontName, pFont->GetHeight(), Bold, Italic, Underline);
        } else if (!CustomFontName.empty()) {
            pFont = FontManager.FetchFont(CustomFontName, pFont->GetHeight(), Bold, Italic, Underline);
        }
        OrigSelectObject(hdc, pFont->GetGdiHandle());
    }
}

static bool HasGlyph(HDC hdc, UINT ch)
{
    wchar_t wc = static_cast<wchar_t>(ch);
    WORD index = 0xFFFF;
    return GetGlyphIndicesW(hdc, &wc, 1, &index, GGI_MARK_NONEXISTING_GLYPHS) != GDI_ERROR
        && index != 0xFFFF;
}

// PAL calls GetGlyphOutline directly; it cannot rely on the fallback that
// Windows applies when it draws a whole string. Temporarily select a font
// that actually contains the CJK glyph, at PAL's original cell height.
static HGDIOBJ SelectFallbackGlyphFont(HDC hdc, UINT ch, FontManager& fonts, bool logSelection)
{
    HFONT current = static_cast<HFONT>(GetCurrentObject(hdc, OBJ_FONT));
    LOGFONTW info = {};
    if (!current || GetObjectW(current, sizeof(info), &info) != sizeof(info))
        return nullptr;
    auto orig = originalFontMap.find(current);
    if (orig != originalFontMap.end() && !RuntimeConfig::UseFontFaces())
        info.lfHeight = orig->second.height;

    // With configured font faces, try the other faces first and keep the
    // current em size so a fallback glyph is no larger than its neighbors.
    std::vector<std::wstring> faces = RuntimeConfig::FontFaces();
    for (const wchar_t* face : { L"Microsoft YaHei", L"SimSun", L"Noto Sans SC", L"MS Gothic", L"Segoe UI Symbol" })
        faces.push_back(face);
    info.lfCharSet = DEFAULT_CHARSET;
    for (const std::wstring& face : faces)
    {
        if (face.empty() || face.size() >= LF_FACESIZE || face == info.lfFaceName)
            continue;
        wcscpy_s(info.lfFaceName, face.c_str());
        HFONT font = fonts.FetchFont(info)->GetGdiHandle();
        HGDIOBJ previous = GdiProportionalizer::OrigSelectObject(hdc, font);
        if (!previous || previous == HGDI_ERROR)
            continue;
        if (HasGlyph(hdc, ch))
        {
            if (logSelection)
                proxy_log(LogCategory::TEXT, "GdiProportionalizer: fallback glyph U+%04x from %ls", ch, face.c_str());
            return previous;
        }
        GdiProportionalizer::OrigSelectObject(hdc, previous);
    }
    return nullptr;
}

static DWORD GetPalGlyphBitmap(HDC hdc, UINT& ch, GLYPHMETRICS* metrics, DWORD bufferSize, void* buffer, MAT2* matrix)
{
    // PAL first asks for the size and later divides it by the glyph height
    // supplied with the bitmap. Always use the same glyph in both calls.
    GLYPHMETRICS measured = {};
    DWORD size = GetGlyphOutlineW(hdc, ch, GGO_GRAY8_BITMAP, &measured, 0, nullptr, matrix);
    if (size == GDI_ERROR && ch != L'?')
    {
        proxy_log(LogCategory::TEXT, "GdiProportionalizer: GetGlyphOutlineW failed for U+%04x, retrying '?'", ch);
        ch = L'?';
        measured = {};
        size = GetGlyphOutlineW(hdc, ch, GGO_GRAY8_BITMAP, &measured, 0, nullptr, matrix);
    }

    bool useBlank = size == GDI_ERROR || !measured.gmBlackBoxX || !measured.gmBlackBoxY
        || size / measured.gmBlackBoxY < 4;
    if (useBlank)
    {
        // A blank glyph still needs one DWORD-aligned row for PAL's loops.
        const short advance = max(1, static_cast<int>(measured.gmCellIncX));
        measured = {};
        measured.gmBlackBoxX = 1;
        measured.gmBlackBoxY = 1;
        measured.gmCellIncX = advance;
        size = 4;
    }
    *metrics = measured;
    if (buffer)
    {
        if (bufferSize < size)
            return GDI_ERROR;
        GLYPHMETRICS drawn = {};
        if (useBlank || GetGlyphOutlineW(hdc, ch, GGO_GRAY8_BITMAP, &drawn, size, buffer, matrix) != size)
            memset(buffer, 0, size);
    }
    return size;
}

// KOISOKU1's PAL.dll puts a glyph's corner at
// (x + gmptGlyphOrigin.x, y + tmAscent - gmptGlyphOrigin.y) and draws the
// bitmap one pixel right of and below it, with a one-pixel outline around it
// (PAL.dll+0x8830). It clips the right and bottom edges but not negative
// coordinates, so a corner above row 0 or left of column 0 writes before the
// bitmap. Furigana and the name box are drawn at y = 0, which crashed at
// PAL.dll+0x88B2 once glyphs were raised by fontYTopPosDecrease.
static void PlacePalGlyph(HDC hdc, GLYPHMETRICS* gm)
{
    int raise = RuntimeConfig::FontYTopPosDecrease();
    if (!palDrawText.active)
    {
        gm->gmptGlyphOrigin.y += raise;
        return;
    }

    // Use one raise for the whole call so the glyphs keep a common baseline.
    raise = min(raise, max(0, palDrawText.y));
    LONG ascent = palTextAscent;
    if (!palTextAscentKnown)
    {
        TEXTMETRICW metrics = {};
        ascent = GetTextMetricsW(hdc, &metrics) ? metrics.tmAscent : 0;
    }

    LONG originY = gm->gmptGlyphOrigin.y + raise;
    LONG maxOriginY = palDrawText.y + ascent;
    LONG minOriginX = -palDrawText.x;
    if (originY > maxOriginY || gm->gmptGlyphOrigin.x < minOriginX)
    {
        proxy_log(LogCategory::TEXT, "GdiProportionalizer: keeping glyph inside PAL bitmap at (%d, %d): origin (%d, %d) -> (%d, %d)",
            palDrawText.x, palDrawText.y, gm->gmptGlyphOrigin.x, originY,
            max(gm->gmptGlyphOrigin.x, minOriginX), min(originY, maxOriginY));
    }
    gm->gmptGlyphOrigin.y = min(originY, maxOriginY);
    gm->gmptGlyphOrigin.x = max(gm->gmptGlyphOrigin.x, minOriginX);
}

DWORD GdiProportionalizer::GetGlyphOutlineAHook(HDC hdc, UINT uChar, UINT fuFormat, LPGLYPHMETRICS lpgm, DWORD cjBuffer, LPVOID pvBuffer, MAT2* lpmat2)
{
    if (!lpgm || (fuFormat & GGO_GLYPH_INDEX))
        return OrigGetGlyphOutlineA(hdc, uChar, fuFormat, lpgm, cjBuffer, pvBuffer, lpmat2);

    const bool palBitmap = fuFormat == GGO_GRAY8_BITMAP && IsPalCaller(_ReturnAddress());
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::GetGlyphOutlineAHook() ENTER: uChar=0x%x, fuFormat=0x%x", uChar, fuFormat);

    UINT originalChar = uChar;
    string sjisStr;
    while (uChar != 0)
    {
        sjisStr.insert(0, 1, (char)uChar);
        uChar >>= 8;
    }
    UINT ch = SJISCharToUnicode(sjisStr, false);
    if (palBitmap && (ch < 0x20 || ch == 0x7F || (ch == '?' && originalChar != '?')))
    {
        // PAL can ask for an isolated lead byte or a control character.
        // Neither is a usable glyph for its bitmap compositor.
        if (pvBuffer && originalChar != '\r' && originalChar != '\n')
            proxy_log(LogCategory::TEXT, "GdiProportionalizer: invalid SJIS/control glyph 0x%x, using '?'", originalChar);
        ch = '?';
    }

    // Process control codes at the very beginning of text (before first character is rendered)
    // For choice/save screens, use the sprite text captured by PALStateDetection hooks.
    // For normal dialogue, use PalFontBegin's a1 captured by PALStateDetection.
    const unsigned char* textString;
    if ((isChoice || isSaveScreen) && spriteText)
        textString = spriteText;
    else
        textString = fontBeginText;

    bool hasTextGrab = (textString != nullptr && LooksLikeSjisText(textString));
    if (textString != nullptr && !hasTextGrab)
    {
        proxy_log(LogCategory::TEXT, "GdiProportionalizer::GetGlyphOutlineAHook(): ignoring unverified text pointer 0x%p", textString);
        textString = nullptr;
        fontBeginText = nullptr;
        currentTextOffset = 0;
    }

    if (currentTextOffset == 0 && hasTextGrab) {
        const unsigned char* scanPos = textString;
        bool fontChanged = false;
        bool isSpriteText = (isChoice || isSaveScreen);

        // Dialogue: engine skips control codes entirely, so we skip them in offset.
        // Sprite: engine renders '<' via GDI then skips to '>'; we just detect
        // the first tag and defer the skip to after '<' is rendered.
        while (*scanPos == '<') {
            fontChanged |= ProcessControlCode(scanPos);
            if (isSpriteText) { spriteSkipToCloseBracket = true; break; }
            scanPos = SkipPastCloseBracket(scanPos);
        }

        if (fontChanged)
            ApplyFontState(hdc);
    }

    HGDIOBJ restoreFont = nullptr;
    if (palBitmap && (IsJapaneseCharacter(ch) || ch == MAP_UNICODE_7 || ch == MAP_UNICODE_8 || ch == 0x2661)
        && !HasGlyph(hdc, ch))
        restoreFont = SelectFallbackGlyphFont(hdc, ch, FontManager, pvBuffer != nullptr);

    DWORD ret = palBitmap ? GetPalGlyphBitmap(hdc, ch, lpgm, cjBuffer, pvBuffer, lpmat2)
        : GetGlyphOutlineW(hdc, ch, fuFormat, lpgm, cjBuffer, pvBuffer, lpmat2);
    if (ret == GDI_ERROR)
    {
        if (restoreFont)
            OrigSelectObject(hdc, restoreFont);
        return ret;
    }

    // Workaround to make '|' behave as if it were a space.
    // This code is intended to reverse the ' ' -> '|' replacement in SoftpalScript.WritePatched().
    // (We can't use space characters in TEXT.DAT because SoftPal hardcodes an advance distance for them.)
    if (ch == MAP_SPACE_CHARACTER) {
        ch = ' ';

        // Wipe all pixels from the bitmap GetGlyphOutlineW created
        // (This substitution needs to be after the GetGlyphOutlineW call to avoid a crash.)
        if (pvBuffer && cjBuffer >= ret) {
            memset(pvBuffer, 0, ret);
        }
    }

    // Calculate advance width using ABC widths (works without text grab)
    int kern = 0;

    if (hasTextGrab) {
        const unsigned char* currentChar = textString + currentTextOffset;
        int sjisCharLength = sjis_next_char(currentChar) - currentChar;

        // TODO: support skipping control codes here (for the rare situation where control code is between two characters with nonzero kerning relationship)
        const unsigned char* nextChar = currentChar + sjisCharLength;
        int sjisNextCharLength = sjis_next_char(nextChar) - nextChar;
        string nextCharStr(reinterpret_cast<const char*>(nextChar), sjisNextCharLength);
        UINT nextCharUnicode = SJISCharToUnicode(nextCharStr, true);

#if LEGACY_KERNING
        uint32_t kernKey = static_cast<uint32_t>(ch) | (static_cast<uint32_t>(nextCharUnicode) << 16);
        kern = kernAmounts[kernKey];
#else
        if (nextCharUnicode != 0)
        {
            SCRIPT_CACHE sc = NULL; // Must be initialized to NULL
            kern = GetKerningAdjustment(hdc, &sc, ch, nextCharUnicode);
            ScriptFreeCache(&sc);
        }
#endif
    }

    ABCFLOAT abc = {};
    if (!GetCharABCWidthsFloatW(hdc, ch, ch, &abc))
    {
        abc.abcfB = static_cast<float>(max(1, static_cast<int>(lpgm->gmCellIncX)));
    }
    if (restoreFont)
        OrigSelectObject(hdc, restoreFont);
    double advanceF = abc.abcfA + abc.abcfB + abc.abcfC + kern;
    int advOut = (int)floor(advanceF + 0.5);

    proxy_log(LogCategory::TEXT, "GdiProportionalizer::GetGlyphOutlineAHook() Unicode 0x%x, pvBuffer: %d, advOut: %d, hasTextGrab: %d, isChoice: %d, isSave: %d, a: %f, b: %f, c: %f, kern: %d",
        ch, pvBuffer != NULL, advOut, hasTextGrab ? 1 : 0, isChoice ? 1 : 0, isSaveScreen ? 1 : 0, abc.abcfA, abc.abcfB, abc.abcfC, kern);

    if (pvBuffer && hasTextGrab) {
        const unsigned char* currentChar = textString + currentTextOffset;
        int sjisCharLength = sjis_next_char(currentChar) - currentChar;

        bool fontChanged = false;
        currentTextOffset += sjisCharLength;
        currentChar += sjisCharLength;

        bool isSpriteText = (isChoice || isSaveScreen);

        // Sprite: finish skipping the tag body after engine rendered '<'
        if (isSpriteText && spriteSkipToCloseBracket) {
            spriteSkipToCloseBracket = false;
            currentChar = SkipPastCloseBracket(currentChar);
        }

        // Process control codes at current position.
        // Dialogue: skip entire <tag> (engine doesn't render them).
        // Sprite: just detect and defer skip until after engine renders '<'.
        while (*currentChar == '<') {
            proxy_log(LogCategory::TEXT, "GdiProportionalizer control code%s currentChar: %s",
                isSpriteText ? " (sprite)" : "", currentChar);
            fontChanged |= ProcessControlCode(currentChar);
            if (isSpriteText) { spriteSkipToCloseBracket = true; break; }
            currentChar = SkipPastCloseBracket(currentChar);
        }


        if (ch == MAP_UNICODE_7 || ch == MAP_UNICODE_8) {
            // Just finished rendering music note or heart - restore normal font
            fontChanged = true;
        }

        totalAdvOut += advOut;

        if (fontChanged) {
            proxy_log(LogCategory::TEXT, "GdiProportionalizer font properties changed: Bold: %d, Italic: %d, Underline: %d", Bold, Italic, Underline);
            Font* pFont = CurrentFonts[hdc];
            if (pFont != nullptr)
            {
                if (Monospace && !MonospaceFontName.empty()) {
                    pFont = FontManager.FetchFont(MonospaceFontName, pFont->GetHeight(), Bold, Italic, Underline);
                } else if (!CustomFontName.empty()) {
                    pFont = FontManager.FetchFont(CustomFontName, pFont->GetHeight(), Bold, Italic, Underline);
                }
                SelectObjectHook(hdc, pFont->GetGdiHandle());
            }
        }

        // Check if next character is music note - switch to a symbol font for that character.
        // A configured CJK font covers both symbols; the per-glyph fallback handles any that are missing.
        int nextSjisCharLength = sjis_next_char(currentChar) - currentChar;
        string nextSjisStr((const char*)currentChar, nextSjisCharLength);
        UINT nextCh = SJISCharToUnicode(nextSjisStr, false);
        if (!RuntimeConfig::UseFontFaces() && (nextCh == MAP_UNICODE_7 || nextCh == MAP_UNICODE_8)) {
            Font* pFont = CurrentFonts[hdc];
            if (pFont != nullptr) {
                Font* segoeUI = FontManager.FetchFont(L"Segoe UI Symbol", pFont->GetHeight(), false, false, false);
                OrigSelectObject(hdc, segoeUI->GetGdiHandle());
            }
        }
    }

    // SoftPal systematically adds 2 extra pixels of spacing after every character, beyond what the font specifies.
    // This is not very noticeable with Japanese characters, but it's extremely noticeable with a proportional Latin font.
    // Cancel out that behavior here. Reduce less aggressively on save/choice screens.
    int spacingReduction = 2; // dialogue default
    if (isChoice) {
        spacingReduction = 0;
    } else if (isSaveScreen) {
        spacingReduction = 1;
    }
    // KOISOKU1's PAL adds nothing between the glyphs it draws; it only adds
    // 2 px once to a measured string (PAL.dll+0x86CB). Keep the font advance
    // while drawing so furigana is spaced like the original.
    if (palDrawText.active)
        spacingReduction = 0;
    advOut = max(0, advOut - spacingReduction);

    if (lpgm != nullptr)
        lpgm->gmCellIncX = advOut;

#if ENLARGE_FONT
    // Text is too low in the textbox for enlarged fonts
    if (lpgm != nullptr && palBitmap)
        PlacePalGlyph(hdc, lpgm);
    else if (lpgm != nullptr)
        lpgm->gmptGlyphOrigin.y += RuntimeConfig::FontYTopPosDecrease();
#endif

    return ret;
}

LOGFONTA GdiProportionalizer::ConvertLogFontWToA(const LOGFONTW& logFontW)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::ConvertLogFontWToA()");

    LOGFONTA logFontA;
    logFontA.lfCharSet = logFontW.lfCharSet;
    logFontA.lfClipPrecision = logFontW.lfClipPrecision;
    logFontA.lfEscapement = logFontW.lfEscapement;
    strcpy_s(logFontA.lfFaceName, SjisTunnelEncoding::Encode(logFontW.lfFaceName).c_str());
    logFontA.lfHeight = logFontW.lfHeight;
    logFontA.lfItalic = logFontW.lfItalic;
    logFontA.lfOrientation = logFontW.lfOrientation;
    logFontA.lfOutPrecision = logFontW.lfOutPrecision;
    logFontA.lfPitchAndFamily = logFontW.lfPitchAndFamily;
    logFontA.lfQuality = logFontW.lfQuality;
    logFontA.lfStrikeOut = logFontW.lfStrikeOut;
    logFontA.lfUnderline = logFontW.lfUnderline;
    logFontA.lfWeight = logFontW.lfWeight;
    logFontA.lfWidth = logFontW.lfWidth;
    return logFontA;
}

LOGFONTW GdiProportionalizer::ConvertLogFontAToW(const LOGFONTA& logFontA)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::ConvertLogFontAToW()");

    LOGFONTW logFontW;
    logFontW.lfCharSet = logFontA.lfCharSet;
    logFontW.lfClipPrecision = logFontA.lfClipPrecision;
    logFontW.lfEscapement = logFontA.lfEscapement;
    wcscpy_s(logFontW.lfFaceName, SjisTunnelEncoding::Decode(logFontA.lfFaceName).c_str());
    logFontW.lfHeight = logFontA.lfHeight;
    logFontW.lfItalic = logFontA.lfItalic;
    logFontW.lfOrientation = logFontA.lfOrientation;
    logFontW.lfOutPrecision = logFontA.lfOutPrecision;
    logFontW.lfPitchAndFamily = logFontA.lfPitchAndFamily;
    logFontW.lfQuality = logFontA.lfQuality;
    logFontW.lfStrikeOut = logFontA.lfStrikeOut;
    logFontW.lfUnderline = logFontA.lfUnderline;
    logFontW.lfWeight = logFontA.lfWeight;
    logFontW.lfWidth = logFontA.lfWidth;
    return logFontW;
}

TEXTMETRICA GdiProportionalizer::ConvertTextMetricWToA(const TEXTMETRICW& textMetricW)
{
    proxy_log(LogCategory::TEXT, "GdiProportionalizer::ConvertTextMetricWToA()");

    TEXTMETRICA textMetricA;
    textMetricA.tmAscent = textMetricW.tmAscent;
    textMetricA.tmAveCharWidth = textMetricW.tmAveCharWidth;
    textMetricA.tmBreakChar = textMetricW.tmBreakChar < 0x100 ? (BYTE)textMetricW.tmBreakChar : '?';
    textMetricA.tmCharSet = textMetricW.tmCharSet;
    textMetricA.tmDefaultChar = textMetricW.tmDefaultChar < 0x100 ? (BYTE)textMetricW.tmDefaultChar : '?';
    textMetricA.tmDescent = textMetricW.tmDescent;
    textMetricA.tmDigitizedAspectX = textMetricW.tmDigitizedAspectX;
    textMetricA.tmDigitizedAspectY = textMetricW.tmDigitizedAspectY;
    textMetricA.tmExternalLeading = textMetricW.tmExternalLeading;
    textMetricA.tmFirstChar = (BYTE)min(textMetricW.tmFirstChar, 0xFF);
    textMetricA.tmHeight = textMetricW.tmHeight;
    textMetricA.tmInternalLeading = textMetricW.tmInternalLeading;
    textMetricA.tmItalic = textMetricW.tmItalic;
    textMetricA.tmLastChar = (BYTE)min(textMetricW.tmLastChar, 0xFF);
    textMetricA.tmMaxCharWidth = textMetricW.tmMaxCharWidth;
    textMetricA.tmOverhang = textMetricW.tmOverhang;
    textMetricA.tmPitchAndFamily = textMetricW.tmPitchAndFamily;
    textMetricA.tmStruckOut = textMetricW.tmStruckOut;
    textMetricA.tmUnderlined = textMetricW.tmUnderlined;
    textMetricA.tmWeight = textMetricW.tmWeight;
    return textMetricA;
}
