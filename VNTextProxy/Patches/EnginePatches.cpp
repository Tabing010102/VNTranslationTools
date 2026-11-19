#include "pch.h"

namespace
{
    void PatchMonomonoStartupProbe()
    {
        // MONOMONO.EXE (2014-08-01) deliberately reads address zero during startup.
        // Its filter at RVA 0x8290 sets EIP to Sleep, using the already pushed
        // return address and 100 ms argument. Some environments dump this fault.
        // Call Sleep directly, then follow the original filter teardown path.
        auto* image = reinterpret_cast<BYTE*>(GetModuleHandleW(nullptr));
        auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(image);
        auto* pe = reinterpret_cast<const IMAGE_NT_HEADERS32*>(image + dos->e_lfanew);
        // Enigma Virtual Box appends sections and replaces the import and TLS
        // directories, so SizeOfImage grows. The original sections stay
        // byte-identical; identify the build by their content instead.
        if (pe->FileHeader.TimeDateStamp != 0x53DB005D || pe->OptionalHeader.SizeOfImage < 0xB07000)
            return;

        // The original KERNEL32 lookup entry for IAT slot RVA 0xA12C4 must name Sleep.
        constexpr DWORD sleepLookup = 0xB7D50;
        constexpr DWORD sleepHintName = 0xB8020;
        if (*reinterpret_cast<const DWORD*>(image + sleepLookup) != sleepHintName ||
            memcmp(image + sleepHintName + 2, "Sleep", sizeof("Sleep")) != 0)
            return;

        constexpr BYTE original[] = {
            0x33, 0xC0,                         // xor eax, eax
            0x8D, 0x15, 0x7C, 0x9E, 0x40, 0x00, // lea edx, resume
            0x6A, 0x64, 0x52, 0x8B, 0x18,       // push 100; push edx; mov ebx, [eax]
            0x50, 0xFF, 0x55, 0xE8              // resume: push eax; call [filterSetter]
        };
        BYTE* probe = image + 0x9E6F;
        if (memcmp(probe, original, sizeof(original)) != 0)
            return;

        BYTE replacement[sizeof(original)] = {
            0x6A, 0x64,                         // push 100
            0xFF, 0x15, 0x00, 0x00, 0x00, 0x00, // call dword ptr [Sleep IAT]
            0x33, 0xC0,                         // xor eax, eax
            0x90, 0x90, 0x90,
            0x50, 0xFF, 0x55, 0xE8              // push eax; call [filterSetter]
        };
        const DWORD sleepImport = reinterpret_cast<DWORD>(image + 0xA12C4);
        memcpy(replacement + 4, &sleepImport, sizeof(sleepImport));

        DWORD oldProtect;
        if (!VirtualProtect(probe, sizeof(replacement), PAGE_EXECUTE_READWRITE, &oldProtect))
            return;
        memcpy(probe, replacement, sizeof(replacement));
        DWORD unused;
        VirtualProtect(probe, sizeof(replacement), oldProtect, &unused);
        FlushInstructionCache(GetCurrentProcess(), probe, sizeof(replacement));
    }
}

void EnginePatches::Init()
{
    PatchMonomonoStartupProbe();

    DetourTransactionBegin();

    BabelPatch::Apply();
    
    DetourTransactionCommit();
}
