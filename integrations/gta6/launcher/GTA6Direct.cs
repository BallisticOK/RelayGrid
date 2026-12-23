using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Threading;
using System.Windows.Forms;

// Starts Tequila's engine straight into the game with the settings the launcher uses, and keeps saves
// in step through RelayGrid (sync before playing, play lock, sync after quitting).
//
// Settings: GTA6-Direct.env beside this exe (synced between machines), then GTA6-Direct.local.env
// (this machine only, not synced) for overrides. In values:
//   %TEQUILA%   the folder this exe is in
//   %GAMEROOT%  two folders up (...\Grand Theft Auto VI)
//   %NAME%      any environment variable, e.g. %APPDATA%
// Output goes to GTA6-Direct.log. On a machine with no shader cache it first runs prepare-shaders
// (GTA6_PREPARE_MODE=full|balanced|fast, default full); run it with --prepare-shaders to force that.
class GTA6Direct {
    static StreamWriter log;
    static string dir;

    static int Run(string exe, string args, bool wait) {
        var psi = new ProcessStartInfo(exe, args) {
            UseShellExecute = false, WorkingDirectory = dir, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true
        };
        var p = new Process { StartInfo = psi };
        p.OutputDataReceived += (s, e) => { if (e.Data != null) lock (log) log.WriteLine("[stdout] " + e.Data); };
        p.ErrorDataReceived += (s, e) => { if (e.Data != null) lock (log) log.WriteLine("[stderr] " + e.Data); };
        p.Start(); p.BeginOutputReadLine(); p.BeginErrorReadLine();
        if (!wait) return 0;
        p.WaitForExit();
        return p.ExitCode;
    }

    static string Expand(string v) {
        string gameRoot = Path.GetFullPath(Path.Combine(dir, @"..\.."));
        v = v.Replace("%TEQUILA%", dir).Replace("%GAMEROOT%", gameRoot);
        return Environment.ExpandEnvironmentVariables(v);
    }

    static void LoadEnv(string file, ref string args) {
        if (!File.Exists(file)) return;
        foreach (var raw in File.ReadAllLines(file, Encoding.UTF8)) {
            string line = raw.Trim();
            if (line.Length == 0 || line.StartsWith("#")) continue;
            int eq = line.IndexOf('=');
            if (eq <= 0) continue;
            string k = line.Substring(0, eq).Trim(), v = Expand(line.Substring(eq + 1).Trim());
            if (k == "ARGS") args = v; else Environment.SetEnvironmentVariable(k, v);
        }
    }

    // ---- RelayGrid ----
    static string SyncExe {
        get {
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string now = Path.Combine(local, @"RelayGrid\bin\RelayGrid.exe"), old = Path.Combine(local, @"GTA6Sync\bin\GTA6Sync.exe");
            return File.Exists(now) || !File.Exists(old) ? now : old;  // the old name, on a PC not updated to 3.0 yet
        }
    }

    static int Sync(string args, out string stdout) {
        stdout = "";
        var psi = new ProcessStartInfo(SyncExe, args) { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true };
        using (var p = Process.Start(psi)) {
            stdout = p.StandardOutput.ReadToEnd();
            p.WaitForExit();
            return p.ExitCode;
        }
    }

    // Runs work on a thread while showing a small status window; the work can update the text.
    static int WithSplash(string text, Func<Action<string>, int> work) {
        int code = 1;
        var form = new Form {
            FormBorderStyle = FormBorderStyle.None, StartPosition = FormStartPosition.CenterScreen, Size = new Size(460, 96),
            BackColor = Color.FromArgb(17, 26, 51), ForeColor = Color.White, TopMost = true, ShowInTaskbar = true, Text = "GTA VI"
        };
        var label = new Label { Text = text, Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleCenter, Font = new Font("Segoe UI", 11f) };
        form.Controls.Add(label);
        Action<string> set = t => { try { form.BeginInvoke((MethodInvoker)(() => label.Text = t)); } catch { } };
        form.Shown += (s, e) => new Thread(() => {
            try { code = work(set); } catch (Exception ex) { log.WriteLine("[direct] " + ex.Message); }
            form.BeginInvoke((MethodInvoker)form.Close);
        }) { IsBackground = true }.Start();
        Application.Run(form);
        return code;
    }

    static int SyncWithSplash(string text) {
        return WithSplash(text, set => { string ignored; return Sync("--once", out ignored); });
    }

    // A machine with no shader cache yet (e.g. the laptop's first launch) builds it first, as the
    // Tequila launcher's "Prepare Shaders" button does, so the game doesn't stutter while compiling.
    static bool NeedsShaders() {
        string cache = Environment.GetEnvironmentVariable("LARP_CACHE_DIR");
        if (string.IsNullOrEmpty(cache)) return false;
        string shaders = Path.Combine(cache, "shaders");
        try { return !Directory.Exists(shaders) || Directory.GetFiles(shaders, "*", SearchOption.AllDirectories).Length < 100; }
        catch { return false; }
    }

    static int PrepareShaders(string engine) {
        string mode = Environment.GetEnvironmentVariable("GTA6_PREPARE_MODE") ?? "full";
        log.WriteLine("[direct] preparing shaders (" + mode + ")");
        return WithSplash("Preparing shaders for this PC (first launch only)...", set => {
            var psi = new ProcessStartInfo(engine, "prepare-shaders --prepare-mode " + mode) {
                UseShellExecute = false, WorkingDirectory = dir, CreateNoWindow = true,
                RedirectStandardOutput = true, RedirectStandardError = true
            };
            var p = new Process { StartInfo = psi };
            p.OutputDataReceived += (s, e) => {
                if (e.Data == null) return;
                lock (log) log.WriteLine("[shaders] " + e.Data);
                if (e.Data.StartsWith("PROGRESS ")) {
                    string[] n = e.Data.Substring(9).Split('/');
                    long a, b;
                    if (n.Length == 2 && long.TryParse(n[0], out a) && long.TryParse(n[1], out b) && b > 0)
                        set(string.Format("Preparing shaders for this PC (first launch only)\n{0:N0} / {1:N0}  ({2}%)", a, b, a * 100 / b));
                }
            };
            p.ErrorDataReceived += (s, e) => { if (e.Data != null) lock (log) log.WriteLine("[shaders] " + e.Data); };
            p.Start(); p.BeginOutputReadLine(); p.BeginErrorReadLine();
            p.WaitForExit();
            return p.ExitCode;
        });
    }

    [STAThread]
    static int Main(string[] cli) {
        dir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        Application.EnableVisualStyles();
        string engine = Path.Combine(dir, "tequila.exe");
        string args = null;
        LoadEnv(Path.Combine(dir, "GTA6-Direct.env"), ref args);
        LoadEnv(Path.Combine(dir, "GTA6-Direct.local.env"), ref args);
        log = new StreamWriter(Path.Combine(dir, "GTA6-Direct.log"), false, new UTF8Encoding(false)) { AutoFlush = true };
        if (args == null) { MessageBox.Show("GTA6-Direct.env has no ARGS= line.", "GTA VI"); return 1; }

        bool sync = File.Exists(SyncExe);
        if (sync) {
            // Make sure the background sync app is running (it keeps the play lock alive while we play).
            if (Process.GetProcessesByName(Path.GetFileNameWithoutExtension(SyncExe)).Length == 0) Process.Start(SyncExe, "--agent");
            int r = SyncWithSplash("Syncing your saves...");
            log.WriteLine("[direct] pre-game sync exit " + r);
            if (r == 2) {
                var ans = MessageBox.Show("No sync server can be reached, so this machine may not have your latest saves.\n\nPlay anyway? Your saves will sync when a server is back.",
                    "GTA VI - offline", MessageBoxButtons.YesNo, MessageBoxIcon.Warning);
                if (ans != DialogResult.Yes) return 0;
            } else {
                string holder;
                if (Sync("--lock acquire --app \"GTA VI\"", out holder) == 3) {
                    var ans = MessageBox.Show("GTA VI looks like it's running on " + (holder == "" ? "another machine" : holder) + " right now.\n\n" +
                        "If you play on both at once, one machine's progress gets overwritten (the other copy is kept in the conflicts folder).\n\nPlay here anyway?",
                        "GTA VI - already playing elsewhere", MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2);
                    if (ans != DialogResult.Yes) return 0;
                    Sync("--lock force --app \"GTA VI\"", out holder);
                }
            }
        } else log.WriteLine("[direct] RelayGrid not installed; playing without sync");

        log.WriteLine("[direct] " + DateTime.Now.ToString("o") + " nvprofile");
        try { Run(engine, "nvprofile", true); } catch (Exception e) { log.WriteLine("[direct] nvprofile failed: " + e.Message); }
        if (NeedsShaders() || Array.IndexOf(cli, "--prepare-shaders") >= 0) log.WriteLine("[direct] prepare-shaders exit " + PrepareShaders(engine));
        log.WriteLine("[direct] Play: " + args);
        int code = Run(engine, args, true);
        log.WriteLine("[direct] exit 0x" + code.ToString("X8"));

        if (sync) {
            int r = SyncWithSplash("Syncing your progress...");
            string h;
            Sync("--lock release", out h);
            log.WriteLine("[direct] post-game sync exit " + r);
        }
        log.Close();
        return code;
    }
}
