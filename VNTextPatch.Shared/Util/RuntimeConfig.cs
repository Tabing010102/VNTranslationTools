using System;
using System.IO;
using System.Linq;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace VNTextPatch.Shared.Util
{
    /// <summary>
    /// Runtime configuration loaded from VNTranslationToolsConstants.json
    /// Call RuntimeConfig.Load() early in Main() before accessing any values.
    /// </summary>
    public static class RuntimeConfig
    {
        private static bool _loaded = false;

        public static bool DebugLogging { get; private set; }
        public static string CustomFontFilename { get; private set; }
        public static string MonospaceFontFilename { get; private set; }
        // Font families to measure text with, in order of preference. When
        // non-empty, the custom and monospace font files above are not used.
        public static string[] FontFaces { get; private set; }
        // Font files in the current directory, loaded for this process only,
        // that provide FontFaces.
        public static string[] FontFiles { get; private set; }
        public static bool UseFontFaces => FontFaces.Length > 0;
        public static int FontHeightIncrease { get; private set; }
        public static int FontYSpacingBetweenLines { get; private set; }
        public static int FontYTopPosDecrease { get; private set; }
        public static int ProportionalLineWidth { get; private set; }
        public static int MaxLineWidth { get; private set; }
        public static int NumLinesWarnThreshold { get; private set; }

        public static void Load()
        {
            if (_loaded)
                return;

            const string configFileName = SharedConstants.RUNTIME_CONFIG_FILENAME;

            if (!File.Exists(configFileName))
            {
                Console.Error.WriteLine($"Error: Configuration file not found: {configFileName}");
                Console.Error.WriteLine("Please ensure VNTranslationToolsConstants.json is in the current directory.");
                Environment.Exit(1);
            }

            string json;
            try
            {
                json = File.ReadAllText(configFileName);
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"Error: Failed to read configuration file: {configFileName}");
                Console.Error.WriteLine($"Details: {ex.Message}");
                Environment.Exit(1);
                return;
            }

            ConfigData config;
            try
            {
                config = JsonConvert.DeserializeObject<ConfigData>(json);
            }
            catch (JsonException ex)
            {
                Console.Error.WriteLine($"Error: Failed to parse configuration file: {configFileName}");
                Console.Error.WriteLine($"Details: {ex.Message}");
                Environment.Exit(1);
                return;
            }

            if (config == null)
            {
                Console.Error.WriteLine($"Error: Configuration file is empty or invalid: {configFileName}");
                Environment.Exit(1);
                return;
            }

            DebugLogging = config.debugLogging;
            FontFaces = ReadStringList(config.fontFaces, "fontFaces");
            FontFiles = ReadStringList(config.fontFiles, "fontFiles");
            if (FontFaces.Length == 0)
            {
                CustomFontFilename = config.customFontFilename ?? throw new InvalidDataException("customFontFilename is required");
                MonospaceFontFilename = config.monospaceFontFilename ?? throw new InvalidDataException("monospaceFontFilename is required");
            }
            else
            {
                CustomFontFilename = config.customFontFilename;
                MonospaceFontFilename = config.monospaceFontFilename;
            }
            FontHeightIncrease = config.fontHeightIncrease;
            FontYSpacingBetweenLines = config.fontYSpacingBetweenLines;
            FontYTopPosDecrease = config.fontYTopPosDecrease;
            ProportionalLineWidth = config.proportionalLineWidth;
            MaxLineWidth = config.maxLineWidth;
            NumLinesWarnThreshold = config.numLinesWarnThreshold;

            _loaded = true;
        }

        // Accepts a single string or an array of strings.
        private static string[] ReadStringList(JToken value, string key)
        {
            if (value == null || value.Type == JTokenType.Null)
                return new string[0];
            if (value.Type == JTokenType.String)
                return new[] { (string)value };
            if (value.Type == JTokenType.Array)
                return value.Select(item => (string)item).Where(item => !string.IsNullOrEmpty(item)).ToArray();
            throw new InvalidDataException($"{key} must be a string or an array of strings");
        }

        private class ConfigData
        {
            public bool debugLogging { get; set; }
            public string customFontFilename { get; set; }
            public string monospaceFontFilename { get; set; }
            public JToken fontFaces { get; set; }
            public JToken fontFiles { get; set; }
            public int fontHeightIncrease { get; set; }
            public int fontYSpacingBetweenLines { get; set; }
            public int fontYTopPosDecrease { get; set; }
            public int proportionalLineWidth { get; set; }
            public int maxLineWidth { get; set; }
            public int numLinesWarnThreshold { get; set; }
        }
    }
}
