#include "pch.h"

using namespace std;

wstring SjisTunnelEncoding::Decode(const char* pText, int count)
{
    Init();

    wstring result;
    if (pText == nullptr)
        return result;

    int i = 0;
    while (count < 0 ? pText[i] != '\0' : i < count)
    {
        BYTE highByte = pText[i++];
        BYTE lowByte = 0;

        if (IsSjisHighByte(highByte))
        {
            // Reject an incomplete pair without consuming the terminator or
            // reading past an explicitly bounded string.
            if ((count >= 0 && i >= count) || pText[i] == '\0')
            {
                result += L'?';
                continue;
            }

            lowByte = pText[i++];
            int mappingIdx = TunnelCharToMappingIndex((WORD)((highByte << 8) | lowByte));
            if (mappingIdx >= 0 && static_cast<size_t>(mappingIdx) < Mappings.size())
            {
                result += Mappings[mappingIdx];
                continue;
            }
        }

        int charLength = lowByte == 0 ? 1 : 2;
        wchar_t wc = L'?';
        if (MultiByteToWideChar(932, MB_ERR_INVALID_CHARS, pText + i - charLength, charLength, &wc, 1) == 0)
            wc = L'?';
        result += wc;
    }
    return result;
}

wstring SjisTunnelEncoding::Decode(const string& str)
{
    return Decode(str.c_str());
}

string SjisTunnelEncoding::Encode(const wchar_t* pText, int count)
{
    Init();

    string result;
    if (pText == nullptr)
        return result;

    int i = 0;
    while (count < 0 ? pText[i] != L'\0' : i < count)
    {
        wchar_t widechar = pText[i++];
        char multibyte[2];
        BOOL failed = FALSE;
        int multibyteLength = WideCharToMultiByte(932, WC_NO_BEST_FIT_CHARS, &widechar, 1, multibyte, sizeof(multibyte), nullptr, &failed);
        if (multibyteLength == 0 || failed || static_cast<BYTE>(multibyte[0]) >= 0xF0)
        {
            auto it = find(Mappings.begin(), Mappings.end(), widechar);
            int mappingIdx;
            if (it == Mappings.end())
            {
                mappingIdx = static_cast<int>(Mappings.size());
                if (mappingIdx >= 0x3B * (0x40 - sizeof(LowBytesToAvoid) - 1))
                    throw exception("SJIS tunnel limit exceeded");
                Mappings.push_back(widechar);
            }
            else
            {
                mappingIdx = distance(Mappings.begin(), it);
            }

            WORD tunnelChar = MappingIndexToTunnelChar(mappingIdx);
            multibyte[0] = (char)(tunnelChar >> 8);
            multibyte[1] = (char)(tunnelChar);
            multibyteLength = 2;
        }
        result.append(multibyte, multibyteLength);
    }
    return result;
}

string SjisTunnelEncoding::Encode(const wstring& str)
{
    return Encode(str.c_str());
}

bool SjisTunnelEncoding::HasMappings()
{
    Init();
    return FileMappingCount != 0;
}

bool SjisTunnelEncoding::IsMappedTunnelChar(WORD tunnelChar)
{
    Init();
    int index = TunnelCharToMappingIndex(tunnelChar);
    return index >= 0 && static_cast<size_t>(index) < FileMappingCount;
}

bool SjisTunnelEncoding::ContainsTunnelCharacters(const char* pText)
{
    if (pText == nullptr || !HasMappings())
        return false;

    __try
    {
        const BYTE* p = reinterpret_cast<const BYTE*>(pText);
        for (int i = 0; i < 4095 && p[i] != 0; ++i)
        {
            BYTE highByte = p[i];
            if (!IsSjisHighByte(highByte))
                continue;

            BYTE lowByte = p[i + 1];
            if (lowByte == 0)
                break;

            if (IsMappedTunnelChar(static_cast<WORD>((highByte << 8) | lowByte)))
                return true;

            ++i;
        }
    }
    __except (EXCEPTION_EXECUTE_HANDLER)
    {
        return false;
    }

    return false;
}

void SjisTunnelEncoding::PatchGameLookupTable()
{
    // Certain SJIS engines actually convert text to UTF16 before rendering it, but do so using an internal lookup table
    // rather than calling MultiByteToWideChar(). Find the table and patch it to support tunneling there as well.

    Init();
    if (Mappings.empty())
        return;

    void* pImageStart = GetModuleHandle(nullptr);
    DWORD imageSize = DetourGetModuleSize(nullptr);
    wchar_t* pLookupTable = (wchar_t*)MemoryUtil::FindData(pImageStart, imageSize, LookupTableSearchPattern, sizeof(LookupTableSearchPattern));
    if (pLookupTable == nullptr)
        return;

    // The pattern we found corresponds to the first valid entries in the lookup table (0x8140, 0x8141, ...).
    // Subtract 0x8140 to get its base.
    pLookupTable -= 0x8140;

    map<void*, MemoryUnprotector> unprotectors;
    for (int mappingIdx = 0; mappingIdx < Mappings.size(); mappingIdx++)
    {
        WORD tunnelChar = MappingIndexToTunnelChar(mappingIdx);
        wchar_t* pLookupEntry = &pLookupTable[tunnelChar];

        void* pLookupEntryPage = (void*)((DWORD)pLookupEntry & ~0xFFF);
        unprotectors.try_emplace(pLookupEntryPage, pLookupEntryPage, 0x1000);

        *pLookupEntry = Mappings[mappingIdx];
    }
}

void SjisTunnelEncoding::Init()
{
    if (Initialized)
        return;

    Initialized = true;

    wstring filePath = Path::Combine(Path::GetModuleFolderPath(nullptr), L"sjis_ext.bin");
    FILE* pFile;
    _wfopen_s(&pFile, filePath.c_str(), L"rb");
    if (pFile == nullptr)
        return;

    fseek(pFile, 0, SEEK_END);
    long fileSize = ftell(pFile);
    constexpr size_t capacity = 0x3B * (0x40 - sizeof(LowBytesToAvoid) - 1);
    if (fileSize > 0 && fileSize % sizeof(wchar_t) == 0
        && fileSize / sizeof(wchar_t) <= capacity && fseek(pFile, 0, SEEK_SET) == 0)
    {
        Mappings.resize(fileSize / sizeof(wchar_t));
        if (fread(Mappings.data(), sizeof(wchar_t), Mappings.size(), pFile) == Mappings.size()
            && std::none_of(Mappings.begin(), Mappings.end(), [](wchar_t ch) {
                return ch == 0 || (ch >= 0xD800 && ch <= 0xDFFF);
            }))
            FileMappingCount = Mappings.size();
        else
            Mappings.clear();
    }
    fclose(pFile);
}

WORD SjisTunnelEncoding::MappingIndexToTunnelChar(int index)
{
    int highIdx = index / (0x40 - sizeof(LowBytesToAvoid) - 1);
    int lowIdx = index % (0x40 - sizeof(LowBytesToAvoid) - 1);
    BYTE highByte = highIdx < 0x1F ? 0x81 + highIdx : 0xE0 + (highIdx - 0x1F);
    BYTE lowByte = 1 + lowIdx;
    for (int i = 0; i < sizeof(LowBytesToAvoid); i++)
    {
        if (lowByte >= LowBytesToAvoid[i])
            lowByte++;
    }

    return (WORD)((highByte << 8) | lowByte);
}

int SjisTunnelEncoding::TunnelCharToMappingIndex(WORD tunnelChar)
{
    BYTE highByte = (BYTE)(tunnelChar >> 8);
    BYTE lowByte = (BYTE)tunnelChar;

    if (!IsSjisHighByte(highByte) || lowByte == 0 || lowByte >= 0x40)
        return -1;

    int highIdx = highByte < 0xA0 ? highByte - 0x81 : 0x1F + (highByte - 0xE0);

    int lowIdx = lowByte - 1;
    for (BYTE reserved : LowBytesToAvoid)
    {
        if (lowByte == reserved)
            return -1;
        if (lowByte > reserved)
            lowIdx--;
    }
    
    return highIdx * (0x40 - sizeof(LowBytesToAvoid) - 1) + lowIdx;
}

bool SjisTunnelEncoding::IsSjisHighByte(BYTE byte)
{
    return (byte >= 0x81 && byte < 0xA0) || (byte >= 0xE0 && byte < 0xFD);
}
