#include "pch.h"
#include "MercuriaAuthFix.h"

#include <cstring>

namespace
{
// These are the four checks in Mercuria.tpm:
// - 0x4CC7: core exe whole-file signature branch (75 -> EB)
// - 0x44A0: kernel32 module check (return true)
// - 0x4A70: TPM self .text checksum check (return true)
// - 0x89E0: live .text section signature check (/ TS, return true; also avoids
//           ANSI ImageLoad/fopen failures on non-CP932 paths or without LE)
// Each site is matched by its original bytes before anything is changed so that
// a different TPM build is never patched by accident.
constexpr SIZE_T CoreCheckRva = 0x4CC7;
constexpr SIZE_T ModuleCheckRva = 0x44A0;
constexpr SIZE_T IntegrityCheckRva = 0x4A70;
constexpr SIZE_T TextSectionCheckRva = 0x89E0;

constexpr BYTE CoreCheckOriginal[] = { 0x75 };
constexpr BYTE CoreCheckPatched[] = { 0xEB };
constexpr BYTE ReturnOriginal[] = { 0x81, 0xEC, 0x2C };
constexpr BYTE ReturnPatched[] = { 0xB0, 0x01, 0xC3 };
constexpr BYTE IntegrityOriginal[] = { 0x64, 0xA1, 0x00 };
constexpr BYTE TextSectionOriginal[] = { 0x6A, 0xFF, 0x68 };

struct UnicodeStringView
{
    USHORT Length;
    USHORT MaximumLength;
    PWSTR Buffer;
};

struct LdrDllLoadedNotificationData
{
    ULONG Flags;
    const UnicodeStringView* FullDllName;
    const UnicodeStringView* BaseDllName;
    PVOID DllBase;
    ULONG SizeOfImage;
};

union LdrDllNotificationData
{
    LdrDllLoadedNotificationData Loaded;
    LdrDllLoadedNotificationData Unloaded;
};

using LdrDllNotificationFunction = VOID(CALLBACK*)(
    ULONG reason,
    const LdrDllNotificationData* data,
    PVOID context);

using LdrRegisterDllNotificationFunction = NTSTATUS(NTAPI*)(
    ULONG flags,
    LdrDllNotificationFunction notification,
    PVOID context,
    PVOID* cookie);

LONG g_installed = 0;
LONG g_patched = 0;
PVOID g_notificationCookie = nullptr;

bool EqualsMercuriaTpmSlice(const wchar_t* text, size_t charCount)
{
    constexpr wchar_t Expected[] = L"Mercuria.tpm";
    constexpr size_t ExpectedChars = (sizeof(Expected) / sizeof(Expected[0])) - 1;
    static_assert(ExpectedChars == 12, "Expected character count for Mercuria.tpm");

    if (text == nullptr || charCount != ExpectedChars)
        return false;

    for (size_t index = 0; index < ExpectedChars; ++index)
    {
        wchar_t actual = text[index];
        wchar_t expected = Expected[index];
        if (actual >= L'A' && actual <= L'Z')
            actual = static_cast<wchar_t>(actual + (L'a' - L'A'));
        if (expected >= L'A' && expected <= L'Z')
            expected = static_cast<wchar_t>(expected + (L'a' - L'A'));
        if (actual != expected)
            return false;
    }
    return true;
}

bool IsMercuriaTpmName(const UnicodeStringView* baseName, const UnicodeStringView* fullName)
{
    if (baseName != nullptr && baseName->Buffer != nullptr && (baseName->Length % sizeof(wchar_t)) == 0)
    {
        if (EqualsMercuriaTpmSlice(baseName->Buffer, baseName->Length / sizeof(wchar_t)))
            return true;
    }

    if (fullName != nullptr && fullName->Buffer != nullptr && (fullName->Length % sizeof(wchar_t)) == 0)
    {
        const size_t totalChars = fullName->Length / sizeof(wchar_t);
        size_t start = totalChars;
        while (start > 0 && fullName->Buffer[start - 1] != L'\\' && fullName->Buffer[start - 1] != L'/')
            --start;
        if (EqualsMercuriaTpmSlice(fullName->Buffer + start, totalChars - start))
            return true;
    }

    return false;
}

bool Matches(const BYTE* address, const BYTE* bytes, SIZE_T size)
{
    return std::memcmp(address, bytes, size) == 0;
}

bool WriteCode(BYTE* address, const BYTE* bytes, SIZE_T size)
{
    DWORD oldProtect = 0;
    if (!VirtualProtect(address, size, PAGE_EXECUTE_READWRITE, &oldProtect))
        return false;

    std::memcpy(address, bytes, size);
    FlushInstructionCache(GetCurrentProcess(), address, size);

    DWORD ignored = 0;
    VirtualProtect(address, size, oldProtect, &ignored);
    return true;
}

bool PatchTpm(HMODULE module)
{
    if (module == nullptr)
        return false;

    __try
    {
        auto* base = reinterpret_cast<BYTE*>(module);
        BYTE* coreCheck = base + CoreCheckRva;
        BYTE* moduleCheck = base + ModuleCheckRva;
        BYTE* integrityCheck = base + IntegrityCheckRva;
        BYTE* textSectionCheck = base + TextSectionCheckRva;

        const bool corePatched = Matches(coreCheck, CoreCheckPatched, sizeof(CoreCheckPatched));
        const bool modulePatched = Matches(moduleCheck, ReturnPatched, sizeof(ReturnPatched));
        const bool integrityPatched = Matches(integrityCheck, ReturnPatched, sizeof(ReturnPatched));
        const bool textSectionPatched = Matches(textSectionCheck, ReturnPatched, sizeof(ReturnPatched));

        if (corePatched && modulePatched && integrityPatched && textSectionPatched)
        {
            InterlockedExchange(&g_patched, 1);
            return true;
        }

        // Validate all sites before writing any of them.  This is the safety
        // boundary that prevents these Mercuria-specific RVAs from being
        // applied to an unrelated DLL with the same filename.  Accepting an
        // already-patched individual site also lets us finish patching a
        // 3-site disk-patched TPM or a partial write.
        if ((!corePatched && !Matches(coreCheck, CoreCheckOriginal, sizeof(CoreCheckOriginal))) ||
            (!modulePatched && !Matches(moduleCheck, ReturnOriginal, sizeof(ReturnOriginal))) ||
            (!integrityPatched && !Matches(integrityCheck, IntegrityOriginal, sizeof(IntegrityOriginal))) ||
            (!textSectionPatched && !Matches(textSectionCheck, TextSectionOriginal, sizeof(TextSectionOriginal))))
        {
            return false;
        }

        if ((!corePatched && !WriteCode(coreCheck, CoreCheckPatched, sizeof(CoreCheckPatched))) ||
            (!modulePatched && !WriteCode(moduleCheck, ReturnPatched, sizeof(ReturnPatched))) ||
            (!integrityPatched && !WriteCode(integrityCheck, ReturnPatched, sizeof(ReturnPatched))) ||
            (!textSectionPatched && !WriteCode(textSectionCheck, ReturnPatched, sizeof(ReturnPatched))))
        {
            return false;
        }

        InterlockedExchange(&g_patched, 1);
        return true;
    }
    __except (EXCEPTION_EXECUTE_HANDLER)
    {
        return false;
    }
}

VOID CALLBACK OnDllNotification(
    ULONG reason,
    const LdrDllNotificationData* data,
    PVOID)
{
    constexpr ULONG Loaded = 1;
    constexpr ULONG Unloaded = 2;
    if (data == nullptr)
        return;

    if (reason == Unloaded)
    {
        if (IsMercuriaTpmName(data->Unloaded.BaseDllName, data->Unloaded.FullDllName))
            InterlockedExchange(&g_patched, 0);
        return;
    }

    if (reason != Loaded ||
        !IsMercuriaTpmName(data->Loaded.BaseDllName, data->Loaded.FullDllName))
    {
        return;
    }

    PatchTpm(static_cast<HMODULE>(data->Loaded.DllBase));
}

DWORD WINAPI PatchWorker(void*)
{
    // Polling fallback used only if LdrRegisterDllNotification is unavailable.
    for (int attempt = 0; attempt != 600 &&
         InterlockedCompareExchange(&g_patched, 0, 0) == 0; ++attempt)
    {
        PatchTpm(GetModuleHandleW(L"Mercuria.tpm"));
        if (InterlockedCompareExchange(&g_patched, 0, 0) != 0)
            break;
        Sleep(10);
    }
    return 0;
}
}

namespace MercuriaAuthFix
{
void Install()
{
    if (InterlockedCompareExchange(&g_installed, 1, 0) != 0)
        return;

    // If the plugin was already present, patch it immediately.  Otherwise
    // LdrRegisterDllNotification runs synchronously inside LoadLibrary before
    // Kirikiri invokes Mercuria.tpm!V2Link, where all TPM auth checks live.
    PatchTpm(GetModuleHandleW(L"Mercuria.tpm"));

    bool registered = false;
    HMODULE ntdll = GetModuleHandleW(L"ntdll.dll");
    auto registerNotification = ntdll == nullptr
        ? nullptr
        : reinterpret_cast<LdrRegisterDllNotificationFunction>(
            GetProcAddress(ntdll, "LdrRegisterDllNotification"));
    if (registerNotification != nullptr)
    {
        registered = registerNotification(0, &OnDllNotification, nullptr, &g_notificationCookie) == 0;
    }

    if (!registered)
    {
        HANDLE worker = CreateThread(nullptr, 0, &PatchWorker, nullptr, 0, nullptr);
        if (worker != nullptr)
            CloseHandle(worker);
    }
}
}
