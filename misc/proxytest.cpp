// Test harness for the VNTextProxy QLIE fixes.
//
// Mimics what the Delphi/QLIE game does with tunneled SJIS text and checks the result:
//   1. ExtTextOutA (TCanvas.TextOut) renders the same pixels as ExtTextOutW with the real text
//   2. DrawTextA (TLabel) renders the same pixels as DrawTextW
//   3. A Delphi-style superclassed BUTTON (messages forwarded with CallWindowProcA) stores the decoded text
//   4. SetWindowTextA on a Unicode window stores the decoded text
// It imports winmm.dll so that the proxy DLL in the same folder gets loaded.

#include <windows.h>
#include <gdiplus.h>
#include <algorithm>
#include <cstdio>
#include <fstream>
#include <string>
#include <vector>

#pragma comment(lib, "winmm.lib")
#pragma comment(lib, "gdiplus.lib")
#pragma comment(linker, "\"/manifestdependency:type='win32' name='Microsoft.Windows.Common-Controls' version='6.0.0.0' processorArchitecture='x86' publicKeyToken='6595b64144ccf1df' language='*'\"")

using namespace std;

struct TestCase
{
    string Sjis;
    wstring Expected;
};

static vector<TestCase> Cases;
static WNDPROC DelphiDefButtonProc;
static FILE* Log;
static int Failures;

static void Report(const char* name, bool ok, const char* detail = "")
{
    fprintf(Log, "%-48s %s %s\n", name, ok ? "PASS" : "FAIL", detail);
    if (!ok)
        Failures++;
}

static string FromHex(const string& hex)
{
    string result;
    for (size_t i = 0; i + 1 < hex.size(); i += 2)
        result += (char)strtol(hex.substr(i, 2).c_str(), nullptr, 16);
    return result;
}

static wstring Folder()
{
    wchar_t path[MAX_PATH];
    GetModuleFileNameW(nullptr, path, MAX_PATH);
    *wcsrchr(path, L'\\') = L'\0';
    return path;
}

static void LoadCases()
{
    ifstream file(Folder() + L"\\cases.txt");
    string sjisHex, utf16Hex;
    while (getline(file, sjisHex) && getline(file, utf16Hex))
    {
        string utf16 = FromHex(utf16Hex);
        Cases.push_back({ FromHex(sjisHex), wstring((const wchar_t*)utf16.data(), utf16.size() / 2) });
    }
}

struct Canvas
{
    HDC Dc{};
    HBITMAP Bitmap{};
    DWORD* Pixels{};
    int Width{}, Height{};

    Canvas(int width, int height) : Width(width), Height(height)
    {
        BITMAPINFO info{};
        info.bmiHeader.biSize = sizeof(info.bmiHeader);
        info.bmiHeader.biWidth = width;
        info.bmiHeader.biHeight = -height;
        info.bmiHeader.biPlanes = 1;
        info.bmiHeader.biBitCount = 32;
        Dc = CreateCompatibleDC(nullptr);
        Bitmap = CreateDIBSection(Dc, &info, DIB_RGB_COLORS, (void**)&Pixels, nullptr, 0);
        SelectObject(Dc, Bitmap);
        Clear();
    }

    ~Canvas()
    {
        DeleteDC(Dc);
        DeleteObject(Bitmap);
    }

    void Clear()
    {
        for (int i = 0; i < Width * Height; i++)
            Pixels[i] = 0xFFFFFF;
    }

    int Diff(const Canvas& other) const
    {
        int diff = 0;
        for (int i = 0; i < Width * Height; i++)
            diff += Pixels[i] != other.Pixels[i];
        return diff;
    }

    int Ink() const
    {
        int ink = 0;
        for (int i = 0; i < Width * Height; i++)
            ink += (Pixels[i] & 0xFFFFFF) != 0xFFFFFF;
        return ink;
    }
};

static HFONT CreateGameFont(int height)
{
    // Same kind of font QLIE creates for its glyph renderer: SHIFTJIS_CHARSET, SJIS face name
    LOGFONTA font{};
    font.lfHeight = height;
    font.lfCharSet = SHIFTJIS_CHARSET;
    font.lfQuality = NONANTIALIASED_QUALITY;
    strcpy_s(font.lfFaceName, "\x82\x6C\x82\x72 \x83\x53\x83\x56\x83\x62\x83\x4E");   // ＭＳ ゴシック
    return CreateFontIndirectA(&font);
}

static void TestExtTextOut(HFONT font)
{
    for (size_t i = 0; i < Cases.size(); i++)
    {
        const TestCase& test = Cases[i];
        Canvas a(1600, 48), w(1600, 48);
        SelectObject(a.Dc, font);
        SelectObject(w.Dc, font);
        SetBkMode(a.Dc, TRANSPARENT);
        SetBkMode(w.Dc, TRANSPARENT);

        ExtTextOutA(a.Dc, 0, 0, 0, nullptr, test.Sjis.data(), test.Sjis.size(), nullptr);
        ExtTextOutW(w.Dc, 0, 0, 0, nullptr, test.Expected.data(), test.Expected.size(), nullptr);
        char detail[64];
        sprintf_s(detail, "(%d differing pixels, ink %d)", a.Diff(w), w.Ink());
        char name[64];
        sprintf_s(name, "ExtTextOutA case %d", (int)i);
        Report(name, a.Diff(w) == 0 && w.Ink() > 0, detail);

        // With an explicit spacing array: one entry per byte for A, one per character for W
        vector<INT> dxW, dxA;
        for (size_t c = 0, b = 0; c < test.Expected.size(); c++)
        {
            int width = 34 + (int)(c % 3);
            dxW.push_back(width);
            BYTE lead = (BYTE)test.Sjis[b];
            bool dbcs = (lead >= 0x81 && lead < 0xA0) || (lead >= 0xE0 && lead < 0xFD);
            dxA.push_back(dbcs ? width - 5 : width);
            if (dbcs)
                dxA.push_back(5);
            b += dbcs ? 2 : 1;
        }
        a.Clear();
        w.Clear();
        ExtTextOutA(a.Dc, 0, 0, 0, nullptr, test.Sjis.data(), test.Sjis.size(), dxA.data());
        ExtTextOutW(w.Dc, 0, 0, 0, nullptr, test.Expected.data(), test.Expected.size(), dxW.data());
        sprintf_s(detail, "(%d differing pixels)", a.Diff(w));
        sprintf_s(name, "ExtTextOutA+lpDx case %d", (int)i);
        Report(name, a.Diff(w) == 0, detail);
    }
}

static void TestDrawText(HFONT font)
{
    for (size_t i = 0; i < Cases.size(); i++)
    {
        const TestCase& test = Cases[i];
        Canvas a(1600, 48), w(1600, 48);
        SelectObject(a.Dc, font);
        SelectObject(w.Dc, font);
        SetBkMode(a.Dc, TRANSPARENT);
        SetBkMode(w.Dc, TRANSPARENT);

        RECT rectA{ 0, 0, 1600, 48 }, rectW{ 0, 0, 1600, 48 };
        DrawTextA(a.Dc, test.Sjis.c_str(), -1, &rectA, DT_NOPREFIX | DT_SINGLELINE);
        DrawTextW(w.Dc, test.Expected.c_str(), -1, &rectW, DT_NOPREFIX | DT_SINGLELINE);

        RECT calcA{ 0, 0, 0, 0 }, calcW{ 0, 0, 0, 0 };
        DrawTextA(a.Dc, test.Sjis.c_str(), test.Sjis.size(), &calcA, DT_NOPREFIX | DT_SINGLELINE | DT_CALCRECT);
        DrawTextW(w.Dc, test.Expected.c_str(), test.Expected.size(), &calcW, DT_NOPREFIX | DT_SINGLELINE | DT_CALCRECT);

        char detail[96];
        sprintf_s(detail, "(%d differing pixels, calc width %d vs %d)", a.Diff(w), calcA.right, calcW.right);
        char name[64];
        sprintf_s(name, "DrawTextA case %d", (int)i);
        Report(name, a.Diff(w) == 0 && w.Ink() > 0 && calcA.right == calcW.right, detail);
    }
}

// Delphi's TWinControl.DefaultHandler: forward everything to the superclassed control with CallWindowProcA
static LRESULT CALLBACK DelphiButtonProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam)
{
    return CallWindowProcA(DelphiDefButtonProc, hwnd, msg, wParam, lParam);
}

static HWND MainWindow;
static HWND DelphiButton;
static HFONT UiFont;

static LRESULT CALLBACK MainProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam)
{
    if (msg == WM_PAINT)
    {
        PAINTSTRUCT paint;
        HDC dc = BeginPaint(hwnd, &paint);
        SelectObject(dc, UiFont);
        SetBkMode(dc, TRANSPARENT);
        RECT rect{ 10, 10, 780, 40 };
        DrawTextA(dc, Cases[0].Sjis.c_str(), -1, &rect, DT_NOPREFIX | DT_SINGLELINE);
        ExtTextOutA(dc, 10, 44, 0, nullptr, Cases[0].Sjis.data(), Cases[0].Sjis.size(), nullptr);
        EndPaint(hwnd, &paint);
        return 0;
    }
    return DefWindowProcA(hwnd, msg, wParam, lParam);
}

static void TestDelphiButton()
{
    WNDCLASSA buttonClass{};
    if (!GetClassInfoA(GetModuleHandle(nullptr), "BUTTON", &buttonClass))
        GetClassInfoA(nullptr, "BUTTON", &buttonClass);
    DelphiDefButtonProc = buttonClass.lpfnWndProc;
    buttonClass.lpfnWndProc = DelphiButtonProc;
    buttonClass.hInstance = GetModuleHandle(nullptr);
    buttonClass.lpszClassName = "TButton";
    RegisterClassA(&buttonClass);

    WNDCLASSA mainClass{};
    mainClass.lpfnWndProc = MainProc;
    mainClass.hInstance = GetModuleHandle(nullptr);
    mainClass.hbrBackground = (HBRUSH)(COLOR_BTNFACE + 1);
    mainClass.lpszClassName = "TProxyTestForm";
    RegisterClassA(&mainClass);

    MainWindow = CreateWindowExA(0, "TProxyTestForm", "proxy test", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
        100, 100, 820, 200, nullptr, nullptr, GetModuleHandle(nullptr), nullptr);

    DelphiButton = CreateWindowExA(0, "TButton", Cases[1].Sjis.c_str(), WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON,
        10, 90, 240, 40, MainWindow, nullptr, GetModuleHandle(nullptr), nullptr);
    SendMessageA(DelphiButton, WM_SETFONT, (WPARAM)UiFont, TRUE);

    wchar_t text[256];
    InternalGetWindowText(DelphiButton, text, 256);
    Report("TButton caption from CreateWindowExA", Cases[1].Expected == text);

    GetWindowTextW(DelphiButton, text, 256);
    Report("TButton caption via GetWindowTextW", Cases[1].Expected == text);

    // TControl.SetText -> Perform(WM_SETTEXT) -> DefaultHandler -> CallWindowProcA
    HWND second = CreateWindowExA(0, "TButton", "Cancel", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON,
        270, 90, 240, 40, MainWindow, nullptr, GetModuleHandle(nullptr), nullptr);
    SendMessageA(second, WM_SETFONT, (WPARAM)UiFont, TRUE);
    SendMessageA(second, WM_SETTEXT, 0, (LPARAM)Cases[2].Sjis.c_str());
    InternalGetWindowText(second, text, 256);
    Report("TButton caption from WM_SETTEXT (tunneled)", Cases[2].Expected == text);

    HWND unicodeButton = CreateWindowExW(0, L"BUTTON", L"", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON,
        530, 90, 240, 40, MainWindow, nullptr, GetModuleHandle(nullptr), nullptr);
    SendMessageW(unicodeButton, WM_SETFONT, (WPARAM)UiFont, TRUE);
    SetWindowTextA(unicodeButton, Cases[2].Sjis.c_str());
    InternalGetWindowText(unicodeButton, text, 256);
    Report("SetWindowTextA on Unicode window", Cases[2].Expected == text);

    SetWindowTextA(MainWindow, Cases[1].Sjis.c_str());
    InternalGetWindowText(MainWindow, text, 256);
    Report("Form caption (DefWindowProcA)", Cases[1].Expected == text);
}

static void SaveScreenshot()
{
    DWORD end = GetTickCount() + 800;
    MSG msg;
    while (GetTickCount() < end)
    {
        while (PeekMessageA(&msg, nullptr, 0, 0, PM_REMOVE))
        {
            TranslateMessage(&msg);
            DispatchMessageA(&msg);
        }
        Sleep(10);
    }

    RECT rect;
    GetWindowRect(MainWindow, &rect);
    int width = rect.right - rect.left, height = rect.bottom - rect.top;
    HDC screen = GetDC(nullptr);
    HDC dc = CreateCompatibleDC(screen);
    HBITMAP bitmap = CreateCompatibleBitmap(screen, width, height);
    SelectObject(dc, bitmap);
    PrintWindow(MainWindow, dc, 2 /* PW_RENDERFULLCONTENT */);

    Gdiplus::GdiplusStartupInput input;
    ULONG_PTR token;
    Gdiplus::GdiplusStartup(&token, &input, nullptr);
    {
        Gdiplus::Bitmap image(bitmap, nullptr);
        CLSID png;
        CLSIDFromString(L"{557CF406-1A04-11D3-9A73-0000F81EF32E}", &png);
        image.Save((Folder() + L"\\screenshot.png").c_str(), &png, nullptr);
    }
    Gdiplus::GdiplusShutdown(token);

    DeleteObject(bitmap);
    DeleteDC(dc);
    ReleaseDC(nullptr, screen);
}

static int CALLBACK GameFontListProc(const LOGFONTA* pFont, const TEXTMETRICA*, DWORD, LPARAM lParam)
{
    // Same filter as QLIE's "system_fix" list: SJIS charset, fixed pitch, no vertical fonts; name from elfFullName
    const ENUMLOGFONTEXA* pFontEx = (const ENUMLOGFONTEXA*)pFont;
    if (pFont->lfCharSet == SHIFTJIS_CHARSET && (pFont->lfPitchAndFamily & 1) && pFontEx->elfFullName[0] != '@')
        ((vector<string>*)lParam)->push_back((const char*)pFontEx->elfFullName);
    return 1;
}

static void TestFonts()
{
    vector<string> fonts;
    LOGFONTA filter{};
    filter.lfCharSet = SHIFTJIS_CHARSET;
    HDC dc = GetDC(nullptr);
    EnumFontFamiliesExA(dc, &filter, GameFontListProc, (LPARAM)&fonts, 0);

    string list;
    for (const string& font : fonts)
        list += font + "|";
    fprintf(Log, "font list (%d): %s\n", (int)fonts.size(), list.c_str());

    bool hasSimHei = find(fonts.begin(), fonts.end(), "SimHei") != fonts.end();
    bool hasGothic = find(fonts.begin(), fonts.end(), "MS Gothic") != fonts.end() ||
        find(fonts.begin(), fonts.end(), "\x82\x6C\x82\x72 \x83\x53\x83\x56\x83\x62\x83\x4E") != fonts.end();
    bool hasRaster = find(fonts.begin(), fonts.end(), "Fixedsys") != fonts.end();
    Report("Font list contains SimHei", hasSimHei);
    Report("Font list still contains MS Gothic", hasGothic);
    Report("Font list has no injected raster fonts", !hasRaster);

    // The engine creates every font with SHIFTJIS_CHARSET
    LOGFONTA font{};
    font.lfHeight = 32;
    font.lfCharSet = SHIFTJIS_CHARSET;
    strcpy_s(font.lfFaceName, "SimHei");
    HFONT simHei = CreateFontIndirectA(&font);
    SelectObject(dc, simHei);
    wchar_t face[LF_FACESIZE];
    GetTextFaceW(dc, LF_FACESIZE, face);
    char detail[128];
    WideCharToMultiByte(CP_UTF8, 0, face, -1, detail, sizeof(detail), nullptr, nullptr);
    Report("CreateFontIndirectA(SimHei, SHIFTJIS) selects SimHei", wcscmp(face, L"SimHei") == 0 || wcscmp(face, L"\u9ED1\u4F53") == 0, detail);

    strcpy_s(font.lfFaceName, "\x82\x6C\x82\x72 \x83\x53\x83\x56\x83\x62\x83\x4E");
    HFONT gothic = CreateFontIndirectA(&font);
    SelectObject(dc, gothic);
    GetTextFaceW(dc, LF_FACESIZE, face);
    WideCharToMultiByte(CP_UTF8, 0, face, -1, detail, sizeof(detail), nullptr, nullptr);
    Report("CreateFontIndirectA(MS Gothic, SHIFTJIS) selects MS Gothic", wcscmp(face, L"MS Gothic") == 0 || wcscmp(face, L"\uFF2D\uFF33 \u30B4\u30B7\u30C3\u30AF") == 0, detail);

    // Tunneled text rendered with SimHei must match direct Unicode rendering with SimHei
    LOGFONTW reference{};
    reference.lfHeight = 32;
    reference.lfCharSet = DEFAULT_CHARSET;
    wcscpy_s(reference.lfFaceName, L"SimHei");
    HFONT referenceFont = CreateFontIndirectW(&reference);
    Canvas a(1600, 48), w(1600, 48);
    SelectObject(a.Dc, simHei);
    SelectObject(w.Dc, referenceFont);
    SetBkMode(a.Dc, TRANSPARENT);
    SetBkMode(w.Dc, TRANSPARENT);
    ExtTextOutA(a.Dc, 0, 0, 0, nullptr, Cases[0].Sjis.data(), Cases[0].Sjis.size(), nullptr);
    ExtTextOutW(w.Dc, 0, 0, 0, nullptr, Cases[0].Expected.data(), Cases[0].Expected.size(), nullptr);
    sprintf_s(detail, "(%d differing pixels)", a.Diff(w));
    Report("Tunneled text in SimHei", a.Diff(w) == 0 && w.Ink() > 0, detail);

    ReleaseDC(nullptr, dc);
}

// QLIE's script line rewriter appends "\r\n" to every line and removes it again with Delphi's AnsiReplaceText(),
// i.e. StringReplace() with rfReplaceAll and rfIgnoreCase. That searches an AnsiUpperCase() (CharUpperBuffA) copy
// of the line and cuts the original line at the offsets found in the copy.
static string DelphiAnsiUpperCase(const string& text)
{
    string result = text;
    if (!result.empty())
        CharUpperBuffA(&result[0], result.size());
    return result;
}

static string DelphiReplaceTextAll(const string& text, const string& from, const string& to)
{
    string searchStr = DelphiAnsiUpperCase(text);
    string pattern = DelphiAnsiUpperCase(from);
    string newStr = text;
    string result;
    while (!searchStr.empty())
    {
        size_t offset = searchStr.find(pattern);
        if (offset == string::npos)
        {
            result += newStr;
            break;
        }
        result += newStr.substr(0, min(offset, newStr.size())) + to;
        newStr = newStr.substr(min(newStr.size(), offset + from.size()));
        searchStr = searchStr.substr(offset + pattern.size());
    }
    return result;
}

static string DelphiTrim(const string& text)
{
    size_t start = 0, end = text.size();
    while (start < end && (BYTE)text[start] <= ' ')
        start++;
    while (end > start && (BYTE)text[end - 1] <= ' ')
        end--;
    return text.substr(start, end - start);
}

static vector<string> TunnelChars(const string& text)
{
    vector<string> result;
    for (size_t i = 0; i + 1 < text.size(); i++)
    {
        BYTE c = text[i];
        if ((c >= 0x81 && c < 0xA0) || (c >= 0xE0 && c < 0xFD))
        {
            if ((BYTE)text[i + 1] < 0x40)
                result.push_back(text.substr(i, 2));
            i++;
        }
    }
    return result;
}

static void TestLineRewriter()
{
    bool lowBytesOk = true;
    for (size_t i = 0; i < Cases.size(); i++)
    {
        const string& line = Cases[i].Sjis;
        string rewritten = DelphiReplaceTextAll(line + "\r\n", "\r\n", "");
        char name[64], detail[64];
        sprintf_s(name, "Line rewriter keeps case %d", (int)i);
        sprintf_s(detail, "(%d -> %d bytes)", (int)line.size(), (int)rewritten.size());
        Report(name, rewritten == line, detail);

        sprintf_s(name, "Trim() keeps case %d", (int)i);
        Report(name, DelphiTrim(line) == line);

        for (const string& tunnelChar : TunnelChars(line))
            lowBytesOk &= (BYTE)tunnelChar[1] > ' ' && tunnelChar[1] != ',';
    }
    Report("Tunnel codes avoid low bytes <= 0x20 and ','", lowBytesOk);

    // Case conversion like on a Japanese system: ASCII and fullwidth letters change, tunneled characters don't
    string mixed = string("Abc\x82\x60\x82\x81") + Cases[0].Sjis;
    string lower = mixed;
    DWORD length = CharLowerBuffA(&lower[0], lower.size());
    Report("CharLowerBuffA (SJIS + tunneled)", lower == string("abc\x82\x81\x82\x81") + Cases[0].Sjis && length == mixed.size());
    string upper = mixed;
    CharUpperBuffA(&upper[0], upper.size());
    Report("CharUpperBuffA (SJIS + tunneled)", upper == string("ABC\x82\x60\x82\x60") + Cases[0].Sjis);
    Report("CharUpperA (single character)", (DWORD_PTR)CharUpperA((LPSTR)(DWORD_PTR)'q') == 'Q');

    // The system code page turns every tunneled character into '?', so different ones would compare as equal
    vector<string> tunnelChars = TunnelChars(Cases[0].Sjis);
    bool different = tunnelChars.size() >= 2 && tunnelChars[0] != tunnelChars[1] &&
        CompareStringA(LOCALE_USER_DEFAULT, 0, tunnelChars[0].c_str(), -1, tunnelChars[1].c_str(), -1) != CSTR_EQUAL;
    Report("CompareStringA (different tunneled chars)", different);
    Report("CompareStringA (same tunneled text)", CompareStringA(LOCALE_USER_DEFAULT, NORM_IGNORECASE, Cases[0].Sjis.c_str(), Cases[0].Sjis.size(), Cases[0].Sjis.c_str(), -1) == CSTR_EQUAL);
}

int main()
{
    timeGetTime();
    _wfopen_s(&Log, (Folder() + L"\\result.txt").c_str(), L"w");
    LoadCases();
    fprintf(Log, "cases: %d, proxy loaded: %s\n", (int)Cases.size(),
        GetModuleHandleW((Folder() + L"\\winmm.dll").c_str()) != nullptr ? "yes" : "no");

    HFONT font = CreateGameFont(32);
    UiFont = CreateGameFont(22);
    TestExtTextOut(font);
    TestDrawText(font);
    TestLineRewriter();
    TestFonts();
    TestDelphiButton();
    SaveScreenshot();

    fprintf(Log, "failures: %d\n", Failures);
    fclose(Log);
    DestroyWindow(MainWindow);
    return Failures;
}
