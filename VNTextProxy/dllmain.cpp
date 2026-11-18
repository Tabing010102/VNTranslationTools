#include "pch.h"

void* OriginalEntryPoint;

void Initialize();

__declspec(naked) void EntryPointHook()
{
    __asm
    {
        call Initialize
        jmp OriginalEntryPoint
    }
}

void Initialize()
{
    if (OriginalEntryPoint != nullptr)
        DetourDetach(&OriginalEntryPoint, &EntryPointHook);

#ifndef _DEBUG
    // Release initialization runs at the EXE entry point, outside the loader lock.
    // If the optional LE DLLs are missing, continue in the current locale.
    if (!LocaleEmulator::ConsumeRelaunchMarker() && GetACP() != 932 && LocaleEmulator::Relaunch())
        ExitProcess(0);
#endif

    CompilerHelper::Init();
    Win32AToWAdapter::Init();
    SjisTunnelEncoding::PatchGameLookupTable();

    GdiProportionalizer::Init();
    D2DProportionalizer::Init();

    EnginePatches::Init();

    SetCurrentDirectoryW(Path::GetModuleFolderPath(nullptr).c_str());
}

BOOL APIENTRY DllMain(HMODULE hModule, DWORD ul_reason_for_call, LPVOID lpReserved)
{
    switch (ul_reason_for_call)
    {
    case DLL_PROCESS_ATTACH:
        Proxy::Init(hModule);

#if _DEBUG
        Initialize();
#else
        OriginalEntryPoint = DetourGetEntryPoint(nullptr);
        DetourTransactionBegin();
        DetourAttach(&OriginalEntryPoint, EntryPointHook);
        DetourTransactionCommit();
#endif
        break;
    	
    case DLL_PROCESS_DETACH:
        break;
    }
    return TRUE;
}
