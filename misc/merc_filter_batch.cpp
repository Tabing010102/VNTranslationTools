#include <windows.h>

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>

#pragma pack(push, 4)
struct FilterInfo
{
    std::uint32_t SizeOfSelf;
    std::uint64_t Offset;
    void* Buffer;
    std::uint32_t BufferSize;
    std::uint32_t FileHash;
};
#pragma pack(pop)

using Filter = void(__stdcall*)(FilterInfo*);

#pragma pack(push, 4)
struct CaseHeader
{
    std::uint32_t Id;
    std::uint32_t Hash;
    std::uint64_t Offset;
    std::uint32_t Size;
};
#pragma pack(pop)

__declspec(naked) static void InvokeFilterSpoof(Filter filter, FilterInfo* info, void* fakeReturn)
{
    __asm
    {
        mov eax, [esp + 4]
        mov ecx, [esp + 8]
        mov edx, [esp + 12]
        push ecx
        push edx
        jmp eax
    }
}

static int InvokeFilterSafely(Filter filter, FilterInfo* info, void* fakeReturn)
{
    __try
    {
        InvokeFilterSpoof(filter, info, fakeReturn);
        return 0;
    }
    __except (EXCEPTION_EXECUTE_HANDLER)
    {
        return static_cast<int>(GetExceptionCode());
    }
}

static void LogLine(const char* text)
{
    std::ofstream log("filter_batch.log", std::ios::app);
    log << text << "\n";
}

static std::string GetEnvOrDefault(const char* name, const char* fallback)
{
    char buf[MAX_PATH]{};
    DWORD len = GetEnvironmentVariableA(name, buf, sizeof(buf));
    return (len > 0 && len < sizeof(buf)) ? std::string(buf, len) : std::string(fallback);
}

static std::uintptr_t GetEnvRvaOrDefault(const char* name, std::uintptr_t fallback)
{
    std::string raw = GetEnvOrDefault(name, "");
    if (raw.empty())
        return fallback;
    char* end = nullptr;
    unsigned long val = std::strtoul(raw.c_str(), &end, 0);
    return (end && *end == '\0') ? static_cast<std::uintptr_t>(val) : fallback;
}

static DWORD WINAPI Worker(void* parameter)
{
    HMODULE self = static_cast<HMODULE>(parameter);
    std::string tpmName = GetEnvOrDefault("KRKR_TPM_MODULE", "Mercuria.tpm");
    std::uintptr_t filterRva = GetEnvRvaOrDefault("KRKR_FILTER_RVA", 0x40e0u);
    std::uintptr_t callerRva = GetEnvRvaOrDefault("KRKR_CALLER_RVA", 0x1065u);

    HMODULE tpm = GetModuleHandleA(tpmName.c_str());
    if (!tpm)
    {
        LogLine((tpmName + " is not loaded").c_str());
        FreeLibraryAndExitThread(self, 1);
    }

    std::ifstream input("filter_batch.bin", std::ios::binary);
    if (!input)
    {
        LogLine("cannot open filter_batch.bin");
        FreeLibraryAndExitThread(self, 2);
    }

    char magic[8]{};
    std::uint32_t count = 0;
    input.read(magic, sizeof(magic));
    input.read(reinterpret_cast<char*>(&count), sizeof(count));
    if (!input || std::memcmp(magic, "MERCFLT1", 8) != 0)
    {
        LogLine("invalid filter_batch.bin header");
        FreeLibraryAndExitThread(self, 3);
    }

    CreateDirectoryA("filter_batch_out", nullptr);
    Filter filter = reinterpret_cast<Filter>(
        reinterpret_cast<std::uintptr_t>(tpm) + filterRva);
    HMODULE game = GetModuleHandleA(nullptr);
    void* fakeReturn = reinterpret_cast<void*>(
        reinterpret_cast<std::uintptr_t>(game) + callerRva);

    char line[256]{};
    std::vector<std::uint8_t> data;
    for (std::uint32_t index = 0; index < count; ++index)
    {
        CaseHeader header{};
        input.read(reinterpret_cast<char*>(&header), sizeof(header));
        if (!input || header.Size > 64 * 1024 * 1024)
        {
            std::snprintf(line, sizeof(line), "invalid case header index=%u", index);
            LogLine(line);
            FreeLibraryAndExitThread(self, 4);
        }

        data.resize(header.Size);
        if (header.Size != 0)
            input.read(reinterpret_cast<char*>(data.data()), header.Size);
        if (!input)
        {
            std::snprintf(line, sizeof(line), "short case data index=%u", index);
            LogLine(line);
            FreeLibraryAndExitThread(self, 5);
        }

        FilterInfo info{};
        info.SizeOfSelf = sizeof(FilterInfo);
        info.Offset = header.Offset;
        info.Buffer = data.data();
        info.BufferSize = header.Size;
        info.FileHash = header.Hash;

        const int status = InvokeFilterSafely(filter, &info, fakeReturn);
        if (status != 0)
        {
            std::snprintf(line, sizeof(line),
                "filter exception index=%u id=%u hash=0x%08x code=0x%08x",
                index, header.Id, header.Hash, status);
            LogLine(line);
            FreeLibraryAndExitThread(self, 6);
        }

        char outputName[64]{};
        std::snprintf(outputName, sizeof(outputName),
            "filter_batch_out\\%08u.bin", header.Id);
        std::ofstream output(outputName, std::ios::binary | std::ios::trunc);
        if (!output)
        {
            std::snprintf(line, sizeof(line), "cannot write id=%u", header.Id);
            LogLine(line);
            FreeLibraryAndExitThread(self, 7);
        }
        if (!data.empty())
            output.write(reinterpret_cast<const char*>(data.data()), data.size());
        if (!output)
        {
            std::snprintf(line, sizeof(line), "write failed id=%u", header.Id);
            LogLine(line);
            FreeLibraryAndExitThread(self, 8);
        }
    }

    std::snprintf(line, sizeof(line), "ok count=%u filter=%p fake=%p",
        count, reinterpret_cast<void*>(filter), fakeReturn);
    LogLine(line);
    FreeLibraryAndExitThread(self, 0);
}

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID)
{
    if (reason == DLL_PROCESS_ATTACH)
    {
        DisableThreadLibraryCalls(module);
        HANDLE thread = CreateThread(nullptr, 0, Worker, module, 0, nullptr);
        if (thread)
            CloseHandle(thread);
    }
    return TRUE;
}
