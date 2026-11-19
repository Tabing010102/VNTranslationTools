#include "pch.h"

using namespace std;

vector<PE::Section> PE::GetSections(HMODULE hModule)
{
    IMAGE_DOS_HEADER* pDosHeader = (IMAGE_DOS_HEADER*)hModule;
    IMAGE_NT_HEADERS* pNtHeaders = (IMAGE_NT_HEADERS*)((BYTE*)hModule + pDosHeader->e_lfanew);
    IMAGE_SECTION_HEADER* pSectionHeaders = IMAGE_FIRST_SECTION(pNtHeaders);

    vector<Section> sections;
    DWORD imageSize = pNtHeaders->OptionalHeader.SizeOfImage;
    for (int i = 0; i < pNtHeaders->FileHeader.NumberOfSections; i++)
    {
        // hModule is a mapped image: use the loaded size, not the size in the file.
        // Packers such as Enigma Virtual Box store data beyond VirtualSize.
        const IMAGE_SECTION_HEADER& header = pSectionHeaders[i];
        DWORD size = header.Misc.VirtualSize != 0 ? header.Misc.VirtualSize : header.SizeOfRawData;
        if (header.VirtualAddress >= imageSize)
            size = 0;
        else if (size > imageSize - header.VirtualAddress)
            size = imageSize - header.VirtualAddress;

        Section section
        {
            .Start = (BYTE*)hModule + header.VirtualAddress,
            .Size = (int)size,
            .Characteristics = header.Characteristics
        };
        memcpy(section.Name, header.Name, 8);
        sections.push_back(section);
    }
    return sections;
}
