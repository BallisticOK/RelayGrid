using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

// The same as LauncherSettings.cs for Slopy, a runner made from Tequila with a launcher of its own. Used when slopy.exe
// is beside this program. Follows build_for_adapter in Slopy's launcher (process/environment.rs, version 0.1.0).
static partial class LauncherSettings {
    static readonly string[] SlopyQuiet = {
        "rt", "autoMinimize", "autoRuntimes", "gameDisplayName",
        "gpuCrashAuto",  // the launcher counts crashes for this one; it can't be known here
    };

    public static string ApplySlopy(string dir, ref string args) {
        string file = Environment.GetEnvironmentVariable("SLOPY_LAUNCHER_CONFIG");
        if (string.IsNullOrEmpty(file)) file = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), @"app.slopy.launcher\launcher-config.json");
        if (!File.Exists(file)) return "no Slopy launcher settings on this PC; using GTA6-Direct.env";
        Dictionary<string, object> all;
        try { all = Read(file); }
        catch (Exception e) { return "the Slopy launcher's settings can't be read (" + e.Message + "); using GTA6-Direct.env"; }
        var o = Part(all, "launch"); var paths = Part(all, "paths"); var theme = Part(all, "theme");
        var seen = new HashSet<string>(SlopyQuiet);
        var notes = new List<string>();
        Func<string, bool> has = k => { seen.Add(k); return o.ContainsKey(k); };
        Func<string, bool> on = k => Text(o, k) == "True";
        // unless: the value for which the launcher passes nothing
        Action<string, string, string> value = (k, env, unless) => { if (has(k)) { string v = Text(o, k); Set(env, v == unless ? "" : v); } };
        Action<string, string> flag = (k, env) => { if (has(k)) Set(env, on(k) ? "1" : "0"); };
        Action<string, string> onOnly = (k, env) => { if (has(k)) Set(env, on(k) ? "1" : ""); };
        Action<string, string> offOnly = (k, env) => { if (has(k)) Set(env, on(k) ? "" : "0"); };

        // Folders. A path that isn't there must not stop the game from starting.
        string game = Text(paths, "gameDir");
        if (game != "" && File.Exists(Path.Combine(game, "game_scarlett_master.exe"))) Set("LARP_GAME_DIR", game);
        game = Environment.GetEnvironmentVariable("LARP_GAME_DIR") ?? Path.GetFullPath(Path.Combine(dir, @"..\..\game"));
        foreach (var x in new[] { new[] { "dataDir", "LARP_DATA_DIR" }, new[] { "cacheDir", "LARP_CACHE_DIR" }, new[] { "shaderReplace", "LARP_SHADER_REPLACE" }, new[] { "modsDir", "LARP_MODS_DIR" } })
            if (Text(paths, x[0]) != "" && Directory.Exists(Text(paths, x[0]))) Set(x[1], Text(paths, x[0]));
        string data = Environment.GetEnvironmentVariable("LARP_DATA_DIR") ?? "", keys = Text(paths, "bindings");
        if (keys == "" || !File.Exists(keys)) {
            keys = Path.Combine(game, "bindings.ini");
            if (!File.Exists(keys) && data != "" && File.Exists(Path.Combine(data, "bindings.ini"))) keys = Path.Combine(data, "bindings.ini");
        }
        Set("LARP_MNK_BINDINGS", keys);
        foreach (var x in new[] { new[] { "dlss", "nvngx_dlss.dll", "LARP_DLSS_PATH" }, new[] { "fsr", "amd_fidelityfx_loader_dx12.dll", "LARP_FSR_PATH" }, new[] { "xess", "libxess.dll", "LARP_XESS_PATH" } })
            Set(x[2], Runtime(dir, game, x[0], x[1]) ?? Path.Combine(dir, x[0]));
        Set("LARP_STREAMLINE_DIR", Runtime(dir, game, "streamline", "sl.interposer.dll"));

        Set("LARP_LOG", "info"); Set("NO_COLOR", "1"); Set("LARP_RT", "hardware");
        value("perfOverlay", "LARP_PERF_OVERLAY", "");
        value("resolution", "LARP_RESOLUTION", "default");
        if (has("ultrawide")) Set("LARP_ULTRAWIDE", on("ultrawide") && Text(o, "resolution") == "default" ? "1" : "0");
        value("rrPreset", "LARP_RR_PRESET", "auto"); value("dlssPreset", "LARP_DLSS_PRESET", "default");
        value("mipBias", "LARP_MIP_BIAS", ""); value("subrenderWorkers", "LARP_SUBRENDER_WORKERS", "0");
        value("gameLanguage", "LARP_GAME_LANGUAGE", "auto"); value("texturePolicy", "LARP_TEXTURE_POLICY", "off");
        value("keptMipsMb", "LARP_KEPT_MIPS_MB", ""); value("dstorageCacheGb", "LARP_DSTORAGE_CACHE_GB", "");
        value("gameDisplay", "LARP_DISPLAY", "last"); value("prepareMode", "GTA6_PREPARE_MODE", "");
        value("dsPs5Feel", "LARP_DS_PS5_FEEL", "auto"); value("dsHapticsGainDb", "LARP_HAPTICS_GAIN_DB", ""); value("dsSpeakerGainDb", "LARP_DS_SPEAKER_GAIN_DB", "");
        value("xboxLed", "LARP_XBOX_LED", "auto"); value("dsTriggerStrength", "LARP_DS_TRIGGER_STRENGTH", ""); value("dsLightbar", "LARP_DS_LIGHTBAR", "dynamic");
        flag("lazyPipelines", "LARP_LAZY_PIPELINES"); flag("weatherFix", "LARP_WEATHER_FIX"); flag("rainFix", "LARP_RAIN_FIX");
        onOnly("hidePipelineBanner", "LARP_HIDE_PIPELINE_BANNER"); onOnly("noLetterbox", "LARP_NO_LETTERBOX"); onOnly("vsync", "LARP_VSYNC");
        onOnly("dsHapticsLog", "LARP_HAPTICS_LOG"); onOnly("disableNativeMods", "LARP_NO_MODS"); onOnly("keepJobHooks", "LARP_MODS_KEEP_JOB_HOOKS"); onOnly("gpuCrashDiagnostics", "LARP_D3D12_DRED");
        offOnly("asyncCompute", "LARP_ASYNC_COMPUTE"); offOnly("dsTriggers", "LARP_DS_TRIGGERS"); offOnly("dsHaptics", "LARP_DS_HAPTICS");
        offOnly("dsSpeaker", "LARP_DS_SPEAKER"); offOnly("dsPoliceRadio", "LARP_DS_POLICE_RADIO");
        if (has("allowTearing")) Set("LARP_NO_TEARING", on("allowTearing") ? "" : "1");
        if (has("quadPrewarm")) {
            string v = Text(o, "quadPrewarm");  // auto: from 40 GB of memory
            Set("LARP_QUAD_PREWARM", v == "on" || (v != "off" && new Microsoft.VisualBasic.Devices.ComputerInfo().TotalPhysicalMemory >= 40UL << 30) ? "1" : "0");
        }
        if (has("steadierSound") && on("steadierSound")) { Set("LARP_AUDIO_BUFFER_MS", "150"); Set("LARP_AUDIO_MMCSS", "1"); }
        if (has("dsInput")) {
            string v = Text(o, "dsInput");
            if (v == "native") { Set("LARP_DUALSENSE", "native"); Set("LARP_DS_SDL", "0"); }
            if (v == "sdl") { Set("LARP_DUALSENSE", "auto"); Set("LARP_DS_SDL", "1"); }
        }
        if (has("ultimateEdition") | has("viceCityPack"))
            Set("LARP_OWNED", string.Join(",", new[] { on("ultimateEdition") ? "9PN4LLBR8RCH" : null, on("viceCityPack") ? "9PLVSSH8849X" : null }.Where(x => x != null)));
        if (has("dlssInt8")) {
            string mode = Text(o, "dlssInt8") == "off" ? "" : Text(o, "dlssInt8");
            Set("LARP_DLSS_INT8", mode);
            Set("LARP_DLSS_INT8_DIR", mode == "" ? "" : Runtime(dir, game, "dlss-int8", "dlssg_sm86.dll") ?? Path.Combine(dir, "dlss-int8"));
        }
        has("mfgUnlocker");  // the launcher loads it on RTX 20, 30 and 40 cards only
        if (has("useMfgUnlocker") && on("useMfgUnlocker")) notes.Add("the MFG unlocker is only loaded by Slopy's own launcher");
        Set("LARP_XESS_FG", XessRate(data));

        string preset = Text(theme, "preset");
        if (preset != "") Set("LARP_OVERLAY_THEME", string.Join(";", new[] { preset }.Concat(Part(theme, "colors").OrderBy(x => x.Key, StringComparer.Ordinal).Select(x => x.Key + "=" + x.Value))));

        if (has("console") | has("streamBudget") | has("cardBudget") | has("skipIntro")) {
            string console = Text(o, "console"), stream = Text(o, "streamBudget"), card = Text(o, "cardBudget");
            args = "run \"" + Path.Combine(game, "game_scarlett_master.exe") + "\" --execute" + (console == "" ? "" : " --console " + console) +
                (stream == "" ? "" : " --stream-budget " + stream) + (card == "" ? "" : " --card-budget " + card) + " --" + (on("skipIntro") ? " -skipToIIS" : "");
        }
        string note = "settings from the Slopy launcher, saved " + File.GetLastWriteTime(file).ToString("yyyy-MM-dd HH:mm:ss");
        var unknown = o.Keys.Where(k => !seen.Contains(k)).ToArray();
        if (unknown.Length > 0) notes.Add("options this program doesn't know yet, NOT used: " + string.Join(", ", unknown));
        return string.Join("; ", new[] { note }.Concat(notes));
    }

    static string Runtime(string dir, string game, string folder, string file) {
        return new[] { Path.Combine(dir, folder), Path.Combine(game, "bin", folder) }.FirstOrDefault(x => File.Exists(Path.Combine(x, file)));
    }

    // Intel's frame generation has to be asked for before the game starts. It is chosen in settings.ini.
    static string XessRate(string data) {
        try {
            string generator = "", rate = "";
            var file = Directory.GetFiles(data, "settings.ini", SearchOption.AllDirectories).Where(f => Path.GetDirectoryName(Path.GetDirectoryName(f)).TrimEnd('\\') == data.TrimEnd('\\')).OrderByDescending(File.GetLastWriteTimeUtc).FirstOrDefault();
            if (file == null) return "";
            foreach (string raw in File.ReadAllLines(file)) {
                int eq = raw.IndexOf('='); if (eq < 1) continue;
                string k = raw.Substring(0, eq).Trim(), v = raw.Substring(eq + 1).Trim();
                if (k == "frame_generator") generator = v; else if (k == "frame_generation") rate = v;
            }
            return generator == "xess" && (rate == "2x" || rate == "3x" || rate == "4x") ? rate.Substring(0, 1) : "";
        } catch { return ""; }
    }
}
