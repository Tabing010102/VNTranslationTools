#pragma once

#include <string>
#include <vector>

// Runtime configuration loaded from VNTranslationToolsConstants.json
// Call RuntimeConfig::Load() early in initialization before accessing any values.
class RuntimeConfig {
public:
    // Loads configuration from VNTranslationToolsConstants.json
    // Shows MessageBox and exits on error (file not found or parse error)
    static void Load();

    // Accessors (call only after Load())
    static bool DebugLogging();
    static bool EnableFontSubstitution();
    static bool JapaneseFontFallback();
    static bool PillarboxedFullscreen();
    static bool DirectX11Upscaling();
    static void OverrideToRaw();
    static const std::wstring& CustomFontFilename();
    static const std::wstring& MonospaceFontFilename();
    // Font families to use for all text, in order of preference. When
    // non-empty, the custom and monospace font files above are not used.
    static const std::vector<std::wstring>& FontFaces();
    // Font files in the game folder, loaded for this process only, that
    // provide FontFaces().
    static const std::vector<std::wstring>& FontFiles();
    static bool UseFontFaces();
    static int FontHeightIncrease();
    static int FontYSpacingBetweenLines();
    static int FontYTopPosDecrease();
    static int ProportionalLineWidth();
    static int MaxLineWidth();
    static int NumLinesWarnThreshold();

private:
    static inline bool _loaded = false;
    static inline bool _debugLogging;
    static inline bool _enableFontSubstitution;
    static inline bool _japaneseFontFallback;
    static inline bool _pillarboxedFullscreen;
    static inline bool _directX11Upscaling;
    static inline std::wstring _customFontFilename;
    static inline std::wstring _monospaceFontFilename;
    static inline std::vector<std::wstring> _fontFaces;
    static inline std::vector<std::wstring> _fontFiles;
    static inline int _fontHeightIncrease;
    static inline int _fontYSpacingBetweenLines;
    static inline int _fontYTopPosDecrease;
    static inline int _proportionalLineWidth;
    static inline int _maxLineWidth;
    static inline int _numLinesWarnThreshold;
};
