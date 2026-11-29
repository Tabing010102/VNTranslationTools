#include <windows.h>

#include <cstdlib>
#include <cstring>
#include <iostream>

static void PrintLastError(const char* what)
{
    std::cerr << what << " failed, Win32 error=" << GetLastError() << "\n";
}

static int Inject(HANDLE process, const char* dll)
{
    const SIZE_T dllBytes = std::strlen(dll) + 1;
    LPVOID remotePath = VirtualAllocEx(
        process, nullptr, dllBytes, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!remotePath)
    {
        PrintLastError("VirtualAllocEx");
        return 3;
    }

    SIZE_T bytesWritten = 0;
    if (!WriteProcessMemory(process, remotePath, dll, dllBytes, &bytesWritten) ||
        bytesWritten != dllBytes)
    {
        PrintLastError("WriteProcessMemory");
        VirtualFreeEx(process, remotePath, 0, MEM_RELEASE);
        return 4;
    }

    HMODULE kernel32 = GetModuleHandleA("kernel32.dll");
    FARPROC loadLibrary = kernel32 ? GetProcAddress(kernel32, "LoadLibraryA") : nullptr;
    if (!loadLibrary)
    {
        PrintLastError("GetProcAddress(LoadLibraryA)");
        VirtualFreeEx(process, remotePath, 0, MEM_RELEASE);
        return 5;
    }

    HANDLE loaderThread = CreateRemoteThread(
        process, nullptr, 0,
        reinterpret_cast<LPTHREAD_START_ROUTINE>(loadLibrary),
        remotePath, 0, nullptr);
    if (!loaderThread)
    {
        PrintLastError("CreateRemoteThread");
        VirtualFreeEx(process, remotePath, 0, MEM_RELEASE);
        return 6;
    }

    WaitForSingleObject(loaderThread, 10000);
    DWORD loadResult = 0;
    GetExitCodeThread(loaderThread, &loadResult);
    CloseHandle(loaderThread);
    VirtualFreeEx(process, remotePath, 0, MEM_RELEASE);

    if (loadResult == 0)
    {
        std::cerr << "LoadLibraryA returned NULL\n";
        return 7;
    }

    std::cout << "injected successfully, module=" << std::hex << loadResult << std::dec << "\n";
    return 0;
}

int main(int argc, char** argv)
{
    if (argc != 3)
    {
        std::cerr << "usage: krkr_attach_injector.exe <pid> <dll>\n";
        return 2;
    }

    DWORD pid = static_cast<DWORD>(std::strtoul(argv[1], nullptr, 10));
    HANDLE process = OpenProcess(
        PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION |
        PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ,
        FALSE, pid);
    if (!process)
    {
        PrintLastError("OpenProcess");
        return 3;
    }

    int result = Inject(process, argv[2]);
    CloseHandle(process);
    return result;
}
