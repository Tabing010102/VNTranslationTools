#include "pch.h"
#include "SharedConstants.h"
#include "Util/Logger.h"
#include <sstream>

using namespace std;

void Proportionalizer::Init()
{
    if (RuntimeConfig::UseFontFaces())
    {
        LoadFontFiles();
        LastFontName = CustomFontName = MonospaceFontName = FindFontFace();
        LogFontFileInUse(CustomFontName);
        return;
    }

    LastFontName = CustomFontName = LoadCustomFont();
    MonospaceFontName = LoadMonospaceFont();
}

int Proportionalizer::MeasureStringWidth(const wstring& str, int fontSize)
{
    Font* pFont = FontManager.FetchFont(LastFontName, fontSize, false, false, false);
    return pFont->MeasureStringWidth(str);
}

bool Proportionalizer::AdaptRenderArgs(const wchar_t* pText, int length, int fontSize, int& x, int& y)
{
    static int startX = 0;
    static int lastMonospaceX = 0;
    static int lastMonospaceY = 0;
    static int lastProportionalX = 0;
    static wchar_t lastChar = L'\0';
    static int nextProportionalX = 0;

    if (length != 1)
        return true;

    wchar_t currentChar = pText[0];
    if (HandleFormattingCode(currentChar))
        return false;

    Font* pFont = FontManager.FetchFont(LastFontName, fontSize, Bold, Italic, Underline);

    if (x == 0 || x < lastMonospaceX - 4 || abs(y - lastMonospaceY) > 4)
    {
        // To the left of previously rendered text or different Y -> reset
        startX = x;
        lastMonospaceX = x;
        lastMonospaceY = y;
        lastProportionalX = x;

        lastChar = currentChar;
        nextProportionalX = x + pFont->MeasureCharWidth(currentChar);
    }
    else if (x <= lastMonospaceX + 4)
    {
        // Close to previously rendered text (e.g. shadow) -> calculate offset
        int offset = x - lastMonospaceX;
        x = lastProportionalX + offset;
    }
    else
    {
        // Far to the right of previously rendered text -> next char
        lastMonospaceX = x;

        x = nextProportionalX + pFont->GetKernAmount(lastChar, currentChar);
        lastProportionalX = x;
        lastChar = currentChar;
        nextProportionalX = x + pFont->MeasureCharWidth(currentChar);
    }

    LastLineEnd = nextProportionalX;
    return true;
}

bool Proportionalizer::HandleFormattingCode(wchar_t c)
{
    switch (c)
    {
    case L'龠':
        Bold = !Bold;
        return true;

    case L'籥':
        Italic = !Italic;
        return true;

    case L'鑰':
        Underline = !Underline;
        return true;
    }

    return false;
}

wstring Proportionalizer::LoadCustomFont()
{
    wstring expectedFontFilename = RuntimeConfig::CustomFontFilename();
    CustomFontFilePath = FindCustomFontFile();

    // Check if the custom font file was found (not falling back to Arial)
    if (CustomFontFilePath.find(expectedFontFilename) == wstring::npos)
    {
        wstringstream ss;
        ss << L"Custom font file not found: " << expectedFontFilename << L"\n\n";
        ss << L"Please ensure the font file is in the game directory.";
        ShowErrorAndExit(ss.str());
    }

    int numFonts = AddFontResourceExW(CustomFontFilePath.c_str(), FR_PRIVATE, nullptr);
    if (numFonts == 0)
    {
        wstringstream ss;
        ss << L"Failed to load custom font: " << CustomFontFilePath << L"\n\n";
        ss << L"The font file may be corrupted or in an unsupported format.";
        ShowErrorAndExit(ss.str());
    }

    wstring fontFileName = CustomFontFilePath;
    fontFileName.erase(0, fontFileName.rfind(L'\\') + 1);
    fontFileName.erase(fontFileName.find(L'.'), -1);
    return fontFileName;
}

wstring Proportionalizer::LoadMonospaceFont()
{
    // Build path: same folder as exe + monospace font filename from config
    wchar_t folderPath[MAX_PATH];
    GetModuleFileName(GetModuleHandle(nullptr), folderPath, sizeof(folderPath) / sizeof(wchar_t));
    wchar_t* pLastSlash = wcsrchr(folderPath, L'\\');
    if (pLastSlash != nullptr)
        *pLastSlash = L'\0';

    wstring monospaceFontFilename = RuntimeConfig::MonospaceFontFilename();
    wstring fontPath = wstring(folderPath) + L"\\" + monospaceFontFilename;
    if (GetFileAttributesW(fontPath.c_str()) == INVALID_FILE_ATTRIBUTES)
    {
        wstringstream ss;
        ss << L"Monospace font file not found: " << monospaceFontFilename << L"\n\n";
        ss << L"Please ensure the font file is in the game directory.";
        ShowErrorAndExit(ss.str());
    }

    int numFonts = AddFontResourceExW(fontPath.c_str(), FR_PRIVATE, nullptr);
    if (numFonts == 0)
    {
        wstringstream ss;
        ss << L"Failed to load monospace font: " << fontPath << L"\n\n";
        ss << L"The font file may be corrupted or in an unsupported format.";
        ShowErrorAndExit(ss.str());
    }

    // Extract font name from filename (remove path and extension)
    wstring fontFileName = fontPath;
    fontFileName.erase(0, fontFileName.rfind(L'\\') + 1);
    fontFileName.erase(fontFileName.find(L'.'), -1);
    return fontFileName;
}

wstring Proportionalizer::FindCustomFontFile()
{
    wchar_t folderPath[MAX_PATH];
    GetModuleFileName(GetModuleHandle(nullptr), folderPath, sizeof(folderPath) / sizeof(wchar_t));
    wchar_t* pLastSlash = wcsrchr(folderPath, L'\\');
    if (pLastSlash != nullptr)
        *pLastSlash = L'\0';

    wstring fontPath = wstring(folderPath) + L"\\" + RuntimeConfig::CustomFontFilename();
    if (GetFileAttributesW(fontPath.c_str()) != INVALID_FILE_ATTRIBUTES)
        return fontPath;

    wchar_t winDir[MAX_PATH];
    (void) GetWindowsDirectoryW(winDir, MAX_PATH);
    return std::wstring(winDir) + L"\\Fonts\\Arial.ttf";
}

static int CALLBACK MarkFontFound(const LOGFONTW*, const TEXTMETRICW*, DWORD, LPARAM found)
{
    *reinterpret_cast<bool*>(found) = true;
    return 0;
}

static bool ReadWholeFile(const wstring& path, vector<BYTE>& data)
{
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE)
        return false;

    LARGE_INTEGER size{};
    bool ok = GetFileSizeEx(file, &size) && size.QuadPart > 0 && size.QuadPart <= MAXDWORD;
    if (ok)
    {
        data.resize(static_cast<size_t>(size.QuadPart));
        DWORD read = 0;
        ok = ReadFile(file, data.data(), static_cast<DWORD>(data.size()), &read, nullptr) && read == data.size();
    }
    CloseHandle(file);
    return ok;
}

// Loads the fonts for this process only, so the game does not need them
// installed. The file is read here and handed to GDI from memory: given a
// path, GDI opens the file itself, and Enigma Virtual Box crashes in its font
// hook when that path is one of its virtual files. Fonts loaded from memory
// are not enumerable; FindFontFace accounts for that. GDI still prefers an
// installed font with the same family name; LogFontFileInUse reports when
// that happens.
void Proportionalizer::LoadFontFiles()
{
    wstring folder = Path::GetModuleFolderPath(nullptr);
    for (const wstring& name : RuntimeConfig::FontFiles())
    {
        wstring path = Path::Combine(folder, name);
        WIN32_FILE_ATTRIBUTE_DATA info;
        if (!GetFileAttributesExW(path.c_str(), GetFileExInfoStandard, &info) || (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY))
        {
            ShowErrorAndExit(L"Font file not found: " + name + L"\n\nPlease ensure the font file is in the game directory.");
        }

        vector<BYTE> data;
        DWORD numFonts = 0;
        if (!ReadWholeFile(path, data) ||
            AddFontMemResourceEx(data.data(), static_cast<DWORD>(data.size()), nullptr, &numFonts) == nullptr || numFonts == 0)
        {
            ShowErrorAndExit(L"Failed to load font: " + path + L"\n\nThe font file may be corrupted or in an unsupported format.");
        }

        LoadedFontFiles.push_back({ name, data.size() });
        proxy_log(LogCategory::TEXT, "Proportionalizer: loaded font file '%ls' (%llu bytes, %lu fonts) for this process", name.c_str(), static_cast<ULONGLONG>(data.size()), numFonts);
    }
}

// GetFontData(dc, 0, ...) returns the size of the whole font file in use, so
// a different size means GDI renders with another font: an installed font of
// the same name, or a fallback when the bundled font lacks the game's charset.
DWORD Proportionalizer::GetFontFileSizeInUse(const wstring& face, wchar_t (&selectedFace)[LF_FACESIZE])
{
    // Same request as FontManager makes for the game's text.
    LOGFONTW info = {};
    info.lfHeight = -28;
    info.lfWeight = FW_NORMAL;
    info.lfCharSet = DEFAULT_CHARSET;
    wcscpy_s(info.lfFaceName, face.c_str());
    HDC dc = CreateCompatibleDC(nullptr);
    HFONT font = CreateFontIndirectW(&info);
    HGDIOBJ previous = GdiProportionalizer::OrigSelectObject(dc, font);
    DWORD size = GetFontData(dc, 0, 0, nullptr, 0);
    GetTextFaceW(dc, LF_FACESIZE, selectedFace);
    GdiProportionalizer::OrigSelectObject(dc, previous);
    GdiProportionalizer::OrigDeleteObject(font);
    DeleteDC(dc);
    return size;
}

bool Proportionalizer::IsLoadedFontFileSize(DWORD size)
{
    for (const LoadedFontFile& file : LoadedFontFiles)
    {
        if (size == file.Size)
            return true;
    }
    return false;
}

// Family names must be the English or localized family name GDI lists, for
// example "Source Han Sans CN Medium". The English name also matches under a
// Japanese locale emulator.
wstring Proportionalizer::FindFontFace()
{
    HDC dc = GetDC(nullptr);
    for (const wstring& face : RuntimeConfig::FontFaces())
    {
        if (face.empty() || face.size() >= LF_FACESIZE)
            continue;

        LOGFONTW query = {};
        query.lfCharSet = DEFAULT_CHARSET;
        wcscpy_s(query.lfFaceName, face.c_str());
        bool found = false;
        EnumFontFamiliesExW(dc, &query, MarkFontFound, reinterpret_cast<LPARAM>(&found), 0);
        if (!found)
        {
            // Not enumerable when it comes from fontFiles: check that GDI picks it.
            wchar_t selectedFace[LF_FACESIZE] = {};
            DWORD size = GetFontFileSizeInUse(face, selectedFace);
            found = size != GDI_ERROR && IsLoadedFontFileSize(size);
        }
        if (found)
        {
            ReleaseDC(nullptr, dc);
            proxy_log(LogCategory::TEXT, "Proportionalizer: using font '%ls' for all text", face.c_str());
            return face;
        }
        proxy_log(LogCategory::TEXT, "Proportionalizer: font '%ls' is not available", face.c_str());
    }
    ReleaseDC(nullptr, dc);

    wstringstream ss;
    ss << L"None of the fonts listed in fontFaces is available:\n\n";
    for (const wstring& face : RuntimeConfig::FontFaces())
        ss << L"  " << face << L"\n";
    ss << L"\nPut the font files listed in fontFiles next to the game, or edit VNTranslationToolsConstants.json.";
    ShowErrorAndExit(ss.str());
    return {};
}

void Proportionalizer::LogFontFileInUse(const wstring& face)
{
    if (LoadedFontFiles.empty())
        return;

    wchar_t selectedFace[LF_FACESIZE] = {};
    DWORD size = GetFontFileSizeInUse(face, selectedFace);
    if (size == GDI_ERROR)
    {
        proxy_log(LogCategory::TEXT, "Proportionalizer: cannot read the font data of '%ls'", face.c_str());
        return;
    }

    for (const LoadedFontFile& file : LoadedFontFiles)
    {
        if (size == file.Size)
        {
            proxy_log(LogCategory::TEXT, "Proportionalizer: '%ls' renders from %ls (or an identical installed copy)", face.c_str(), file.Name.c_str());
            return;
        }
    }

    // GetTextFaceW may return a localized name; %ls cannot print it.
    char selectedFaceUtf8[LF_FACESIZE * 3] = {};
    WideCharToMultiByte(CP_UTF8, 0, selectedFace, -1, selectedFaceUtf8, sizeof(selectedFaceUtf8), nullptr, nullptr);
    proxy_log(LogCategory::TEXT, "Proportionalizer: WARNING: GDI renders '%ls' with '%s' (%lu bytes), not the bundled font file", face.c_str(), selectedFaceUtf8, size);
}