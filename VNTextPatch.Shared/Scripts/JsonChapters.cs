using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace VNTextPatch.Shared.Scripts
{
    public static class JsonChapters
    {
        public const string ManifestName = "chapters.json";

        // "００　共通ルート　０１" -> scenario/00_共通ルート/００　共通ルート　０１.json
        // The folder uses the same route layout as a VNTT script tree. The JSON file
        // itself stays a plain name/message array; the path is the chapter identity.
        private static readonly Regex ChapterHeading = new Regex(
            "^(?<index>[0-9\uFF10-\uFF19]+)[ \u3000]+(?<route>.+?)[ \u3000]+(?<scene>.+)$",
            RegexOptions.CultureInvariant | RegexOptions.Compiled);

        public static bool IsChapterFolder(string path)
        {
            return Directory.Exists(path) && File.Exists(Path.Combine(path, ManifestName));
        }

        public static void Split(string inputPath, string outputDirectory)
        {
            JArray entries = ReadArray(inputPath);
            if (entries.Count == 0)
                throw new InvalidDataException("Input JSON contains no lines.");

            List<ChapterGroup> groups = new List<ChapterGroup>();
            foreach (JToken token in entries)
            {
                JObject entry = token as JObject;
                if (entry == null)
                    throw new InvalidDataException("Each JSON line must be an object.");

                string chapter = ChapterOf(entry);
                if (groups.Count == 0 || groups[groups.Count - 1].Chapter != chapter)
                    groups.Add(new ChapterGroup(chapter));
                groups[groups.Count - 1].Lines.Add(entry);
            }

            bool anyChapter = false;
            foreach (ChapterGroup group in groups)
            {
                if (!string.IsNullOrEmpty(group.Chapter))
                {
                    anyChapter = true;
                    break;
                }
            }
            if (!anyChapter)
                throw new InvalidDataException("Input JSON has no chapter field. Re-extract the script with this VNTextPatch build.");

            Directory.CreateDirectory(outputDirectory);
            RemovePreviousOutput(outputDirectory);

            HashSet<string> usedPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            JArray manifestChapters = new JArray();
            for (int i = 0; i < groups.Count; i++)
            {
                string relativePath = RelativePathFor(groups[i].Chapter, i, usedPaths);
                JArray lines = WithoutChapter(groups[i].Lines);
                WriteToken(CombineInside(outputDirectory, relativePath), lines);
                manifestChapters.Add(new JObject
                {
                    ["file"] = relativePath,
                    ["chapter"] = groups[i].Chapter == null ? JValue.CreateNull() : new JValue(groups[i].Chapter),
                    ["lines"] = lines.Count
                });
            }

            JObject manifest = new JObject
            {
                ["sourceLines"] = entries.Count,
                ["chapters"] = manifestChapters
            };
            WriteToken(Path.Combine(outputDirectory, ManifestName), manifest);
            Console.WriteLine($"Split {entries.Count} lines into {groups.Count} chapter files under {outputDirectory}");
        }

        public static void Merge(string inputDirectory, string outputPath)
        {
            string manifestPath = Path.Combine(inputDirectory, ManifestName);
            if (!File.Exists(manifestPath))
                throw new FileNotFoundException("Chapter manifest not found: " + manifestPath);

            JObject manifest = ReadObject(manifestPath);
            JArray chapters = manifest["chapters"] as JArray;
            if (chapters == null || chapters.Count == 0)
                throw new InvalidDataException("Chapter manifest does not list any chapters.");

            JArray merged = new JArray();
            foreach (JToken item in chapters)
            {
                string relativePath = (string)item["file"];
                string fullPath = ResolveChapterFile(inputDirectory, relativePath);
                string chapter = item["chapter"] == null || item["chapter"].Type == JTokenType.Null
                    ? null
                    : (string)item["chapter"];
                int expectedLines = item["lines"] != null && item["lines"].Type == JTokenType.Integer
                    ? (int)item["lines"]
                    : -1;

                JArray lines = ReadArray(fullPath);
                if (expectedLines >= 0 && lines.Count != expectedLines)
                    throw new InvalidDataException($"Chapter file {relativePath} has {lines.Count} lines; manifest expects {expectedLines}.");

                foreach (JToken line in lines)
                {
                    JObject entry = line as JObject;
                    if (entry == null)
                        throw new InvalidDataException($"Chapter file {relativePath} contains a non-object line.");

                    string lineChapter = ChapterOf(entry);
                    if (lineChapter != null && lineChapter != chapter)
                        throw new InvalidDataException($"Chapter file {relativePath} contains line chapter \"{lineChapter}\", expected \"{chapter}\".");

                    merged.Add(entry);
                }
            }

            JToken sourceLines = manifest["sourceLines"];
            if (sourceLines != null && sourceLines.Type == JTokenType.Integer && (int)sourceLines != merged.Count)
            {
                Console.WriteLine($"\u001b[93mWarning: merged {merged.Count} lines; manifest sourceLines is {(int)sourceLines}.\u001b[0m");
            }

            string outputDirectory = Path.GetDirectoryName(outputPath);
            if (!string.IsNullOrEmpty(outputDirectory))
                Directory.CreateDirectory(outputDirectory);
            WriteToken(outputPath, merged);
            Console.WriteLine($"Merged {chapters.Count} chapters, {merged.Count} lines into {outputPath}");
        }

        private static string RelativePathFor(string chapter, int index, HashSet<string> usedPaths)
        {
            string relative;
            Match match = string.IsNullOrEmpty(chapter) ? Match.Empty : ChapterHeading.Match(chapter);
            if (match.Success)
            {
                string routeIndex = ToAsciiDigits(match.Groups["index"].Value);
                string routeName = SanitizeSegment(match.Groups["route"].Value);
                string fileName = SanitizeSegment(chapter) + ".json";
                relative = "scenario/" + routeIndex + "_" + routeName + "/" + fileName;
            }
            else
            {
                string name = string.IsNullOrEmpty(chapter) ? "未分類" : SanitizeSegment(chapter);
                relative = "scenario/未分類/" + (index + 1).ToString("D3") + "_" + name + ".json";
            }

            string unique = relative;
            int suffix = 2;
            while (!usedPaths.Add(unique))
            {
                unique = relative.Substring(0, relative.Length - ".json".Length) + "_" + suffix.ToString() + ".json";
                suffix++;
            }
            return unique;
        }

        private static string ToAsciiDigits(string value)
        {
            StringBuilder builder = new StringBuilder(value.Length);
            foreach (char c in value)
            {
                if (c >= '\uFF10' && c <= '\uFF19')
                    builder.Append((char)(c - 0xFEE0));
                else
                    builder.Append(c);
            }
            return builder.ToString();
        }

        private static string SanitizeSegment(string value)
        {
            char[] invalid = Path.GetInvalidFileNameChars();
            StringBuilder builder = new StringBuilder(value.Length);
            foreach (char c in value)
            {
                if (c < ' ' || Array.IndexOf(invalid, c) >= 0)
                    builder.Append('_');
                else
                    builder.Append(c);
            }

            string text = builder.ToString().Trim().TrimEnd('.');
            return text.Length == 0 ? "_" : text;
        }

        private static JArray WithoutChapter(JArray lines)
        {
            JArray copy = new JArray();
            foreach (JToken token in lines)
            {
                JObject entry = (JObject)token.DeepClone();
                entry.Remove("chapter");
                copy.Add(entry);
            }
            return copy;
        }

        private static void RemovePreviousOutput(string outputDirectory)
        {
            string manifestPath = Path.Combine(outputDirectory, ManifestName);
            if (File.Exists(manifestPath))
            {
                try
                {
                    JObject manifest = ReadObject(manifestPath);
                    JArray chapters = manifest["chapters"] as JArray;
                    if (chapters != null)
                    {
                        foreach (JToken item in chapters)
                        {
                            string relativePath = (string)item["file"];
                            string fullPath;
                            try
                            {
                                fullPath = ResolveChapterFile(outputDirectory, relativePath);
                            }
                            catch (InvalidDataException)
                            {
                                continue;
                            }

                            if (File.Exists(fullPath))
                                File.Delete(fullPath);
                        }
                    }
                }
                catch (Exception ex) when (ex is JsonException || ex is InvalidDataException)
                {
                }

                File.Delete(manifestPath);
            }

            foreach (string existing in Directory.EnumerateFiles(outputDirectory, "*.json"))
            {
                if (Regex.IsMatch(Path.GetFileName(existing), @"^\d+\.json$", RegexOptions.IgnoreCase))
                    File.Delete(existing);
            }

            RemoveEmptyDirectories(Path.Combine(outputDirectory, "scenario"));
        }

        private static void RemoveEmptyDirectories(string directory)
        {
            if (!Directory.Exists(directory))
                return;

            foreach (string child in Directory.EnumerateDirectories(directory))
                RemoveEmptyDirectories(child);

            if (Directory.GetFiles(directory).Length == 0 && Directory.GetDirectories(directory).Length == 0)
                Directory.Delete(directory);
        }

        private static string ResolveChapterFile(string root, string relativePath)
        {
            if (string.IsNullOrWhiteSpace(relativePath))
                throw new InvalidDataException("Chapter manifest file name is empty.");

            string normalized = relativePath.Replace('/', Path.DirectorySeparatorChar).Replace('\\', Path.DirectorySeparatorChar);
            if (Path.IsPathRooted(normalized))
                throw new InvalidDataException("Chapter manifest file must be a relative path: " + relativePath);

            string[] parts = normalized.Split(Path.DirectorySeparatorChar);
            foreach (string part in parts)
            {
                if (part.Length == 0 || part == "." || part == "..")
                    throw new InvalidDataException("Chapter manifest file must stay inside the chapter folder: " + relativePath);
            }

            if (!normalized.EndsWith(".json", StringComparison.OrdinalIgnoreCase) ||
                Path.GetFileName(normalized).Equals(ManifestName, StringComparison.OrdinalIgnoreCase))
            {
                throw new InvalidDataException("Chapter manifest file must be a chapter .json: " + relativePath);
            }

            string rootFull = Path.GetFullPath(root);
            string full = Path.GetFullPath(Path.Combine(rootFull, normalized));
            string rootPrefix = rootFull.TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
            if (!full.StartsWith(rootPrefix, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("Chapter manifest file must stay inside the chapter folder: " + relativePath);

            return full;
        }

        private static string CombineInside(string root, string relativePath)
        {
            string full = ResolveChapterFile(root, relativePath);
            Directory.CreateDirectory(Path.GetDirectoryName(full));
            return full;
        }

        private static string ChapterOf(JObject entry)
        {
            JToken chapter = entry["chapter"];
            if (chapter == null || chapter.Type == JTokenType.Null || chapter.Type != JTokenType.String)
                return null;
            string text = (string)chapter;
            return string.IsNullOrEmpty(text) ? null : text;
        }

        private static JArray ReadArray(string path)
        {
            JToken token = ReadToken(path);
            JArray array = token as JArray;
            if (array == null)
                throw new InvalidDataException(path + " is not a JSON array.");
            return array;
        }

        private static JObject ReadObject(string path)
        {
            JToken token = ReadToken(path);
            JObject obj = token as JObject;
            if (obj == null)
                throw new InvalidDataException(path + " is not a JSON object.");
            return obj;
        }

        private static JToken ReadToken(string path)
        {
            using (StreamReader reader = new StreamReader(path))
            using (JsonTextReader json = new JsonTextReader(reader))
            {
                return JToken.ReadFrom(json);
            }
        }

        private static void WriteToken(string path, JToken token)
        {
            using (Stream stream = File.Open(path, FileMode.Create, FileAccess.Write))
            using (StreamWriter writer = new StreamWriter(stream))
            using (JsonTextWriter json = new JsonTextWriter(writer) { Formatting = Formatting.Indented })
            {
                token.WriteTo(json);
            }
        }

        private sealed class ChapterGroup
        {
            public ChapterGroup(string chapter)
            {
                Chapter = chapter;
                Lines = new JArray();
            }

            public string Chapter { get; }
            public JArray Lines { get; }
        }
    }
}
