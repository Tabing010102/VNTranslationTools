#include "pch.h"
#include "MercuriaAuthFix.h"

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
    {
        DetourTransactionBegin();
        DetourUpdateThread(GetCurrentThread());
        DetourDetach(&OriginalEntryPoint, &EntryPointHook);
        DetourTransactionCommit();
    }

    // The original Kirikiri build expects Japanese ACP/locale values. If the
    // bundled Locale Emulator core is present, start a Japanese-locale child
    // before the engine initializes. Missing/broken LE files are non-fatal;
    // the regular ANSI and font hooks below still handle Chinese systems.
    const bool relaunched = LocaleEmulator::ConsumeRelaunchMarker();
    if (GetACP() != 932 && !relaunched)
    {
        if (LocaleEmulator::Relaunch())
        {
            TerminateProcess(GetCurrentProcess(), 0);
            ExitProcess(0);
        }
    }

    MercuriaAuthFix::Install();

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
