using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;

internal static class Launcher
{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CreateHardLink(string newName, string existingName, IntPtr reserved);

    private static string Digest(Stream stream)
    {
        using (var sha = SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
    }

    private static void Require(string file)
    {
        if (!File.Exists(file)) throw new FileNotFoundException("缺少文件：" + file + "\n请把三个补丁文件一起放在完整的游戏副本中。");
    }

    private static string DigestText(string text)
    {
        using (var input = new MemoryStream(Encoding.UTF8.GetBytes(text))) return Digest(input);
    }

    private static string Stamp(string path, bool largeArchive)
    {
        // XP3s are multi-GB game inputs; their companion signatures are hashed separately.
        if (largeArchive)
        {
            var info = new FileInfo(path);
            return info.Length + ":" + info.LastWriteTimeUtc.Ticks;
        }
        using (var input = File.OpenRead(path)) return Digest(input);
    }

    private static IEnumerable<string> GameFiles(string root)
    {
        foreach (string stem in new[] { "bgimage", "data", "evimage", "fgimage", "video", "voice" })
            foreach (string ext in new[] { ".xp3", ".xp3.sig" }) yield return stem + ext;
        foreach (string file in new[] { "lder.dll", "lder.dll.sig", "version.dll" }) yield return file;
        foreach (string name in new[] { "csvParser.dll", "extrans.dll", "fstat.dll", "kagexopt.dll", "krmovie.dll", "layerExBTOA.dll", "layerExDraw.dll", "layerExImage.dll", "layerExRaster.dll", "Mercuria.tpm", "savestruct.dll", "shrinkCopy.dll", "win32dialog.dll", "windowEx.dll", "wuvorbis.dll" })
            foreach (string ext in new[] { "", ".sig" }) yield return Path.Combine("plugin", name + ext);
        if (File.Exists(Path.Combine(root, "simhei.ttf"))) yield return "simhei.ttf";
    }

    // Check both membership and contents. In particular, an extra loose .ks or plugin
    // must not become visible to the engine even if the cache otherwise looks complete.
    private static bool MatchesTree(string runtime, IDictionary<string, string> files, ISet<string> dirs)
    {
        var pending = new Stack<string>();
        pending.Push("");
        int found = 0;
        try
        {
            while (pending.Count != 0)
            {
                string rel = pending.Pop();
                var folder = new DirectoryInfo(Path.Combine(runtime, rel));
                if ((folder.Attributes & FileAttributes.ReparsePoint) != 0) return false;
                foreach (var item in folder.EnumerateFileSystemInfos())
                {
                    string name = Path.Combine(rel, item.Name);
                    if ((item.Attributes & FileAttributes.ReparsePoint) != 0) return false;
                    if ((item.Attributes & FileAttributes.Directory) != 0)
                    {
                        if (!dirs.Contains(name)) return false;
                        pending.Push(name);
                    }
                    else
                    {
                        string expected;
                        if (!files.TryGetValue(name, out expected) || Stamp(item.FullName, IsXp3(name)) != expected) return false;
                        found++;
                    }
                }
            }
            return found == files.Count;
        }
        catch (IOException) { return false; }
        catch (UnauthorizedAccessException) { return false; }
    }

    private static bool IsXp3(string name) { return name.EndsWith(".xp3", StringComparison.OrdinalIgnoreCase); }

    private static string Prepare(string root, string cache, ZipArchive zip)
    {
        var files = new SortedDictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (var entry in zip.Entries)
            using (var stream = entry.Open()) files.Add(entry.FullName.Replace('/', '\\'), Digest(stream));
        var local = new List<string>(GameFiles(root));
        foreach (string file in local)
        {
            string source = Path.Combine(root, file);
            Require(source);
            files.Add(file, Stamp(source, IsXp3(file)));
        }
        var dirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var identity = new StringBuilder(Package.Sha256);
        foreach (var item in files)
        {
            identity.Append('\n').Append(item.Key).Append('|').Append(item.Value);
            string parent = Path.GetDirectoryName(item.Key);
            while (!String.IsNullOrEmpty(parent) && dirs.Add(parent)) parent = Path.GetDirectoryName(parent);
        }
        string prefix = Path.Combine(cache, DigestText(identity.ToString()).Substring(0, 24));
        string runtime = prefix;
        for (int i = 1; Directory.Exists(runtime) || File.Exists(runtime); i++)
        {
            if (Directory.Exists(runtime) && MatchesTree(runtime, files, dirs)) return runtime;
            runtime = prefix + "-" + i;
        }

        // Build a fresh sibling. Never edit or delete a published directory: a prior
        // instance (including a locale-relaunched child) may still be using it.
        string temp = Path.Combine(cache, "stage-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(temp);
        try
        {
            zip.ExtractToDirectory(temp);
            foreach (string file in local)
            {
                string source = Path.Combine(root, file), dest = Path.Combine(temp, file);
                Directory.CreateDirectory(Path.GetDirectoryName(dest));
                if (IsXp3(file) && CreateHardLink(dest, source, IntPtr.Zero)) continue;
                File.Copy(source, dest);
                File.SetAttributes(dest, FileAttributes.Normal);
            }
            if (!MatchesTree(temp, files, dirs)) throw new IOException("临时副本校验失败。请确认游戏文件完整后重试。");
            Directory.Move(temp, runtime);
            return runtime;
        }
        finally { if (Directory.Exists(temp)) Directory.Delete(temp, true); }
    }

    private static void Run(bool log)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string dat = Path.ChangeExtension(Application.ExecutablePath, ".dat");
        Require(dat);
        string key = DigestText(root.ToUpperInvariant()).Substring(0, 16);
        string cache = Path.Combine(Path.GetTempPath(), "MercuriaCHS", key);
        using (var mutex = new Mutex(false, @"Local\MercuriaCHS-" + key))
        {
            try { mutex.WaitOne(); } catch (AbandonedMutexException) { }
            try
            {
                string runtime;
                using (var input = File.OpenRead(dat))
                {
                    if (Digest(input) != Package.Sha256) throw new InvalidDataException("DAT 校验失败。请重新复制同一版本的 EXE 和 DAT。");
                    input.Position = 0;
                    using (var zip = new ZipArchive(input, ZipArchiveMode.Read)) runtime = Prepare(root, cache, zip);
                }
                string saves = Path.Combine(root, "savedata");
                Directory.CreateDirectory(saves);
                using (Process.Start(new ProcessStartInfo(Path.Combine(runtime, "Mercuria_loose.exe")) {
                    WorkingDirectory = runtime, UseShellExecute = false,
                    Arguments = "\"-datapath=" + saves.Replace('\\', '/') + "\"" + (log ? " -forcelog=yes" : "")
                })) { }
            }
            finally { mutex.ReleaseMutex(); }
        }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        try { Run(Array.IndexOf(args, "--log") >= 0); return 0; }
        catch (Exception ex)
        {
            MessageBox.Show(ex.Message, "Mercuria 汉化补丁", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
