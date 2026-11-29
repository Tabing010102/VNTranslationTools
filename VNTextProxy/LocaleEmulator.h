#pragma once

// This is the LEB layout consumed by Locale Emulator 2.5.0.1's LoaderDll.
// Registry-entry pointers are 64-bit offsets into the block even for a 32-bit
// game and proxy.
class LocaleEmulator
{
public:
    static bool ConsumeRelaunchMarker();
    static bool Relaunch();

private:
    typedef struct ML_PROCESS_INFORMATION : PROCESS_INFORMATION
    {
        PVOID FirstCallLdrLoadDll;
    } ML_PROCESS_INFORMATION, *PML_PROCESS_INFORMATION;

    typedef struct _TIME_FIELDS
    {
        SHORT Year;
        SHORT Month;
        SHORT Day;
        SHORT Hour;
        SHORT Minute;
        SHORT Second;
        SHORT Milliseconds;
        SHORT Weekday;
    } TIME_FIELDS, *PTIME_FIELDS;

    typedef struct _RTL_TIME_ZONE_INFORMATION
    {
        LONG        Bias;
        WCHAR       StandardName[32];
        TIME_FIELDS StandardStart;
        LONG        StandardBias;
        WCHAR       DaylightName[32];
        TIME_FIELDS DaylightStart;
        LONG        DaylightBias;
    } RTL_TIME_ZONE_INFORMATION, *PRTL_TIME_ZONE_INFORMATION;

    typedef struct _REG_TZI_FORMAT
    {
        int Bias;
        int StandardBias;
        int DaylightBias;
        _SYSTEMTIME StandardDate;
        _SYSTEMTIME DaylightDate;
    } REG_TZI_FORMAT;

    typedef struct
    {
        USHORT  Length;
        USHORT  MaximumLength;
        ULONG64 Buffer;
    } UNICODE_STRING64;

    typedef struct
    {
        ULONG64          Root;
        UNICODE_STRING64 SubKey;
        UNICODE_STRING64 ValueName;
        ULONG             DataType;
        ULONG64           Data;
        ULONG64           DataSize;
    } REGISTRY_ENTRY64;

    typedef struct
    {
        REGISTRY_ENTRY64 Original;
        REGISTRY_ENTRY64 Redirected;
    } REGISTRY_REDIRECTION_ENTRY64;

    typedef struct
    {
        ULONG                     AnsiCodePage;
        ULONG                     OemCodePage;
        ULONG                     LocaleID;
        ULONG                     DefaultCharset;
        ULONG                     HookUILanguageApi;
        WCHAR                     DefaultFaceName[LF_FACESIZE];
        RTL_TIME_ZONE_INFORMATION Timezone;
        ULONG64                   NumberOfRegistryRedirectionEntries;
    } LOCALE_ENUMLATOR_ENVIRONMENT_BLOCK, *PLOCALE_ENUMLATOR_ENVIRONMENT_BLOCK, LEB, *PLEB;

    static_assert(sizeof(REGISTRY_ENTRY64) == 0x40);
    static_assert(sizeof(REGISTRY_REDIRECTION_ENTRY64) == 0x80);
    static_assert(offsetof(LEB, NumberOfRegistryRedirectionEntries) == 0x100);
    static_assert(sizeof(LEB) == 0x108);

    typedef LONG (WINAPI* LeCreateProcess_t)(
        PLEB                    leb,
        PCWSTR                  applicationName,
        PWSTR                   commandLine,
        PCWSTR                  currentDirectory,
        ULONG                   creationFlags,
        LPSTARTUPINFOW          startupInfo,
        PML_PROCESS_INFORMATION processInformation,
        LPSECURITY_ATTRIBUTES   processAttributes,
        LPSECURITY_ATTRIBUTES   threadAttributes,
        PVOID                   environment,
        HANDLE                  token
    );

    static std::vector<BYTE> CreateLeb();
};
