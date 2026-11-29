#include "pch.h"

using namespace std;

Font::Font(const LOGFONTW& info)
{
    _dc = CreateCompatibleDC(GetDC(nullptr));
    _info = info;
    _gdiHandle = CreateFontIndirectW(&info);
    _pDWriteTextFormat = nullptr;

    GdiProportionalizer::OrigSelectObject(_dc, _gdiHandle);

    DWORD numKernings = GetKerningPairsW(_dc, 0, nullptr);
    vector<KERNINGPAIR> kernings(numKernings);
    GetKerningPairsW(_dc, numKernings, kernings.data());

    for (auto& kerning : kernings)
    {
        DWORD kerningKey = kerning.wFirst | (kerning.wSecond << 16);
        _kernAmounts[kerningKey] = kerning.iKernAmount;
    }
}

Font::~Font()
{
    if (_pDWriteTextFormat != nullptr)
    {
        _pDWriteTextFormat->Release();
        _pDWriteTextFormat = nullptr;
    }

    GdiProportionalizer::OrigDeleteObject(_gdiHandle);
    _gdiHandle = nullptr;

    DeleteDC(_dc);
    _dc = nullptr;
}

const LOGFONTW* Font::GetInfo() const
{
    return &_info;
}

wstring Font::GetFaceName() const
{
    return _info.lfFaceName;
}

int Font::GetHeight() const
{
    return _info.lfHeight;
}

bool Font::IsBold() const
{
    return _info.lfWeight >= FW_BOLD;
}

bool Font::IsItalic() const
{
    return _info.lfItalic;
}

bool Font::IsUnderline() const
{
    return _info.lfUnderline;
}

HFONT Font::GetGdiHandle() const
{
    return _gdiHandle;
}

IDWriteTextFormat* Font::GetDWriteTextFormat()
{
    if (_pDWriteTextFormat == nullptr)
    {
        IDWriteFactory* pDWriteFactory;
        DWriteCreateFactory(DWRITE_FACTORY_TYPE_ISOLATED, __uuidof(IDWriteFactory), (IUnknown**)&pDWriteFactory);

        pDWriteFactory->CreateTextFormat(
            _info.lfFaceName,
            nullptr,
            (DWRITE_FONT_WEIGHT)_info.lfWeight,
            _info.lfItalic ? DWRITE_FONT_STYLE_ITALIC : DWRITE_FONT_STYLE_NORMAL,
            DWRITE_FONT_STRETCH_NORMAL,
            _info.lfHeight,
            L"",
            &_pDWriteTextFormat
        );

        pDWriteFactory->Release();
    }
    return _pDWriteTextFormat;
}

int Font::GetKernAmount(wchar_t first, wchar_t second) const
{
    DWORD kerningKey = first | (second << 16);
    auto kerningIt = _kernAmounts.find(kerningKey);
    return kerningIt != _kernAmounts.end() ? kerningIt->second : 0;
}

int Font::MeasureCharWidth(wchar_t c)
{
    ABCFLOAT abc;
    GetCharABCWidthsFloatW(_dc, c, c, &abc);
    return static_cast<int>(abc.abcfA + abc.abcfB + abc.abcfC);
}

int Font::MeasureStringWidth(const wstring& str)
{
    int width = 0;
    for (wchar_t c : str)
    {
        if (c == L'\0')
            return width;

        width += MeasureCharWidth(c);
    }
    return width;
}

static int ReadFontUInt16(HDC dc, DWORD table, DWORD offset)
{
    BYTE value[2];
    if (GetFontData(dc, table, offset, value, sizeof(value)) != sizeof(value))
        return -1;
    return (value[0] << 8) | value[1];
}

int Font::GetEmBoxAscent()
{
    if (_emBoxAscent > 0)
        return _emBoxAscent;

    constexpr DWORD os2Table = 'O' | ('S' << 8) | ('/' << 16) | ('2' << 24);
    constexpr DWORD headTable = 'h' | ('e' << 8) | ('a' << 16) | ('d' << 24);
    int typoAscender = ReadFontUInt16(_dc, os2Table, 68);
    int unitsPerEm = ReadFontUInt16(_dc, headTable, 18);
    if (typoAscender <= 0 || typoAscender >= 0x8000 || unitsPerEm <= 0)
    {
        // Source Han Sans puts its em box at 880/-120 of 1000 units.
        typoAscender = 880;
        unitsPerEm = 1000;
    }

    int em = abs(_info.lfHeight);
    _emBoxAscent = (em * typoAscender + unitsPerEm - 1) / unitsPerEm;
    _emBoxAscent = max(1, min(em, _emBoxAscent));
    return _emBoxAscent;
}

