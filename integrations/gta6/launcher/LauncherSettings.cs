using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

// Turns the settings saved by Tequila's own launcher (launcher-config.json) into what its Play button gives the
// engine: LARP_* variables and arguments. It is read at every start, so a change made there is used at the next one.
// The graphics options in settings.ini need nothing here: the engine reads that file itself.
// The names and values were recorded from launcher 0.5.2, by pressing Play with a stand-in for the engine.
static partial class LauncherSettings {
    const string Sunset = "bg=#07142b;bg-elevated=#0b1d3d;surface=#112954;surface-hover=#17376e;border=#1e3e78;border-strong=#3968b8;" +
        "fg=#f3f7ff;fg-muted=#a9c2e8;fg-subtle=#6d8cc0;accent=#ff74be;accent-fg=#07142b;ok=#5eead4;warn=#fbbf24;danger=#fb7185";

    // Known, but with nothing to pass on: marks of the launcher's own, and rt, which it always starts as "hardware".
    static readonly string[] Quiet = { "prewarmReviewed", "workersReviewed", "weatherFixReviewed", "consoleReviewed", "rt" };

    public static string ConfigFile(string dir) {
        string set = Environment.GetEnvironmentVariable("TEQUILA_LAUNCHER_CONFIG");
        if (!string.IsNullOrEmpty(set)) return set;
        if (File.Exists(Path.Combine(dir, "tequila-portable.txt"))) return Path.Combine(dir, "launcher-config.json");
        return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), @"app.tequila.launcher\launcher-config.json");
    }

    // The launcher may be saving it at this moment, so a file that can't be read is tried again.
    static Dictionary<string, object> Read(string file) {
        for (int i = 0; ; i++) {
            try {
                using (var f = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                using (var r = new StreamReader(f, Encoding.UTF8)) {
                    var d = new JavaScriptSerializer().DeserializeObject(r.ReadToEnd()) as Dictionary<string, object>;
                    if (d != null && Part(d, "launch").Count > 0) return d;
                    throw new InvalidDataException("no launch options in it");
                }
            } catch (Exception) { if (i >= 4) throw; Thread.Sleep(150); }
        }
    }

    static Dictionary<string, object> Part(Dictionary<string, object> d, string name) {
        object v;
        return d.TryGetValue(name, out v) && v is Dictionary<string, object> ? (Dictionary<string, object>)v : new Dictionary<string, object>();
    }

    static string Text(Dictionary<string, object> d, string name) {
        object v;
        return d.TryGetValue(name, out v) && v != null ? Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture).Trim() : "";
    }

    static void Set(string name, string value) { Environment.SetEnvironmentVariable(name, string.IsNullOrEmpty(value) ? null : value); }

    // Returns what to write in the log. Leaves everything as it was if the file isn't there or can't be read.
    public static string Apply(string dir, ref string args) {
        string file = ConfigFile(dir);
        if (!File.Exists(file)) return "no Tequila launcher settings on this PC; using GTA6-Direct.env";
        Dictionary<string, object> all;
        try { all = Read(file); }
        catch (Exception e) { return "the Tequila launcher's settings can't be read (" + e.Message + "); using GTA6-Direct.env"; }
        var o = Part(all, "launch"); var paths = Part(all, "paths"); var theme = Part(all, "theme");
        var seen = new HashSet<string>(Quiet);
        // An option that this version of the launcher doesn't have keeps the value from GTA6-Direct.env.
        Func<string, bool> has = k => { seen.Add(k); return o.ContainsKey(k); };
        Func<string, bool> on = k => Text(o, k) == "True";
        Action<string, string> value = (k, env) => { if (has(k)) { string v = Text(o, k); Set(env, v == "default" ? "" : v); } };
        Action<string, string> flag = (k, env) => { if (has(k)) Set(env, on(k) ? "1" : "0"); };
        Action<string, string> offOnly = (k, env) => { if (has(k)) Set(env, on(k) ? "" : "0"); };

        value("resolution", "LARP_RESOLUTION"); value("keptMipsMb", "LARP_KEPT_MIPS_MB"); value("texturePolicy", "LARP_TEXTURE_POLICY");
        value("rainBarriers", "LARP_RAIN_BARRIERS"); value("dlssPreset", "LARP_DLSS_PRESET"); value("mipBias", "LARP_MIP_BIAS");
        value("dsTriggerStrength", "LARP_DS_TRIGGER_STRENGTH"); value("dstorageCacheGb", "LARP_DSTORAGE_CACHE_GB"); value("prepareMode", "GTA6_PREPARE_MODE");
        flag("quadPrewarm", "LARP_QUAD_PREWARM"); flag("lazyPipelines", "LARP_LAZY_PIPELINES"); flag("perfOverlay", "LARP_PERF_OVERLAY");
        flag("ultrawide", "LARP_ULTRAWIDE"); flag("weatherFix", "LARP_WEATHER_FIX");
        offOnly("dsTriggers", "LARP_DS_TRIGGERS"); offOnly("dsHaptics", "LARP_DS_HAPTICS");
        if (has("dsLightbar")) Set("LARP_DS_LIGHTBAR", Text(o, "dsLightbar") == "dynamic" ? "" : Text(o, "dsLightbar"));
        if (has("vsync")) Set("LARP_VSYNC", on("vsync") ? "1" : "");
        if (has("allowTearing")) Set("LARP_NO_TEARING", on("allowTearing") ? "" : "1");

        if (has("ultimateEdition") | has("viceCityPack"))
            Set("LARP_OWNED", string.Join(",", new[] { on("ultimateEdition") ? "9PN4LLBR8RCH" : null, on("viceCityPack") ? "9PLVSSH8849X" : null }.Where(x => x != null)));

        if (has("dlssInt8")) {
            string mode = Text(o, "dlssInt8");
            if (mode == "off") mode = "";
            Set("LARP_DLSS_INT8", mode); Set("LARP_DLSS_INT8_DIR", mode == "" ? "" : Path.Combine(dir, "dlss-int8"));
        }
        if (has("useMfgUnlocker") | has("mfgUnlocker")) {
            string own = Text(o, "mfgUnlocker");
            Set("LARP_MFG_UNLOCKER", !on("useMfgUnlocker") ? "" : own != "" && File.Exists(own) ? own : Path.Combine(dir, @"mfg\MFGUnlocker.dll"));
        }

        if (has("cpuProfile") | has("subrenderWorkers") | has("asyncCompute")) {
            string profile = Text(o, "cpuProfile"), workers = Text(o, "subrenderWorkers");
            bool async = on("asyncCompute");
            if (profile == "auto") profile = AutoProfile();
            if (profile == "x3d" || profile == "hybrid_large") { workers = "8"; async = false; }
            else if (profile == "hybrid" || profile == "safe") { workers = "5"; async = true; }
            Set("LARP_SUBRENDER_WORKERS", workers == "" || workers == "0" ? "auto" : workers);
            Set("LARP_ASYNC_COMPUTE", async ? "" : "0");
        }

        string preset = Text(theme, "preset");
        if (preset != "") {
            var colours = Part(theme, "colors");
            var parts = new List<string> { preset };
            if (preset == "sunset") parts.AddRange(Sunset.Split(';').Where(x => !colours.ContainsKey(x.Substring(0, x.IndexOf('=')))));
            parts.AddRange(colours.OrderBy(x => x.Key, StringComparer.Ordinal).Select(x => x.Key + "=" + x.Value));
            Set("LARP_OVERLAY_THEME", string.Join(";", parts));
        }

        // Folders. A path that isn't there (moved, or an unplugged drive) must not stop the game from starting.
        string game = Text(paths, "gameDir");
        if (game != "" && File.Exists(Path.Combine(game, "game_scarlett_master.exe"))) Set("LARP_GAME_DIR", game);
        game = Environment.GetEnvironmentVariable("LARP_GAME_DIR") ?? Path.GetFullPath(Path.Combine(dir, @"..\..\game"));
        foreach (var x in new[] { new[] { "dataDir", "LARP_DATA_DIR" }, new[] { "cacheDir", "LARP_CACHE_DIR" }, new[] { "shaderReplace", "LARP_SHADER_REPLACE" } })
            if (Text(paths, x[0]) != "" && Directory.Exists(Text(paths, x[0]))) Set(x[1], Text(paths, x[0]));
        string keys = Text(paths, "bindings");
        if (paths.ContainsKey("bindings") && keys == "") keys = Path.Combine(game, "bindings.ini");
        if (keys != "" && (File.Exists(keys) || Text(paths, "bindings") == "")) Set("LARP_MNK_BINDINGS", keys);

        if (has("console") | has("streamBudget") | has("cardBudget") | has("skipIntro")) {
            string console = Text(o, "console"), stream = Text(o, "streamBudget"), card = Text(o, "cardBudget");
            args = "run \"" + Path.Combine(game, "game_scarlett_master.exe") + "\" --execute" + (console == "" ? "" : " --console " + console) +
                (stream == "" ? "" : " --stream-budget " + stream) + (card == "" ? "" : " --card-budget " + card) + " --" + (on("skipIntro") ? " -skipToIIS" : "");
        }

        string note = "settings from the Tequila launcher, saved " + File.GetLastWriteTime(file).ToString("yyyy-MM-dd HH:mm:ss");
        var unknown = o.Keys.Where(k => !seen.Contains(k)).ToArray();
        if (unknown.Length > 0) note += "; options this program doesn't know yet, NOT used: " + string.Join(", ", unknown);
        string engine = Text(paths, "larpExe");
        if (engine != "" && !string.Equals(engine, Path.Combine(dir, "tequila.exe"), StringComparison.OrdinalIgnoreCase)) note += "; the launcher starts another engine: " + engine;
        return note;
    }

    // As the launcher's "Auto": by the processor.
    static string AutoProfile() {
        string cpu = Convert.ToString(Microsoft.Win32.Registry.GetValue(@"HKEY_LOCAL_MACHINE\HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString", "")) ?? "";
        if (cpu.IndexOf("X3D", StringComparison.OrdinalIgnoreCase) >= 0) return "x3d";
        return cpu.IndexOf("Intel", StringComparison.OrdinalIgnoreCase) >= 0 && Environment.ProcessorCount >= 24 ? "hybrid_large" : "safe";
    }
}
