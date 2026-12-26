using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading;
using System.Windows.Forms;

// Starts Tequila's engine (or Slopy's, when slopy.exe is beside this program) straight into the game with the settings the launcher uses, and keeps saves
// in step through RelayGrid (sync before playing, play lock, sync after quitting).
//
// Settings: GTA6-Direct.env beside this exe (synced between machines), then what is chosen in Tequila's own
// launcher on this machine (LauncherSettings.cs), then GTA6-Direct.local.env (this machine only, not synced)
// for overrides. "--show-settings FILE" writes the result to a file and starts nothing. In values:
//   %TEQUILA%   the folder this exe is in
//   %GAMEROOT%  two folders up (...\Grand Theft Auto VI)
//   %NAME%      any environment variable, e.g. %APPDATA%
// Output goes to GTA6-Direct.log. On a machine with no shader cache it first runs prepare-shaders
// (GTA6_PREPARE_MODE=full|balanced|fast, default full); run it with --prepare-shaders to force that.
//
// The loading screen (Splash.cs) is this same exe started with --splash. It is a process of its own so that
// all its memory, also on the graphics card, is free again once the game is up.
class GTA6Direct {
    static StreamWriter log;
    static string dir;

    static int Run(string exe, string args, Action<string> line = null, Action<int> started = null) {
        var psi = new ProcessStartInfo(exe, args) {
            UseShellExecute = false, WorkingDirectory = dir, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true
        };
        var p = new Process { StartInfo = psi };
        p.OutputDataReceived += (s, e) => { if (e.Data != null) lock (log) log.WriteLine("[stdout] " + e.Data); };
        p.ErrorDataReceived += (s, e) => { if (e.Data == null) return; lock (log) log.WriteLine("[stderr] " + e.Data); if (line != null) line(e.Data); };
        p.Start();
        if (started != null) started(p.Id);
        p.BeginOutputReadLine(); p.BeginErrorReadLine();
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
            string set = Environment.GetEnvironmentVariable("RELAYGRID_EXE");
            if (!string.IsNullOrEmpty(set)) return set;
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

    static int SyncOnce() { string ignored; return Sync("--once", out ignored); }

    // A machine with no shader cache yet (e.g. the laptop's first launch) builds it first, as the
    // Tequila launcher's "Prepare Shaders" button does, so the game doesn't stutter while compiling.
    static bool NeedsShaders() {
        string cache = Environment.GetEnvironmentVariable("LARP_CACHE_DIR");
        if (string.IsNullOrEmpty(cache)) return false;
        string shaders = Path.Combine(cache, "shaders");
        try { return !Directory.Exists(shaders) || Directory.GetFiles(shaders, "*", SearchOption.AllDirectories).Length < 100; }
        catch { return false; }
    }

    static int PrepareShaders(string engine, SplashLink splash) {
        string mode = Environment.GetEnvironmentVariable("GTA6_PREPARE_MODE") ?? "full";
        log.WriteLine("[direct] preparing shaders (" + mode + ")");
        splash.Send("text", "Preparing shaders");
        splash.Send("tip", "This only happens the first time on this PC. It can take a while, and makes the game run smoother.");
        var psi = new ProcessStartInfo(engine, "prepare-shaders --prepare-mode " + mode) {
            UseShellExecute = false, WorkingDirectory = dir, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true
        };
        var p = new Process { StartInfo = psi };
        p.OutputDataReceived += (s, e) => {
            if (e.Data == null) return;
            lock (log) log.WriteLine("[shaders] " + e.Data);
            if (!e.Data.StartsWith("PROGRESS ")) return;
            string[] n = e.Data.Substring(9).Split('/');
            long a, b;
            if (n.Length != 2 || !long.TryParse(n[0], out a) || !long.TryParse(n[1], out b) || b <= 0) return;
            splash.Send("text", string.Format("Preparing shaders  {0:N0} / {1:N0}", a, b));
            splash.Progress((double)a / b);
        };
        p.ErrorDataReceived += (s, e) => { if (e.Data != null) lock (log) log.WriteLine("[shaders] " + e.Data); };
        p.Start(); p.BeginOutputReadLine(); p.BeginErrorReadLine();
        p.WaitForExit();
        return p.ExitCode;
    }

    // Starts the game and takes the loading screen away when the engine reports its first frames.
    static int Play(string engine, string args, SplashLink splash) {
        int pid = 0, done = 0;
        Action finish = () => { if (Interlocked.Exchange(ref done, 1) == 0) splash.Send("done", pid.ToString()); };
        System.Threading.Timer late = null;
        splash.Send("text", "Starting Grand Theft Auto VI"); splash.Progress(.3);
        int code = Run(engine, args, line => {
            if (done != 0) return;
            if (line.Contains("host device: selected")) splash.Progress(.45);
            else if (line.Contains("D3D12 device made")) { splash.Send("text", "Loading Vice City"); splash.Progress(.7); }
            else if (line.Contains("frame interval: asked by the title")) { splash.Progress(.92); late.Change(12000, Timeout.Infinite); }
            else if (line.Contains("times between presents")) finish();
        }, id => {
            pid = id;
            splash.Send("game", id.ToString());
            late = new System.Threading.Timer(x => finish(), null, 90000, Timeout.Infinite);  // whatever happens, never stay in front for longer
        });
        finish();
        late.Dispose();
        return code;
    }

    [STAThread]
    static int Main(string[] cli) {
        dir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        if (cli.Length > 0 && cli[0] == "--splash") return Splash.Run(dir, cli);
        bool slopy = File.Exists(Path.Combine(dir, "slopy.exe"));  // Slopy: a runner made from Tequila, with its own launcher
        string engine = Path.Combine(dir, slopy ? "slopy.exe" : "tequila.exe");
        string args = null;
        LoadEnv(Path.Combine(dir, "GTA6-Direct.env"), ref args);
        string source = slopy ? LauncherSettings.ApplySlopy(dir, ref args) : LauncherSettings.Apply(dir, ref args);
        LoadEnv(Path.Combine(dir, "GTA6-Direct.local.env"), ref args);
        if (cli.Length > 1 && cli[0] == "--show-settings") {
            var all = new System.Collections.Generic.List<string>();
            foreach (System.Collections.DictionaryEntry e in Environment.GetEnvironmentVariables()) {
                string k = (string)e.Key;
                if (k.StartsWith("LARP_") || k.StartsWith("GTA6_") || k == "NO_COLOR") all.Add(k + "=" + e.Value);
            }
            all.Sort(StringComparer.Ordinal);
            all.Insert(0, "ARGS=" + args); all.Insert(0, "# " + source);
            File.WriteAllLines(cli[1], all.ToArray(), new UTF8Encoding(false));
            return 0;
        }
        log = new StreamWriter(Path.Combine(dir, "GTA6-Direct.log"), false, new UTF8Encoding(false)) { AutoFlush = true };
        log.WriteLine("[direct] " + source);
        if (args == null) { MessageBox.Show("GTA6-Direct.env has no ARGS= line.", "GTA VI"); return 1; }

        bool sync = File.Exists(SyncExe);
        int code;
        using (var splash = new SplashLink()) {
            if (sync) {
                // Make sure the background sync app is running (it keeps the play lock alive while we play).
                if (Process.GetProcessesByName(Path.GetFileNameWithoutExtension(SyncExe)).Length == 0) Process.Start(SyncExe, "--agent");
                splash.Send("text", "Syncing your saves"); splash.Progress(.12);
                int r = SyncOnce();
                log.WriteLine("[direct] pre-game sync exit " + r);
                if (r == 2) {
                    if (!splash.Ask("You're offline", "No sync server can be reached, so this machine may not have your latest saves. Your saves will sync when a server is back.",
                        "Play anyway", "Quit")) return 0;
                } else {
                    string holder;
                    if (Sync("--lock acquire --app \"GTA VI\"", out holder) == 3) {
                        if (!splash.Ask("Already playing on " + (holder == "" ? "another machine" : holder),
                            "If you play on both at once, one machine's progress gets overwritten. The other copy is kept in the conflicts folder.",
                            "Play here anyway", "Quit")) return 0;
                        Sync("--lock force --app \"GTA VI\"", out holder);
                    }
                }
            } else log.WriteLine("[direct] RelayGrid not installed; playing without sync");

            splash.Progress(.22);
            log.WriteLine("[direct] " + DateTime.Now.ToString("o") + " nvprofile");
            try { Run(engine, "nvprofile"); } catch (Exception e) { log.WriteLine("[direct] nvprofile failed: " + e.Message); }
            if (NeedsShaders() || Array.IndexOf(cli, "--prepare-shaders") >= 0) log.WriteLine("[direct] prepare-shaders exit " + PrepareShaders(engine, splash));
            log.WriteLine("[direct] Play: " + args);
            code = Play(engine, args, splash);
            log.WriteLine("[direct] exit 0x" + code.ToString("X8"));
        }

        if (sync) using (var splash = new SplashLink()) {
            splash.Send("text", "Saving your progress");
            splash.Send("tip", "Sending your saves to the sync servers. Leave the PC on until this screen closes.");
            splash.Progress(.6);
            int r = SyncOnce();
            string h;
            Sync("--lock release", out h);
            log.WriteLine("[direct] post-game sync exit " + r);
            if (r == 0) { splash.Progress(1); splash.Send("text", "Progress saved"); Thread.Sleep(900); }
            else {
                splash.Send("text", "Not synced yet");
                splash.Send("tip", "Your saves are safe on this PC, but could not be sent. RelayGrid keeps trying in the background.");
                Thread.Sleep(5000);
            }
            splash.Send("done", "0");
        }
        log.Close();
        return code;
    }
}

// The loading screen, seen from the launcher. If it can't be shown, everything goes on without it.
class SplashLink : IDisposable {
    Process p;
    StreamWriter to;

    public SplashLink() {
        try {
            var psi = new ProcessStartInfo(System.Reflection.Assembly.GetExecutingAssembly().Location, "--splash") {
                UseShellExecute = false, RedirectStandardInput = true, RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8 };
            p = Process.Start(psi);
            to = new StreamWriter(p.StandardInput.BaseStream, new UTF8Encoding(false)) { AutoFlush = true };
        } catch { p = null; }
    }

    public bool Send(string what, string value) {
        if (p == null) return false;
        try { lock (to) to.WriteLine(what + "|" + value); return true; } catch { return false; }
    }

    public void Progress(double v) { Send("progress", v.ToString(System.Globalization.CultureInfo.InvariantCulture)); }

    public bool Ask(string title, string text, string yes, string no) {
        string answer = Send("ask", title + "|" + text + "|" + yes + "|" + no) ? p.StandardOutput.ReadLine() : null;
        if (answer != null) return answer == "yes";
        return MessageBox.Show(text + "\n\n" + yes + "?", "GTA VI - " + title, MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
    }

    public void Dispose() { try { if (to != null) to.Close(); } catch { } }  // the screen closes when its input ends
}
