using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text.RegularExpressions;
using VNTextPatch.Shared;
using VNTextPatch.Shared.Scripts;
using VNTextPatch.Shared.Util;

namespace VNTextPatch
{
    public static class Program
    {
        public static void Main(string[] args)
        {
            Console.OutputEncoding = System.Text.Encoding.UTF8;
            Options options = Options.Parse(args, out args);
            RuntimeConfig.Load();
            if (args.Length == 0)
            {
                PrintUsage();
                return;
            }

            try
            {
                string operation = args[0];
                switch (operation)
                {
                    case "extractlocal":
                        ExtractLocal(args, options);
                        break;

                    case "insertlocal":
                        InsertLocal(args, options);
                        break;

                    case "insertgdocs":
                        InsertGoogleDocs(args, options);
                        break;

                    case "splitchapters":
                        SplitChapters(args);
                        break;

                    case "mergechapters":
                        MergeChapters(args);
                        break;

                    default:
                        Console.WriteLine($"Unknown operation: {operation}");
                        PrintUsage();
                        break;
                }
            }
            catch (Exception ex)
            {
                // Keep the full diagnostic while validating game-specific script variants.
                // The release build historically printed only ex.Message, which hid the
                // failing SoftPal opcode/operand location and could still return success.
                Console.Error.WriteLine(ex.ToString());
                Environment.ExitCode = 1;
            }
        }

        private static void ExtractLocal(string[] args, Options options)
        {
            if (args.Length != 3)
            {
                PrintUsage();
                return;
            }

            string inputPath = Path.GetFullPath(args[1]);
            string textPath = Path.GetFullPath(args[2]);

            ScriptLocation inputLocation;
            if (!TryParseLocalPath(inputPath, options.Format, out inputLocation))
                return;

            if (inputLocation.ScriptName != null && IsChapterOutputPath(textPath))
            {
                Directory.CreateDirectory(textPath);
                string tempJson = Path.Combine(Path.GetTempPath(), "vntt-extract-" + Guid.NewGuid().ToString("N") + ".json");
                try
                {
                    ScriptLocation tempLocation = ScriptLocation.FromFilePath(tempJson);
                    Extracter chapterExtracter = new Extracter(inputLocation.Collection, tempLocation.Collection);
                    try
                    {
                        chapterExtracter.ExtractOne(inputLocation.ScriptName, tempLocation.ScriptName);
                        PrintExtractionStatistics(chapterExtracter.TotalLines, chapterExtracter.TotalCharacters);
                    }
                    finally
                    {
                        IDisposable textCollection = tempLocation.Collection as IDisposable;
                        textCollection?.Dispose();
                    }

                    JsonChapters.Split(tempJson, textPath);
                }
                finally
                {
                    if (File.Exists(tempJson))
                        File.Delete(tempJson);
                }

                CharacterNames.Save();
                return;
            }

            ScriptLocation textLocation = GetLocalTextScriptLocation(inputLocation, textPath);

            Extracter extracter = new Extracter(inputLocation.Collection, textLocation.Collection);
            try
            {
                
                if (inputLocation.ScriptName != null)
                    extracter.ExtractOne(inputLocation.ScriptName, textLocation.ScriptName);
                else
                    extracter.ExtractAll();

                PrintExtractionStatistics(extracter.TotalLines, extracter.TotalCharacters);
            }
            finally
            {
                IDisposable textCollection = textLocation.Collection as IDisposable;
                textCollection?.Dispose();

                if (textCollection is ExcelScriptCollection && extracter.TotalLines == 0)
                    File.Delete(textPath);
            }

            CharacterNames.Save();
        }

        private static void InsertLocal(string[] args, Options options)
        {
            if (args.Length != 4 && args.Length != 5)
            {
                PrintUsage();
                return;
            }

            string inputPath = Path.GetFullPath(args[1]);
            string textPath = Path.GetFullPath(args[2]);
            string outputPath = Path.GetFullPath(args[3]);
            string sjisExtPath = args.Length > 4 ? Path.GetFullPath(args[4]) : null;
            string chapterMergePath = null;

            ScriptLocation inputLocation;
            if (!TryParseLocalPath(inputPath, options.Format, out inputLocation))
                return;

            try
            {
                if (JsonChapters.IsChapterFolder(textPath))
                {
                    chapterMergePath = Path.Combine(Path.GetTempPath(), "vntt-chapters-" + Guid.NewGuid().ToString("N") + ".json");
                    JsonChapters.Merge(textPath, chapterMergePath);
                    textPath = chapterMergePath;
                }

                ScriptLocation textLocation = GetLocalTextScriptLocation(inputLocation, textPath);

                // With Softpal, a better default is the root directory of the game, not the output directory
                if (sjisExtPath == null)
                {
                    sjisExtPath = "sjis_ext.bin";
                    //                sjisExtPath = Path.Combine(inputLocation.ScriptName != null ? Path.GetDirectoryName(outputPath) : outputPath, "sjis_ext.bin");
                }

                try
                {
                    Inserter inserter;
                    if (inputLocation.ScriptName != null)
                    {
                        ScriptLocation outputLocation = ScriptLocation.FromFilePath(outputPath, options.Format);
                        inserter = new Inserter(inputLocation.Collection, textLocation.Collection, outputLocation.Collection);
                        inserter.InsertOne(inputLocation.ScriptName, textLocation.ScriptName, outputLocation.ScriptName);
                    }
                    else
                    {
                        FolderScriptCollection inputCollection = (FolderScriptCollection)inputLocation.Collection;
                        FolderScriptCollection outputCollection = new FolderScriptCollection(outputPath, options.Format, inputCollection.Extension);
                        inserter = new Inserter(inputCollection, textLocation.Collection, outputCollection);
                        inserter.InsertAll();
                    }

                    byte[] sjisExtContent = StringUtil.SjisTunnelEncoding.GetMappingTable();
                    if (sjisExtContent.Length > 0)
                        File.WriteAllBytes(sjisExtPath, sjisExtContent);
                    else if (File.Exists(sjisExtPath))
                        File.Delete(sjisExtPath);

                    WarnAboutUnknownTunneledCharacters(sjisExtContent);

                    if (inserter.Statistics != null)
                        PrintInsertionStatistics(inserter.Statistics);
                }
                finally
                {
                    IDisposable textCollection = textLocation.Collection as IDisposable;
                    textCollection?.Dispose();
                }
            }
            finally
            {
                if (chapterMergePath != null && File.Exists(chapterMergePath))
                    File.Delete(chapterMergePath);
            }
        }

        private static void SplitChapters(string[] args)
        {
            if (args.Length != 3)
            {
                PrintUsage();
                return;
            }

            JsonChapters.Split(Path.GetFullPath(args[1]), Path.GetFullPath(args[2]));
        }

        private static void MergeChapters(string[] args)
        {
            if (args.Length != 3)
            {
                PrintUsage();
                return;
            }

            JsonChapters.Merge(Path.GetFullPath(args[1]), Path.GetFullPath(args[2]));
        }

        private static void InsertGoogleDocs(string[] args, Options options)
        {
            if (args.Length != 4 && args.Length != 5)
            {
                PrintUsage();
                return;
            }

            string inputPath = Path.GetFullPath(args[1]);
            string spreadsheetId = args[2];
            string outputPath = Path.GetFullPath(args[3]);
            string sjisExtPath = args.Length > 4 ? Path.GetFullPath(args[4]) : null;

            ScriptLocation inputLocation;
            if (!TryParseLocalPath(inputPath, options.Format, out inputLocation))
                return;

            GoogleDocsScriptCollection textCollection = new GoogleDocsScriptCollection(spreadsheetId);

            // With Softpal, a better default is the root directory of the game, not the output directory
            if (sjisExtPath == null)
            {
                sjisExtPath = "sjis_ext.bin";
                //                sjisExtPath = Path.Combine(inputLocation.ScriptName != null ? Path.GetDirectoryName(outputPath) : outputPath, "sjis_ext.bin");
            }

            string textScriptName;

            Inserter inserter;
            if (inputLocation.ScriptName != null)
            {
                textScriptName = Path.GetFileNameWithoutExtension(inputPath);
                ScriptLocation outputLocation = ScriptLocation.FromFilePath(outputPath, options.Format);
                inserter = new Inserter(inputLocation.Collection, textCollection, outputLocation.Collection);
                inserter.InsertOne(inputLocation.ScriptName, textScriptName, outputLocation.ScriptName);
            }
            else
            {
                FolderScriptCollection inputCollection = (FolderScriptCollection)inputLocation.Collection;
                FolderScriptCollection outputCollection = new FolderScriptCollection(outputPath, options.Format, inputCollection.Extension);
                inserter = new Inserter(inputCollection, textCollection, outputCollection);
                inserter.InsertAll();
            }

            byte[] sjisExtContent = StringUtil.SjisTunnelEncoding.GetMappingTable();
            if (sjisExtContent.Length > 0)
                File.WriteAllBytes(sjisExtPath, sjisExtContent);
            else if (File.Exists(sjisExtPath))
                File.Delete(sjisExtPath);

            WarnAboutUnknownTunneledCharacters(sjisExtContent);

            if (inserter.Statistics != null)
                PrintInsertionStatistics(inserter.Statistics);
        }

        private static bool TryParseLocalPath(string path, string format, out ScriptLocation location)
        {
            location = new ScriptLocation();

            if (File.Exists(path))
            {
                location = ScriptLocation.FromFilePath(path, format);
                return true;
            }

            if (Directory.Exists(path))
            {
                string firstFilePath = Directory.EnumerateFiles(path, "*", SearchOption.AllDirectories).FirstOrDefault();
                if (firstFilePath == null)
                {
                    Console.WriteLine($"Folder {path} is empty");
                    return false;
                }
                IScriptCollection collection = new FolderScriptCollection(path, Path.GetExtension(firstFilePath), format);
                location = new ScriptLocation(collection, null);
                return true;
            }

            Console.WriteLine($"File/folder {path} does not exist");
            return false;
        }

        private static bool IsChapterOutputPath(string textPath)
        {
            if (Directory.Exists(textPath))
                return true;
            if (File.Exists(textPath))
                return false;
            return string.IsNullOrEmpty(Path.GetExtension(textPath));
        }

        private static ScriptLocation GetLocalTextScriptLocation(ScriptLocation inputLocation, string textPath)
        {
            if (Directory.Exists(textPath))
            {
                if (inputLocation.ScriptName != null)
                    throw new ArgumentException("Input path and script path must be of the same type (file or folder).");

                FolderScriptCollection collection = new FolderScriptCollection(textPath, ".json");
                return new ScriptLocation(collection, null);
            }

            switch (Path.GetExtension(textPath)?.ToLower())
            {
                case ".json":
                    if (inputLocation.ScriptName == null)
                        throw new ArgumentException("Input path and script path must be of the same type (file or folder).");

                    return ScriptLocation.FromFilePath(textPath);

                case ".xlsx":
                    ExcelScriptCollection collection = new ExcelScriptCollection(textPath);
                    string scriptName = inputLocation.ScriptName != null ? Path.GetFileNameWithoutExtension(inputLocation.ScriptName) : null;
                    return new ScriptLocation(collection, scriptName);

                default:
                    throw new ArgumentException("Script path must be a .json or .xlsx file or an existing folder");
            }
        }

        private static void PrintExtractionStatistics(int lines, int characters)
        {
            Console.WriteLine($"Total lines: {lines}");
            Console.WriteLine($"Total characters: {characters}");
        }

        private static void PrintInsertionStatistics(ILineStatistics statistics)
        {
            Console.WriteLine($"Total lines: {statistics.Total}");
            Console.WriteLine($"Translated:  {statistics.Translated,-10} ({(float)statistics.Translated / statistics.Total:P2})");
            Console.WriteLine($"Checked:     {statistics.Checked,-10} ({(float)statistics.Checked / statistics.Total:P2})");
            Console.WriteLine($"Edited:      {statistics.Edited,-10} ({(float)statistics.Edited / statistics.Total:P2})");
        }

        private static void WarnAboutUnknownTunneledCharacters(byte[] sjisExtContent)
        {
            if (sjisExtContent == null || sjisExtContent.Length == 0)
                return;

            HashSet<char> knownChars = new HashSet<char>
            {
                SharedConstants.MAP_UNICODE_1,
                SharedConstants.MAP_UNICODE_2,
                SharedConstants.MAP_UNICODE_3,
                SharedConstants.MAP_UNICODE_4,
                SharedConstants.MAP_UNICODE_5,
                SharedConstants.MAP_UNICODE_6,
                SharedConstants.MAP_UNICODE_7,
                SharedConstants.MAP_UNICODE_8,
            };

            List<char> unknownChars = new List<char>();
            for (int i = 0; i < sjisExtContent.Length; i += 2)
            {
                char c = (char)(sjisExtContent[i] | (sjisExtContent[i + 1] << 8));
                if (!knownChars.Contains(c))
                    unknownChars.Add(c);
            }

            if (unknownChars.Count > 0)
            {
                Console.WriteLine($"\u001b[93mWARNING: sjis_ext.bin contains {unknownChars.Count} character(s) not handled by MAP_SJIS constants:\u001b[0m");
                foreach (char c in unknownChars)
                    Console.WriteLine($"\u001b[93m  U+{(int)c:X4} '{c}'\u001b[0m");
            }
        }

        private static void PrintUsage()
        {
            string assemblyName = Assembly.GetExecutingAssembly().GetName().Name;
            Console.WriteLine($"Usage:");
            Console.WriteLine($"    {assemblyName} extractlocal infile|infolder scriptfile|scriptfolder|chapterfolder");
            Console.WriteLine($"    {assemblyName} insertlocal infile|infolder scriptfile|scriptfolder|chapterfolder outfile|outfolder");
            Console.WriteLine($"    {assemblyName} insertgdocs infile|infolder spreadsheetId outfile|outfolder");
            Console.WriteLine($"    {assemblyName} splitchapters script.json outfolder");
            Console.WriteLine($"    {assemblyName} mergechapters chapterfolder script.json");
        }

        private class Options
        {
            public static Options Parse(string[] args, out string[] unnamedArgs)
            {
                Options options = new Options();
                List<string> unnamedArgsList = new List<string>();
                foreach (string arg in args)
                {
                    Match match = Regex.Match(arg, @"--(?<name>\w+)=(?<value>.*)$");
                    if (!match.Success)
                    {
                        unnamedArgsList.Add(arg);
                        continue;
                    }

                    string name = match.Groups["name"].Value;
                    string value = match.Groups["value"].Value;
                    switch (name)
                    {
                        case "format":
                            options.Format = value;
                            break;
                        case "minStackCount":
                            IoExtensions.SoftpalMessageMinStackCount = int.Parse(value);
                            break;
                        case "disableNameColors":
                            IoExtensions.DisableNameColors = int.Parse(value);
                            break;
                    }
                }

                if (options.Format == null)
                {
                    options.Format = "softpal";
                }

                unnamedArgs = unnamedArgsList.ToArray();
                return options;
            }

            public string Format
            {
                get;
                private set;
            }
        }
    }
}
