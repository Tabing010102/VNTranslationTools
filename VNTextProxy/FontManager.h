#pragma once

class FontManager
{
public:
    ~FontManager();

    Font* FetchFont(const std::wstring& faceName, int height, bool bold, bool italic, bool underline, BYTE charset = DEFAULT_CHARSET);
    Font* FetchFont(const LOGFONTW& fontInfo);

private:
    static bool FontInfosEqual(const LOGFONTW* pInfo1, const LOGFONTW* pInfo2);

    std::vector<Font*> _fonts;
};
