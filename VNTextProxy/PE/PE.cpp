#include "pch.h"

using namespace std;

vector<PE::Section> PE::GetSections(HMODULE hModule)
{
    IMAGE_DOS_HEADER* pDosHeader = (IMAGE_DOS_HEADER*)hModule;
    IMAGE_NT_HEADERS* pNtHeaders = (IMAGE_NT_HEADERS*)((BYTE*)hModule + pDosHeader->e_lfanew);
    IMAGE_SECTION_HEADER* pSectionHeaders = IMAGE_FIRST_SECTION(pNtHeaders);

    vector<Section> sections;
    for (int i = 0; i < pNtHeaders->FileHeader.NumberOfSections; i++)
    {
        // Only VirtualSize bytes are mapped. SizeOfRawData can be larger:
        // Enigma Virtual Box keeps its embedded files in raw data past the
        // mapped part of its section, beyond the end of the image.
        DWORD size = pSectionHeaders[i].Misc.VirtualSize != 0 ? pSectionHeaders[i].Misc.VirtualSize : pSectionHeaders[i].SizeOfRawData;
        DWORD imageSize = pNtHeaders->OptionalHeader.SizeOfImage;
        DWORD start = pSectionHeaders[i].VirtualAddress;
        size = start < imageSize ? min(size, imageSize - start) : 0;

        Section section
        {
            .Start = (BYTE*)hModule + start,
            .Size = (int)size,
            .Characteristics = pSectionHeaders[i].Characteristics
        };
        memcpy(section.Name, pSectionHeaders[i].Name, 8);
        sections.push_back(section);
    }
    return sections;
}
