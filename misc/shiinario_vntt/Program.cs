using System.IO.Enumeration;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;
using OpenShiina.Archives;
using OpenShiina.Formats;
using OpenShiina.Game;
using OpenShiina.IO;

namespace ShiinaRioVntt;

internal static class Program
{
    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        WriteIndented = true,
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
        PropertyNameCaseInsensitive = true,
    };

    private static readonly Encoding Cp932 = Encoding.GetEncoding(
        932, EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback);

    public static int Main(string[] rawArgs)
    {
        try
        {
            Encoding.RegisterProvider(CodePagesEncodingProvider.Instance);
            var args = rawArgs.ToList();
            string? explicitScheme = TakeOption(args, "--scheme");
            ConfigureOpenShiinaData(TakeOption(args, "--openshiina"));

            if (args.Count == 0 || args[0] is "-h" or "--help" or "help")
            {
                Usage();
                return args.Count == 0 ? 2 : 0;
            }

            string command = args[0].ToLowerInvariant();
            args.RemoveAt(0);
            return command switch
            {
                "schemes" => ListSchemes(args),
                "detect" => DetectSchemes(args),
                "list" => ListArchive(args, explicitScheme),
                "extract-text" => ExtractText(args, explicitScheme),
                "to-vntt" => ToVntt(args),
                "from-vntt" => FromVntt(args),
                "repack-text" => RepackText(args, explicitScheme),
                "verify" => Verify(args, explicitScheme),
                "extract-media" => ExtractMedia(args, explicitScheme),
                _ => Fail($"Unknown command: {command}"),
            };
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"ERROR: {ex.Message}");
            return 1;
        }
    }

    private static void ConfigureOpenShiinaData(string? openshiinaOption)
    {
        string? root = openshiinaOption ?? Environment.GetEnvironmentVariable("OPENSHIINA_ROOT");
        if (!string.IsNullOrWhiteSpace(root))
        {
            root = Path.GetFullPath(root);
            string explicitData = Path.Combine(root, "src", "OpenShiina.Core", "Data");
            string directData = Path.Combine(root, FormatManager.SchemeFileName);
            if (File.Exists(Path.Combine(explicitData, FormatManager.SchemeFileName)))
                FormatManager.DataFolder = explicitData;
            else if (File.Exists(directData))
                FormatManager.DataFolder = root;
            else
                throw new FileNotFoundException(
                    $"OpenShiina {FormatManager.SchemeFileName} not found under: {root}");
        }
        else
        {
            string[] candidates =
            {
                AppContext.BaseDirectory,
                Directory.GetCurrentDirectory(),
                Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "..", "..", "..", "..", "..", "external", "OpenShiina", "src", "OpenShiina.Core", "Data")),
            };
            string? found = candidates.FirstOrDefault(dir =>
                File.Exists(Path.Combine(dir, FormatManager.SchemeFileName)));
            if (found == null)
            {
                throw new FileNotFoundException(
                    $"Could not locate {FormatManager.SchemeFileName}. Pass --openshiina <OpenShiina checkout> or set OPENSHIINA_ROOT.");
            }
            FormatManager.DataFolder = found;
        }

        _ = FormatManager.Instance;
        if (FormatManager.Instance.Schemes.Count == 0 && FormatManager.Instance.LoadErrors.Count > 0)
            throw new InvalidDataException(string.Join("; ", FormatManager.Instance.LoadErrors));
    }

    private static int ListSchemes(List<string> args)
    {
        string? filter = args.Count > 0 ? args[0] : null;
        var schemes = FormatManager.Instance.KnownSchemes
            .Where(s => filter == null ||
                        s.Name.Contains(filter, StringComparison.OrdinalIgnoreCase) ||
                        s.OriginalTitle.Contains(filter, StringComparison.OrdinalIgnoreCase))
            .OrderBy(s => s.Name, StringComparer.OrdinalIgnoreCase)
            .ToList();
        Console.WriteLine($"schemes={schemes.Count}");
        foreach (var s in schemes)
            Console.WriteLine($"{s.Name}\twarc={s.Version}\ttitle={s.OriginalTitle}");
        return 0;
    }

    private static int DetectSchemes(List<string> args)
    {
        Require(args, 1, "detect <game-folder>");
        string folder = Path.GetFullPath(args[0]);
        if (!Directory.Exists(folder))
            throw new DirectoryNotFoundException(folder);

        foreach (string war in Directory.EnumerateFiles(folder, "*.war", SearchOption.TopDirectoryOnly)
                     .OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
        {
            if (FormatManager.Instance.SchemeForArchive(war) is { } mapped)
                Console.WriteLine($"mapped\t{Path.GetFileName(war)}\t{mapped.Name}");
        }

        var candidates = SchemeDetector.Detect(folder);
        Console.WriteLine($"probed-candidates={candidates.Count}");
        foreach (var c in candidates)
            Console.WriteLine($"candidate\t{c.Name}\tright={c.Right}/{c.Tried}");
        return 0;
    }

    private static int ListArchive(List<string> args, string? explicitScheme)
    {
        Require(args, 1, "list <archive.war>");
        using var archive = OpenArchive(args[0], explicitScheme);
        Console.WriteLine($"scheme={archive.SchemeName} entries={archive.Entries.Count} warc={archive.Decoder.WarcVersion}");
        foreach (var entry in archive.Entries)
        {
            Console.WriteLine($"{entry.Name}\tsafe={MediaConverter.SafeFileName(entry.Name)}\tpacked={entry.IsPacked}\tsize={entry.Size}\tunpacked={entry.UnpackedSize}\tflags=0x{((WarcEntry)entry).Flags:X8}");
        }
        return 0;
    }

    private static int ExtractText(List<string> args, string? explicitScheme)
    {
        string archivePattern = TakeOption(args, "--archive-glob") ?? "*_T.WAR";
        Require(args, 2, "extract-text <game-folder-or-war> <work-folder> [--archive-glob *_T.WAR]");
        string archivePath = ResolveTextArchive(args[0], archivePattern);
        string work = Path.GetFullPath(args[1]);
        string raw = Path.Combine(work, "raw");
        Directory.CreateDirectory(raw);

        var manifest = new List<ManifestEntry>();
        string resolvedScheme;
        using (var archive = OpenArchive(archivePath, explicitScheme))
        {
            resolvedScheme = archive.SchemeName;
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var entry in archive.Entries.Where(e => e.Name.EndsWith(".TXT", StringComparison.OrdinalIgnoreCase)))
            {
                string safeName = MediaConverter.SafeFileName(entry.Name);
                if (!seen.Add(safeName))
                    throw new InvalidDataException($"Duplicate safe file name in archive: {safeName}");
                File.WriteAllBytes(Path.Combine(raw, safeName), WarcOpener.OpenEntry(archive, entry));
                manifest.Add(new ManifestEntry(entry.Name, safeName, entry.Size, entry.UnpackedSize, entry.IsPacked, ((WarcEntry)entry).Flags));
            }
        }
        if (manifest.Count == 0)
            throw new InvalidDataException($"No .TXT entries found in {archivePath}");

        Directory.CreateDirectory(work);
        File.WriteAllText(
            Path.Combine(work, "manifest.json"),
            JsonSerializer.Serialize(new Manifest(Path.GetFileName(archivePath), resolvedScheme, manifest), JsonOptions),
            new UTF8Encoding(false));
        Console.WriteLine($"archive={archivePath}");
        Console.WriteLine($"scheme={resolvedScheme}");
        Console.WriteLine($"raw={raw}");
        Console.WriteLine($"files={manifest.Count}");
        return 0;
    }

    private static int ToVntt(List<string> args)
    {
        Require(args, 2, "to-vntt <raw-folder> <vntt-folder>");
        string raw = Path.GetFullPath(args[0]);
        string vntt = Path.GetFullPath(args[1]);
        Directory.CreateDirectory(vntt);
        int files = 0, messages = 0;
        foreach (string path in Directory.EnumerateFiles(raw, "*.TXT", SearchOption.TopDirectoryOnly)
                     .OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
        {
            string sourceName = Path.GetFileName(path);
            var lines = ParseScript(File.ReadAllBytes(path));
            var entries = lines.Where(x => x.Kind == LineKind.Message)
                .Select(x => new VnttEntry
                {
                    Name = x.Speaker.Length == 0 ? null : x.Speaker,
                    Message = x.Text,
                }).ToList();
            string output = Path.Combine(vntt, Path.GetFileNameWithoutExtension(sourceName) + ".json");
            File.WriteAllText(output, JsonSerializer.Serialize(entries, JsonOptions), new UTF8Encoding(false));
            files++;
            messages += entries.Count;
        }
        Console.WriteLine($"vntt={vntt}");
        Console.WriteLine($"files={files} messages={messages}");
        return 0;
    }

    private static int FromVntt(List<string> args)
    {
        Require(args, 3, "from-vntt <raw-folder> <vntt-folder> <patched-raw-folder> [--tunnel-map path] [--default-tunnel] [--apply-names]");
        string raw = Path.GetFullPath(args[0]);
        string vntt = Path.GetFullPath(args[1]);
        string patched = Path.GetFullPath(args[2]);
        args.RemoveRange(0, 3);
        string? tunnelPath = TakeOption(args, "--tunnel-map");
        bool defaultTunnel = TakeFlag(args, "--default-tunnel");
        bool applyNames = TakeFlag(args, "--apply-names");
        if (args.Count != 0)
            throw new ArgumentException($"Unknown from-vntt option: {args[0]}");
        Directory.CreateDirectory(patched);

        TunnelEncoding? tunnel = null;
        if (tunnelPath != null)
        {
            tunnelPath = Path.GetFullPath(tunnelPath);
            tunnel = new TunnelEncoding(
                File.Exists(tunnelPath) ? File.ReadAllBytes(tunnelPath) : null,
                printableOnly: !defaultTunnel);
        }

        int files = 0, translated = 0;
        foreach (string path in Directory.EnumerateFiles(raw, "*.TXT", SearchOption.TopDirectoryOnly)
                     .OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
        {
            string sourceName = Path.GetFileName(path);
            string jsonPath = Path.Combine(vntt, Path.GetFileNameWithoutExtension(sourceName) + ".json");
            if (!File.Exists(jsonPath))
                throw new FileNotFoundException($"Missing VNTT JSON for {sourceName}: {jsonPath}");
            var entries = JsonSerializer.Deserialize<List<VnttEntry>>(File.ReadAllText(jsonPath), JsonOptions)
                          ?? throw new InvalidDataException($"Empty or invalid VNTT JSON: {jsonPath}");
            var lines = ParseScript(File.ReadAllBytes(path));
            var messages = lines.Where(x => x.Kind == LineKind.Message).ToList();
            if (entries.Count != messages.Count)
                throw new InvalidDataException($"{sourceName}: VNTT entries={entries.Count}, script messages={messages.Count}");

            var replacements = new Dictionary<int, string>();
            int messageIndex = 0;
            for (int i = 0; i < lines.Count; i++)
            {
                if (lines[i].Kind != LineKind.Message)
                    continue;
                VnttEntry entry = entries[messageIndex++];
                if (!string.IsNullOrEmpty(entry.Message))
                {
                    replacements[i] = entry.Message!;
                    translated++;
                }
                if (applyNames && lines[i].Speaker.Length > 0)
                {
                    string? name = entry.Name ?? entry.Names?.FirstOrDefault();
                    if (!string.IsNullOrEmpty(name))
                    {
                        for (int j = i - 1; j >= 0; j--)
                        {
                            if (lines[j].Kind == LineKind.Speaker)
                            {
                                replacements[j] = "【" + name + "】";
                                break;
                            }
                            if (lines[j].Kind == LineKind.Message)
                                break;
                        }
                    }
                }
            }

            var builder = new StringBuilder();
            for (int i = 0; i < lines.Count; i++)
                builder.Append(replacements.TryGetValue(i, out string? replacement) ? replacement : lines[i].Text).Append(lines[i].Ending);
            byte[] outputBytes;
            try
            {
                outputBytes = tunnel == null ? Cp932.GetBytes(builder.ToString()) : tunnel.GetBytes(builder.ToString());
            }
            catch (EncoderFallbackException ex)
            {
                throw new InvalidDataException(
                    $"{sourceName}: translation contains a character not representable in CP932; rerun with --tunnel-map <path> for VNTextProxy SJIS tunneling. {ex.Message}");
            }
            File.WriteAllBytes(Path.Combine(patched, sourceName), outputBytes);
            files++;
        }
        if (tunnel != null)
        {
            string? mapDir = Path.GetDirectoryName(tunnelPath!);
            if (!string.IsNullOrEmpty(mapDir))
                Directory.CreateDirectory(mapDir);
            File.WriteAllBytes(tunnelPath!, tunnel.GetMappingTable());
            Console.WriteLine($"sjis-map={tunnelPath} mappings={tunnel.Count} layout={(defaultTunnel ? "default" : "printable")}");
        }
        Console.WriteLine($"patched={patched}");
        Console.WriteLine($"files={files} translated-messages={translated}");
        return 0;
    }

    private static int RepackText(List<string> args, string? explicitScheme)
    {
        string archivePattern = TakeOption(args, "--archive-glob") ?? "*_T.WAR";
        Require(args, 3, "repack-text <game-folder-or-war> <work-or-patched-folder> <output.war>");
        string archivePath = ResolveTextArchive(args[0], archivePattern);
        string candidateFolder = Path.GetFullPath(args[1]);
        string nestedPatched = Path.Combine(candidateFolder, "patched-raw");
        string patched = Directory.Exists(nestedPatched) ? nestedPatched : candidateFolder;
        string output = Path.GetFullPath(args[2]);
        if (!Directory.Exists(patched))
            throw new DirectoryNotFoundException($"Missing patched raw folder: {patched}");
        if (string.Equals(Path.GetFullPath(archivePath), output, StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Output archive must not overwrite the original archive.");

        string? schemeHint = explicitScheme ?? ReadManifestScheme(candidateFolder);
        using var archive = OpenArchive(archivePath, schemeHint);
        int replaced = WarcPacker.Repack(archive, patched, output);
        Console.WriteLine($"scheme={archive.SchemeName}");
        Console.WriteLine($"output={output}");
        Console.WriteLine($"replaced={replaced}");
        return 0;
    }

    private static int Verify(List<string> args, string? explicitScheme)
    {
        Require(args, 3, "verify <original.war> <new.war> <patched-raw-folder>");
        string original = Path.GetFullPath(args[0]);
        string output = Path.GetFullPath(args[1]);
        string patched = Path.GetFullPath(args[2]);
        using var archive = OpenArchive(original, explicitScheme);
        List<string> wrong = WarcPacker.Verify(output, archive, patched);
        Console.WriteLine($"scheme={archive.SchemeName} checked={Directory.EnumerateFiles(patched, "*.TXT").Count()} mismatches={wrong.Count}");
        foreach (string item in wrong.Take(50))
            Console.WriteLine(item);
        if (wrong.Count > 0)
        {
            var scheme = FormatManager.Instance.GetScheme(archive.SchemeName)
                         ?? throw new InvalidOperationException($"Scheme not found: {archive.SchemeName}");
            using var outputView = new ArcView(output);
            using var outputArchive = WarcOpener.TryOpen(outputView, scheme)
                                      ?? throw new InvalidDataException($"Could not reopen {output} for diagnostics");
            foreach (var entry in outputArchive.Entries)
            {
                string safeName = MediaConverter.SafeFileName(entry.Name);
                string sourcePath = Path.Combine(patched, safeName);
                if (!File.Exists(sourcePath))
                    continue;
                byte[] expected = File.ReadAllBytes(sourcePath);
                byte[] actual = WarcOpener.OpenEntry(outputArchive, entry);
                int first = FirstDifference(expected, actual);
                if (first >= 0)
                    Console.WriteLine($"diff {entry.Name}: expected={expected.Length} actual={actual.Length} first=0x{first:X} expected=0x{ByteAt(expected, first):X2} actual=0x{ByteAt(actual, first):X2}");
            }
        }
        return wrong.Count == 0 ? 0 : 1;
    }

    private static int ExtractMedia(List<string> args, string? explicitScheme)
    {
        Require(args, 3, "extract-media <archive.war> <entry-pattern> <output-folder>");
        string archivePath = Path.GetFullPath(args[0]);
        string pattern = args[1];
        string outputDir = Path.GetFullPath(args[2]);
        Directory.CreateDirectory(outputDir);

        using var archive = OpenArchive(archivePath, explicitScheme);
        var matched = archive.Entries
            .Where(e => FileSystemName.MatchesSimpleExpression(pattern, e.Name, ignoreCase: true) ||
                        FileSystemName.MatchesSimpleExpression(pattern, MediaConverter.SafeFileName(e.Name), ignoreCase: true))
            .ToList();
        if (matched.Count == 0)
            throw new FileNotFoundException($"No entries matching '{pattern}' in {archivePath}");

        int written = 0;
        foreach (var entry in matched)
        {
            foreach (var (name, data) in MediaConverter.Convert(entry.Name, WarcOpener.OpenEntry(archive, entry)))
            {
                string outPath = MediaConverter.SafeOutputPath(outputDir, name);
                Directory.CreateDirectory(Path.GetDirectoryName(outPath)!);
                File.WriteAllBytes(outPath, data);
                Console.WriteLine($"{name}\t{data.Length}");
                written++;
            }
        }
        Console.WriteLine($"entries={matched.Count} outputs={written}");
        return 0;
    }

    private static string? ReadManifestScheme(string workFolder)
    {
        string manifestPath = Path.Combine(workFolder, "manifest.json");
        if (!File.Exists(manifestPath))
            return null;
        try
        {
            using var doc = JsonDocument.Parse(File.ReadAllText(manifestPath));
            if (doc.RootElement.TryGetProperty("Scheme", out var prop) && prop.ValueKind == JsonValueKind.String)
                return prop.GetString();
        }
        catch
        {
        }
        return null;
    }

    private static int FirstDifference(byte[] left, byte[] right)
    {
        int common = Math.Min(left.Length, right.Length);
        for (int i = 0; i < common; i++)
            if (left[i] != right[i])
                return i;
        return left.Length == right.Length ? -1 : common;
    }

    private static byte ByteAt(byte[] bytes, int index) => index >= 0 && index < bytes.Length ? bytes[index] : (byte)0;

    private static EncryptionScheme ResolveScheme(string archivePath, string? explicitScheme)
    {
        string fullPath = Path.GetFullPath(archivePath);
        if (!string.IsNullOrWhiteSpace(explicitScheme))
        {
            return FormatManager.Instance.GetScheme(explicitScheme)
                   ?? throw new InvalidOperationException($"Unknown scheme '{explicitScheme}'. Run 'schemes' to list valid names.");
        }

        if (FormatManager.Instance.SchemeForArchive(fullPath) is { } byArchive)
            return byArchive;

        string? folder = Path.GetDirectoryName(fullPath);
        if (!string.IsNullOrEmpty(folder) && Directory.Exists(folder))
        {
            var detected = SchemeDetector.Detect(folder);
            if (detected.Count == 1 && FormatManager.Instance.GetScheme(detected[0].Name) is { } unique)
                return unique;
            if (detected.Count > 1)
            {
                string names = string.Join(", ", detected.Select(c => $"\"{c.Name}\""));
                throw new InvalidOperationException(
                    $"Multiple schemes matched {folder}: {names}. Re-run with --scheme <name>.");
            }
        }

        throw new InvalidOperationException(
            $"Could not auto-detect encryption scheme for {fullPath}. Re-run with --scheme <name> (see 'schemes').");
    }

    private static WarcArchive OpenArchive(string path, string? explicitScheme)
    {
        string fullPath = Path.GetFullPath(path);
        var scheme = ResolveScheme(fullPath, explicitScheme);
        var view = new ArcView(fullPath);
        try
        {
            return WarcOpener.TryOpen(view, scheme)
                   ?? throw new InvalidDataException($"Could not open {fullPath} with scheme '{scheme.Name}'");
        }
        catch
        {
            view.Dispose();
            throw;
        }
    }

    private static string ResolveTextArchive(string pathOrFolder, string archivePattern)
    {
        string fullPath = Path.GetFullPath(pathOrFolder);
        if (File.Exists(fullPath))
            return fullPath;
        if (!Directory.Exists(fullPath))
            throw new FileNotFoundException($"Archive or game folder not found: {fullPath}");
        string[] matches = Directory.GetFiles(fullPath, archivePattern, SearchOption.TopDirectoryOnly);
        if (matches.Length == 0)
            throw new FileNotFoundException($"No '{archivePattern}' found in {fullPath}");
        if (matches.Length > 1)
            throw new InvalidOperationException($"More than one '{archivePattern}' found: {string.Join(", ", matches)}");
        return matches[0];
    }

    private static List<ScriptLine> ParseScript(byte[] data)
    {
        string text = data.Length >= 3 && data[0] == 0xEF && data[1] == 0xBB && data[2] == 0xBF
            ? Encoding.UTF8.GetString(data, 3, data.Length - 3)
            : Cp932.GetString(data);
        var lines = new List<ScriptLine>();
        string speaker = "";
        for (int start = 0; start < text.Length;)
        {
            int end = text.IndexOf('\n', start);
            end = end < 0 ? text.Length : end + 1;
            int textEnd = end;
            while (textEnd > start && text[textEnd - 1] is '\r' or '\n')
                textEnd--;
            string line = text[start..textEnd];
            string body = line.Trim();
            LineKind kind = body.Length == 0 || body[0] is ';' or '$'
                ? LineKind.Other
                : body[0] == '【' ? LineKind.Speaker : LineKind.Message;
            if (kind == LineKind.Speaker)
                speaker = SpeakerName(body);
            lines.Add(new ScriptLine(line, text[textEnd..end], kind, kind == LineKind.Message ? speaker : ""));
            if (kind == LineKind.Message)
                speaker = "";
            start = end;
        }
        if (text.Length == 0)
            lines.Add(new ScriptLine("", "", LineKind.Other, ""));
        return lines;
    }

    private static string SpeakerName(string body)
    {
        int close = body.IndexOf('】');
        return close > 1 ? body[1..close] : body[1..];
    }

    private static string? TakeOption(List<string> args, string name)
    {
        int index = args.IndexOf(name);
        if (index < 0)
            return null;
        if (index + 1 >= args.Count)
            throw new ArgumentException($"Missing value after {name}");
        string value = args[index + 1];
        args.RemoveAt(index + 1);
        args.RemoveAt(index);
        return value;
    }

    private static bool TakeFlag(List<string> args, string name)
    {
        int index = args.IndexOf(name);
        if (index < 0)
            return false;
        args.RemoveAt(index);
        return true;
    }

    private static void Require(List<string> args, int count, string usage)
    {
        if (args.Count < count)
            throw new ArgumentException($"Usage: {usage}");
    }

    private static int Fail(string message)
    {
        Console.Error.WriteLine(message);
        Usage();
        return 2;
    }

    private static void Usage()
    {
        Console.WriteLine("ShiinaRioVntt - ShiinaRio WARC text/media bridge for VNTranslationTools");
        Console.WriteLine("Global options:");
        Console.WriteLine("  --openshiina <dir>   OpenShiina checkout or folder containing Formats.Json (or OPENSHIINA_ROOT)");
        Console.WriteLine("  --scheme <name>      Explicit encryption scheme name (auto-detected when omitted)");
        Console.WriteLine("Commands:");
        Console.WriteLine("  schemes [filter]");
        Console.WriteLine("  detect <game-folder>");
        Console.WriteLine("  list <archive.war>");
        Console.WriteLine("  extract-text <game-folder-or-war> <work-folder> [--archive-glob *_T.WAR]");
        Console.WriteLine("  to-vntt <raw-folder> <vntt-folder>");
        Console.WriteLine("  from-vntt <raw-folder> <vntt-folder> <patched-raw-folder> [--tunnel-map path] [--default-tunnel] [--apply-names]");
        Console.WriteLine("  repack-text <game-folder-or-war> <work-or-patched-folder> <output.war> [--archive-glob *_T.WAR]");
        Console.WriteLine("  verify <original.war> <new.war> <patched-raw-folder>");
        Console.WriteLine("  extract-media <archive.war> <entry-pattern> <output-folder>");
    }

    private enum LineKind { Other, Speaker, Message }

    private sealed record ScriptLine(string Text, string Ending, LineKind Kind, string Speaker);

    private sealed class VnttEntry
    {
        [JsonPropertyName("name")]
        public string? Name { get; set; }

        [JsonPropertyName("names")]
        public List<string>? Names { get; set; }

        [JsonPropertyName("message")]
        public string? Message { get; set; }
    }

    private sealed record Manifest(string Archive, string Scheme, List<ManifestEntry> Entries);
    private sealed record ManifestEntry(string Name, string SafeName, uint StoredSize, uint UnpackedSize, bool Packed, uint Flags);

    /// <summary>
    /// CP932 SJIS tunnel encoder matching VNTextProxy:
    /// - printableOnly = true: low bytes 0x21..0x3F skipping ',' (for VNTextProxy built with PrintableSjisTunnel=true)
    /// - printableOnly = false: default VNTextProxy layout (low bytes 0x01..0x3F skipping '\t', '\n', '\r', ' ', ',')
    /// </summary>
    private sealed class TunnelEncoding
    {
        private static readonly byte[] PrintableAvoid = { (byte)',' };
        private static readonly byte[] DefaultAvoid = { (byte)'\t', (byte)'\n', (byte)'\r', (byte)' ', (byte)',' };

        private readonly int firstLowByte;
        private readonly byte[] avoidLowBytes;
        private readonly int lowBytesPerHighByte;
        private readonly Dictionary<char, char> map = new();

        public int Count => map.Count;

        public TunnelEncoding(byte[]? table, bool printableOnly)
        {
            firstLowByte = printableOnly ? 0x21 : 0x01;
            avoidLowBytes = printableOnly ? PrintableAvoid : DefaultAvoid;
            lowBytesPerHighByte = 0x40 - firstLowByte - avoidLowBytes.Length;

            if (table == null)
                return;
            if (table.Length % 2 != 0)
                throw new InvalidDataException("SJIS tunnel map must contain UTF-16LE code units");
            for (int i = 0; i < table.Length; i += 2)
                GetTunnelChar((char)(table[i] | (table[i + 1] << 8)));
        }

        public byte[] GetBytes(string text)
        {
            using var output = new MemoryStream();
            for (int i = 0; i < text.Length; i++)
            {
                char c = text[i];
                if (map.TryGetValue(c, out char tunnel))
                {
                    output.WriteByte((byte)(tunnel >> 8));
                    output.WriteByte((byte)tunnel);
                    continue;
                }
                try
                {
                    byte[] bytes = Cp932.GetBytes(new[] { c });
                    if (bytes.Length > 0 && bytes[0] < 0xF0)
                    {
                        output.Write(bytes);
                        continue;
                    }
                }
                catch (EncoderFallbackException)
                {
                }
                tunnel = GetTunnelChar(c);
                output.WriteByte((byte)(tunnel >> 8));
                output.WriteByte((byte)tunnel);
            }
            return output.ToArray();
        }

        public byte[] GetMappingTable()
        {
            byte[] table = new byte[map.Count * 2];
            int index = 0;
            foreach (char c in map.Keys)
            {
                table[index++] = (byte)c;
                table[index++] = (byte)(c >> 8);
            }
            return table;
        }

        private char GetTunnelChar(char original)
        {
            if (char.IsSurrogate(original))
                throw new NotSupportedException("SJIS tunnel does not support surrogate characters");
            if (map.TryGetValue(original, out char existing))
                return existing;
            int index = map.Count;
            if (index == 0x3B * lowBytesPerHighByte)
                throw new InvalidOperationException("SJIS tunnel limit exceeded");
            int highIndex = Math.DivRem(index, lowBytesPerHighByte, out int lowIndex);
            int high = highIndex < 0x1F ? 0x81 + highIndex : 0xE0 + highIndex - 0x1F;
            int low = firstLowByte + lowIndex;
            foreach (byte avoid in avoidLowBytes)
            {
                if (low >= avoid)
                    low++;
            }
            char tunnel = (char)((high << 8) | low);
            map[original] = tunnel;
            return tunnel;
        }
    }
}
