#include "pch.h"

namespace
{
constexpr wchar_t RelaunchMarker[] = L"VNTEXTPROXY_LE_RELAUNCHED";
constexpr wchar_t TimeZoneKey[] = L"SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Time Zones\\Tokyo Standard Time";
constexpr ULONG64 HkeyLocalMachine = 0x80000002;

bool FileExists(const std::wstring& path)
{
    DWORD attributes = GetFileAttributesW(path.c_str());
    return attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_DIRECTORY) == 0;
}
}

bool LocaleEmulator::ConsumeRelaunchMarker()
{
    if (GetEnvironmentVariableW(RelaunchMarker, nullptr, 0) == 0)
        return false;

    SetEnvironmentVariableW(RelaunchMarker, nullptr);
    return true;
}

bool LocaleEmulator::Relaunch()
{
    std::wstring exePath = Path::GetModuleFilePath(nullptr);
    std::wstring exeFolder = Path::GetDirectoryName(exePath);
    std::wstring loaderPath = Path::Combine(exeFolder, L"LoaderDll.dll");
    std::wstring emulatorPath = Path::Combine(exeFolder, L"LocaleEmulator.dll");
    if (!FileExists(loaderPath) || !FileExists(emulatorPath))
        return false;

    HMODULE hLoader = LoadLibraryW(loaderPath.c_str());
    if (hLoader == nullptr)
        return false;

    auto createProcess = reinterpret_cast<LeCreateProcess_t>(
        GetProcAddress(hLoader, "LeCreateProcess"));
    if (createProcess == nullptr)
        return false;

    std::vector<BYTE> leb = CreateLeb();
    std::wstring commandLine = GetCommandLineW();
    STARTUPINFOW startupInfo{ sizeof(startupInfo) };
    ML_PROCESS_INFORMATION processInfo{};

    SetEnvironmentVariableW(RelaunchMarker, L"1");
    LONG status = createProcess(
        reinterpret_cast<PLEB>(leb.data()),
        exePath.c_str(),
        commandLine.data(),
        exeFolder.c_str(),
        0,
        &startupInfo,
        &processInfo,
        nullptr,
        nullptr,
        nullptr,
        nullptr);
    if (status != 0)
    {
        SetEnvironmentVariableW(RelaunchMarker, nullptr);
        return false;
    }

    if (processInfo.hThread != nullptr)
        CloseHandle(processInfo.hThread);
    if (processInfo.hProcess != nullptr)
        CloseHandle(processInfo.hProcess);
    return true;
}

std::vector<BYTE> LocaleEmulator::CreateLeb()
{
    LEB leb{};
    leb.AnsiCodePage = 932;
    leb.OemCodePage = 932;
    leb.LocaleID = 1041;
    leb.DefaultCharset = SHIFTJIS_CHARSET;

    HKEY hTimeZone;
    if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, TimeZoneKey, 0, KEY_READ, &hTimeZone) == ERROR_SUCCESS)
    {
        wchar_t standardName[256]{};
        DWORD bufferSize = sizeof(standardName);
        if (RegGetValueW(hTimeZone, nullptr, L"Std", RRF_RT_REG_SZ, nullptr, standardName, &bufferSize) == ERROR_SUCCESS)
        {
            wcsncpy_s(leb.Timezone.StandardName, standardName, _TRUNCATE);
            wcsncpy_s(leb.Timezone.DaylightName, standardName, _TRUNCATE);
        }

        REG_TZI_FORMAT timeZoneInfo{};
        bufferSize = sizeof(timeZoneInfo);
        if (RegGetValueW(hTimeZone, nullptr, L"TZI", RRF_RT_REG_BINARY, nullptr, &timeZoneInfo, &bufferSize) == ERROR_SUCCESS)
        {
            leb.Timezone.Bias = timeZoneInfo.Bias;
            leb.Timezone.StandardBias = timeZoneInfo.StandardBias;
        }
        leb.Timezone.DaylightBias = 0;
        RegCloseKey(hTimeZone);
    }

    struct RegistryValue
    {
        const wchar_t* ValueName;
        const wchar_t* Data;
    };
    static const RegistryValue registryValues[] =
    {
        { L"InstallLanguage", L"1041" },
        { L"Default",         L"1041" },
        { L"OEMCP",           L"932"  },
        { L"ACP",             L"932"  },
    };

    constexpr size_t entryCount = sizeof(registryValues) / sizeof(registryValues[0]);
    leb.NumberOfRegistryRedirectionEntries = entryCount;
    const size_t dataStart = sizeof(LEB) + entryCount * sizeof(REGISTRY_REDIRECTION_ENTRY64);
    std::vector<BYTE> data;

    auto addString = [&](const wchar_t* value, ULONG64& offset) -> size_t
    {
        size_t length = wcslen(value) * sizeof(wchar_t);
        offset = dataStart + data.size();
        const BYTE* bytes = reinterpret_cast<const BYTE*>(value);
        data.insert(data.end(), bytes, bytes + length);
        data.insert(data.end(), 2, 0);
        return length;
    };

    std::vector<REGISTRY_REDIRECTION_ENTRY64> entries(entryCount);
    for (size_t i = 0; i < entryCount; i++)
    {
        REGISTRY_ENTRY64 entry{};
        entry.Root = HkeyLocalMachine;
        entry.DataType = REG_SZ;
        entry.SubKey.Length = entry.SubKey.MaximumLength =
            static_cast<USHORT>(addString(L"System\\CurrentControlSet\\Control\\Nls\\CodePage", entry.SubKey.Buffer));
        entry.ValueName.Length = entry.ValueName.MaximumLength =
            static_cast<USHORT>(addString(registryValues[i].ValueName, entry.ValueName.Buffer));
        entry.DataSize = addString(registryValues[i].Data, entry.Data);
        entries[i].Original = entry;
        entries[i].Redirected = entry;
    }

    std::vector<BYTE> result(dataStart);
    memcpy(result.data(), &leb, sizeof(leb));
    memcpy(result.data() + sizeof(LEB), entries.data(), entries.size() * sizeof(entries[0]));
    result.insert(result.end(), data.begin(), data.end());
    return result;
}
