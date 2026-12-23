// Keeps the app up to date by itself. "update" in config.json is the path of a RelayGrid.exe, usually in a synced folder.
// When that one is newer, and no watched program runs, it is copied, tried with --check, and put in the place of this one.
// The old version (RelayGrid.old.exe --guard) starts the new one and watches it for a while; if it doesn't stay up, the old
// one takes its place back and that version is not tried again.
using System;
using System.Diagnostics;
using System.IO;
using System.Threading;

static class Updater {
    static string Bin { get { return Path.Combine(Program.Home, "bin"); } }
    static string Here { get { return Path.Combine(Bin, "RelayGrid.exe"); } }
    static string Next { get { return Path.Combine(Bin, "RelayGrid.next.exe"); } }
    static string Old { get { return Path.Combine(Bin, "RelayGrid.old.exe"); } }
    static string BadFile { get { return Path.Combine(Program.Home, "state", "update-failed.txt"); } }
    static DateTime looked = DateTime.MinValue;

    static Version VersionOf(string file) {
        var v = FileVersionInfo.GetVersionInfo(file);
        return v.FileDescription == "RelayGrid" ? new Version(v.FileMajorPart, v.FileMinorPart, v.FileBuildPart, v.FilePrivatePart) : new Version(0, 0);
    }

    static Process Run(string file, string args) {
        return Process.Start(new ProcessStartInfo(file, args) { UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = Program.Home });
    }

    // True when this process has to end, because the new version is about to start.
    public static bool Ready(Config c) {
        if ((DateTime.UtcNow - looked).TotalSeconds < 30) return false;
        looked = DateTime.UtcNow;
        if (string.IsNullOrEmpty(c.update)) return false;
        string from = Config.Expand(c.update), me = System.Reflection.Assembly.GetExecutingAssembly().Location;
        if (!from.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) || !File.Exists(from)) return false;
        if (!string.Equals(Path.GetFullPath(me), Path.GetFullPath(Here), StringComparison.OrdinalIgnoreCase)) return false;  // not the installed one
        Version now = VersionOf(me), then = VersionOf(from);
        if (then <= now || (File.Exists(BadFile) && File.ReadAllText(BadFile).Trim() == then.ToString())) return false;
        try {
            File.Copy(from, Next, true);
            using (var p = Run(Next, "--check")) {
                if (!p.WaitForExit(20000)) { p.Kill(); p.WaitForExit(5000); throw new Exception("it doesn't answer"); }
                if (p.ExitCode != 0) throw new Exception("it can't start here");
            }
            if (VersionOf(Next) != then) throw new Exception("the file changed meanwhile");
            if (File.Exists(Old)) File.Delete(Old);
            File.Move(Here, Old);  // Windows allows this for a program that runs
            try { File.Move(Next, Here); Run(Old, "--guard " + Process.GetCurrentProcess().Id).Dispose(); }
            catch { if (File.Exists(Here)) File.Delete(Here); File.Move(Old, Here); throw; }
            Log.Write("updating from " + now.ToString(3) + " to " + then.ToString(3));
            return true;
        } catch (Exception e) {
            Log.Write("version " + then.ToString(3) + " was not installed: " + e.Message);
            Failed(then);
            return false;
        } finally { try { if (File.Exists(Next)) File.Delete(Next); } catch { } }
    }

    static void Failed(Version v) { try { File.WriteAllText(BadFile, v.ToString()); } catch { } }

    // Runs as the old version, beside the new one.
    public static int Guard(int pid) {
        try { using (var p = Process.GetProcessById(pid)) if (!p.WaitForExit(30000)) p.Kill(); } catch (ArgumentException) { }  // it has ended already
        Version v = VersionOf(Here);
        bool good = false;
        try { using (var p = Run(Here, "--agent")) good = !p.WaitForExit(20000); } catch (Exception e) { Log.Write("the new version doesn't start: " + e.Message); }
        if (good) return 0;
        Log.Write("version " + v.ToString(3) + " did not stay up; going back to " + Program.Version);
        Failed(v);
        File.Copy(Old, Here, true);
        Run(Here, "--agent").Dispose();
        return 1;
    }
}
