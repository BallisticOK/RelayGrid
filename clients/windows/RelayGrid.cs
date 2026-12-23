// RelayGrid for Windows: keeps folders in step between PCs through one or more RelayGrid servers.
//
//   RelayGrid.exe                    tray app; the first time, a setup window
//   RelayGrid.exe --once             one full sync, then exit (exit 0 ok, 2 server unreachable, 1 error)
//   RelayGrid.exe --lock acquire|force|release [--app NAME]   (exit 0 ok, 3 held by another machine, 2 unreachable)
//   RelayGrid.exe --install [--servers URL,URL] [--token TOKEN] [--device NAME] [--space id=PATH]... [--profile FILE]
//   RelayGrid.exe --uninstall
//
// Sync model: for every file there is a base (the version last synced, kept in state\<space>.json),
// the local file and the server's file. Whichever side changed since the base wins; if both changed,
// the newer one wins and the other is kept in %LOCALAPPDATA%\RelayGrid\conflicts. The server also keeps
// older versions. With several servers one is in charge; when it goes away a copy takes over and this
// app moves to it. While a watched program runs on this machine, incoming changes to its folders wait
// until it quits (LocalDashboard.cs: the dashboard on this PC), and with "pause" nothing at all is synced until then. Settings: docs/configuration.md. Build: build.cmd.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("RelayGrid")]
[assembly: AssemblyVersion("3.8.0.0")]
[assembly: AssemblyFileVersion("3.8.0.0")]

class Program {
    public const string Version = "3.8.0";
    public static string Home = Environment.GetEnvironmentVariable("RELAYGRID_HOME") ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "RelayGrid");

    // Two set-ups with different homes can run side by side.
    public static string MutexName(string what) {
        return @"Local\RelayGrid-" + what + "-" + Path.GetFullPath(Home).ToLowerInvariant().Replace('\\', '/');
    }

    [STAThread]
    static int Main(string[] args) {
        try {
            Directory.CreateDirectory(Home);
            ServicePointManager.DefaultConnectionLimit = 16;
            string mode = args.Length > 0 ? args[0] : "--agent";
            if (mode == "--install") return Installer.Install(args);
            if (mode == "--sleep") { string said; int r = new SyncEngine(Config.Load()).SleepNow(out said); Console.Out.Write(said); return r; }
            if (mode == "--check") return Config.Load() != null ? 0 : 1;  // can this version run here?
            if (mode == "--guard") return Updater.Guard(int.Parse(args[1]));
            if (mode == "--uninstall") return Installer.Uninstall();
            Config cfg = Config.Load();
            if (cfg == null && args.Length == 0) return Setup.Run();
            if (cfg == null) { Log.Write("no config.json; run --install first"); return 1; }
            var engine = new SyncEngine(cfg);
            if (mode == "--once") return engine.RunOnce();
            if (mode == "--lock") return engine.LockCommand(args.Length > 1 ? args[1] : "acquire", Installer.Arg(args, "--app"));
            if (mode == "--agent") return Agent.Run(engine);
            Console.Error.WriteLine("unknown option " + mode);
            return 1;
        } catch (Exception e) {
            Log.Write("fatal: " + e);
            return 1;
        }
    }
}

static class Log {
    static readonly object gate = new object();
    public static string LastLine = "";
    public static void Write(string msg) {
        lock (gate) {
            try {
                string f = Path.Combine(Program.Home, "relaygrid.log");
                if (File.Exists(f) && new FileInfo(f).Length > 5 * 1024 * 1024) {
                    string old = f + ".old";
                    if (File.Exists(old)) File.Delete(old);
                    File.Move(f, old);
                }
                LastLine = msg;
                File.AppendAllText(f, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " [" + Process.GetCurrentProcess().Id + "] " + msg + "\r\n");
            } catch { }
        }
    }
}

class Space { public string path; public List<string> ignore = new List<string>(); }
class App {
    public string name; public List<string> processes = new List<string>(), spaces = new List<string>();  // no spaces = all of them
    public bool? pause;  // true: sync nothing in its spaces while it runs; null: not set
    public bool Uses(string space) { return spaces.Count == 0 || spaces.Contains(space); }
}

class Config {
    public string device;
    public List<string> servers = new List<string>();
    public string token;
    public string update;  // a RelayGrid.exe that is kept up to date, see Updater.cs
    public const int DashboardPort = 8791;
    public int dashboard = DashboardPort;  // where this PC's own dashboard is; 0: off
    public Dictionary<string, Space> spaces = new Dictionary<string, Space>();
    public List<App> apps = new List<App>();

    public static string FilePath { get { return Path.Combine(Program.Home, "config.json"); } }

    public static Config Load() {
        if (!File.Exists(FilePath)) return null;
        var js = new JavaScriptSerializer();
        var d = js.Deserialize<Dictionary<string, object>>(File.ReadAllText(FilePath, Encoding.UTF8));
        var c = new Config();
        c.device = (string)d["device"];
        c.token = (string)d["token"];
        foreach (object s in (System.Collections.ArrayList)d["servers"]) c.servers.Add(((string)s).TrimEnd('/'));
        object port; if (d.TryGetValue("dashboard", out port)) c.dashboard = port is int ? (int)port : false.Equals(port) ? 0 : DashboardPort;
        c.AddProfile(d);
        return c;
    }

    static List<string> Strings(Dictionary<string, object> d, string key) {
        var r = new List<string>(); object v;
        if (d.TryGetValue(key, out v) && v is System.Collections.ArrayList) foreach (object o in (System.Collections.ArrayList)v) r.Add(o.ToString());
        return r;
    }

    // Adds the "spaces" and "apps" of a config or profile file. What is already set stays; a space that has
    // no ignore rules yet gets the profile's. `vars` fills in <NAME> in paths.
    public void AddProfile(Dictionary<string, object> d, Func<string, string> vars = null) {
        object v;
        if (d.TryGetValue("update", out v) && v is string) update = vars == null ? (string)v : Regex.Replace((string)v, "<([A-Z]+)>", m => vars(m.Groups[1].Value));
        if (d.TryGetValue("spaces", out v)) foreach (var kv in (Dictionary<string, object>)v) {
            if (!Regex.IsMatch(kv.Key, "^[a-z0-9][a-z0-9-]{0,40}$")) throw new Exception("space id '" + kv.Key + "' may only have a-z, 0-9 and -");
            var o = kv.Value as Dictionary<string, object>;
            string path = o != null ? (string)o["path"] : (string)kv.Value;
            var ignore = o != null ? Strings(o, "ignore") : new List<string>();
            Space old;
            if (spaces.TryGetValue(kv.Key, out old)) { if (old.ignore.Count == 0) old.ignore = ignore; continue; }
            if (vars != null) path = Regex.Replace(path, "<([A-Z]+)>", m => vars(m.Groups[1].Value));
            spaces[kv.Key] = new Space { path = path, ignore = ignore };
        }
        if (d.TryGetValue("apps", out v)) foreach (Dictionary<string, object> a in (System.Collections.ArrayList)v) {
            var app = new App { name = (string)a["name"], processes = Strings(a, "processes"), spaces = Strings(a, "spaces") };
            object pause; if (a.TryGetValue("pause", out pause) && pause is bool) app.pause = (bool)pause;
            App had = apps.Find(x => x.name == app.name);
            if (had == null) apps.Add(app); else if (had.pause == null) had.pause = app.pause;
        }
    }

    public void Save() {
        var d = new Dictionary<string, object>();
        d["device"] = device; d["servers"] = servers; d["token"] = token;
        if (update != null) d["update"] = update;
        if (dashboard != DashboardPort) d["dashboard"] = dashboard;
        var sp = new Dictionary<string, object>();
        foreach (var kv in spaces) { var o = new Dictionary<string, object>(); o["path"] = kv.Value.path; o["ignore"] = kv.Value.ignore; sp[kv.Key] = o; }
        d["spaces"] = sp;
        var ap = new List<object>();
        foreach (var a in apps) { var o = new Dictionary<string, object>(); o["name"] = a.name; o["processes"] = a.processes; if (a.spaces.Count > 0) o["spaces"] = a.spaces; if (a.pause != null) o["pause"] = a.pause.Value; ap.Add(o); }
        d["apps"] = ap;
        string json = new JavaScriptSerializer().Serialize(d);
        File.WriteAllText(FilePath + ".new", Json.Pretty(json), new UTF8Encoding(false));
        if (File.Exists(FilePath)) File.Replace(FilePath + ".new", FilePath, null); else File.Move(FilePath + ".new", FilePath);
    }

    // The servers know each other's addresses, so a new one reaches every PC by itself.
    public void Learn(System.Collections.ArrayList urls) {
        if (urls == null) return;
        bool added = false;
        lock (servers) {
            foreach (object o in urls) {
                string u = (o as string ?? "").TrimEnd('/');
                if (servers.Count >= 12 || !Regex.IsMatch(u, @"^https?://[A-Za-z0-9.\-]+(:\d+)?$") || servers.Contains(u)) continue;
                servers.Add(u); added = true; Log.Write("new server address: " + u);
            }
            if (added) Save();
        }
    }

    public static string Expand(string p) { return Environment.ExpandEnvironmentVariables(p); }
}

static class Json {
    // Indents serializer output so config.json can be read and edited by hand.
    public static string Pretty(string json) {
        var sb = new StringBuilder(); int ind = 0; bool str = false;
        for (int i = 0; i < json.Length; i++) {
            char ch = json[i];
            if (ch == '"' && (i == 0 || json[i - 1] != '\\')) str = !str;
            if (str) { sb.Append(ch); continue; }
            if (ch == '{' || ch == '[') { sb.Append(ch).Append("\r\n").Append(new string(' ', (++ind) * 2)); }
            else if (ch == '}' || ch == ']') { sb.Append("\r\n").Append(new string(' ', (--ind) * 2)).Append(ch); }
            else if (ch == ',') { sb.Append(ch).Append("\r\n").Append(new string(' ', ind * 2)); }
            else if (ch == ':') { sb.Append(": "); }
            else sb.Append(ch);
        }
        return sb.ToString();
    }
}

// What never syncs. Paths are relative to the space, with forward slashes, and letter case doesn't matter.
//   cache/        a folder with this name, anywhere        *.log      files with this ending, anywhere
//   /build/       only at the top of the space             a/*/b.txt  * is anything but /, ** is anything
//   re:PATTERN    a regular expression
class Rules {
    static readonly string[] Common = { "*.lock", "*.tmp", "~relaygrid-*", "~gta6sync-*", "desktop.ini", "Thumbs.db", ".DS_Store" };
    readonly List<Regex> list = new List<Regex>();

    public Rules(IEnumerable<string> patterns) {
        foreach (string p in Common) list.Add(Compile(p));
        foreach (string p in patterns) if (p.Trim().Length > 0) list.Add(Compile(p.Trim()));
    }

    static Regex Compile(string p) {
        const RegexOptions o = RegexOptions.IgnoreCase | RegexOptions.CultureInvariant;
        if (p.StartsWith("re:")) return new Regex(p.Substring(3), o);
        bool dir = p.EndsWith("/"), top = p.TrimEnd('/').Contains("/");
        var sb = new StringBuilder(top ? "^" : "(^|/)");
        p = p.Trim('/');
        for (int i = 0; i < p.Length; i++) {
            if (p[i] == '*' && i + 1 < p.Length && p[i + 1] == '*') { sb.Append(".*"); i++; }
            else if (p[i] == '*') sb.Append("[^/]*");
            else if (p[i] == '?') sb.Append("[^/]");
            else sb.Append(Regex.Escape(p[i].ToString()));
        }
        return new Regex(sb.Append(dir ? "/" : "(/|$)").ToString(), o);
    }

    public bool Ignored(string rel) {
        foreach (var r in list) if (r.IsMatch(rel)) return true;
        return false;
    }
}

class Entry {
    public string sha; public long size; public long mtime; public bool deleted; public string device;
}

// Where in the servers' shared history something was. Each takeover starts a higher term.
class Mark { public string cluster; public long term; public long rev; }

class ServerDown : Exception { public ServerDown(string m) : base(m) { } }
class ServerBehind : ServerDown { public ServerBehind(string m) : base(m) { } }
class Conflict : Exception { public Conflict() : base("conflict") { } }

class Api {
    readonly Config cfg;
    string baseUrl;
    public Api(Config c) { cfg = c; }
    public string BaseUrl { get { return baseUrl; } }

    // The highest term met so far. A server with a lower one missed a takeover and may hold older saves.
    long term = -1;
    string TermFile { get { return Path.Combine(Program.Home, "state", "term.txt"); } }
    public long Term {
        get {
            if (term < 0) { long t; term = File.Exists(TermFile) && long.TryParse(File.ReadAllText(TermFile).Trim(), out t) ? t : 0; }
            return term;
        }
        set {
            if (value <= Term) return;
            term = value;
            try { Directory.CreateDirectory(Path.GetDirectoryName(TermFile)); File.WriteAllText(TermFile, value.ToString()); } catch { }
        }
    }
    public volatile string ServerName = "the sync server";

    public class Found { public string url, role, name; public long term; public int ms; }

    public static Found Look(string url) {
        try {
            var clock = Stopwatch.StartNew();
            var r = (HttpWebRequest)WebRequest.Create(url + "/api/v1/health");
            r.Timeout = 3000; r.ReadWriteTimeout = 3000; r.Proxy = null; r.KeepAlive = false;
            using (var resp = (HttpWebResponse)r.GetResponse()) {
                var d = Read(resp);
                object v;
                return new Found { url = url, role = d.TryGetValue("role", out v) ? v as string : "primary",
                    name = d.TryGetValue("name", out v) ? v as string : null, term = d.TryGetValue("term", out v) ? Convert.ToInt64(v) : 1, ms = (int)clock.ElapsedMilliseconds };
            }
        } catch { return null; }
    }

    // Finds the server in charge. When there is none, tells the copies, so that one of them takes over.
    public string Pick() {
        string[] urls; lock (cfg.servers) urls = cfg.servers.ToArray();
        var found = new Found[urls.Length];
        var threads = new List<Thread>();
        for (int i = 0; i < urls.Length; i++) {
            int k = i; var t = new Thread(() => { found[k] = Look(urls[k].TrimEnd('/')); }) { IsBackground = true };
            t.Start(); threads.Add(t);
        }
        foreach (var t in threads) t.Join(8000);
        Found best = null; var copies = new List<Found>();
        foreach (var f in found) {  // on a tie the first address in the list wins
            if (f == null) continue;
            if (f.role == "copy") copies.Add(f); else if (best == null || f.term > best.term) best = f;
        }
        baseUrl = null;
        if (best != null && best.term >= Term) {
            if (best.name != null && best.name != ServerName) Log.Write("syncing with " + best.name + " (" + best.url + ")");
            ServerName = best.name ?? ServerName; Term = best.term; baseUrl = best.url;
            return best.url;
        }
        if (best != null) copies.Insert(0, best);  // hears of the higher term below: steps down, then may start a newer one
        foreach (var f in copies) {
            try {
                var r = (HttpWebRequest)WebRequest.Create(f.url + "/api/v1/devices/heartbeat");
                r.Method = "POST"; r.Timeout = 5000; r.Proxy = null; r.ContentType = "application/json"; r.Headers["Authorization"] = "Bearer " + cfg.token; r.Headers["X-Sync-Term"] = Term.ToString();
                var h = new Dictionary<string, object>(); h["device"] = cfg.device; h["version"] = Program.Version; h["status"] = "looking for a server";
                byte[] b = Encoding.UTF8.GetBytes(new JavaScriptSerializer().Serialize(h)); r.ContentLength = b.Length;
                using (var s = r.GetRequestStream()) s.Write(b, 0, b.Length);
                using (r.GetResponse()) { }
            } catch { }
        }
        if (best != null) throw new ServerDown((best.name ?? best.url) + " is behind the server used last; waiting for one of them to take charge");
        if (copies.Count > 0) throw new ServerDown("the main sync server can't be reached; " + (copies[0].name ?? "a copy") + " takes over in about a minute");
        throw new ServerDown("no sync server can be reached (" + string.Join(", ", urls) + ")");
    }

    // 421: this server is a copy now, another one is in charge.
    void Gone(WebException e) {
        var resp = e.Response as HttpWebResponse;
        if (resp == null) { baseUrl = null; throw new ServerDown(e.Message); }
        if ((int)resp.StatusCode == 421) { resp.Close(); baseUrl = null; throw new ServerDown(ServerName + " is no longer in charge"); }
    }

    HttpWebRequest Req(string method, string path, int timeoutMs) {
        string at = baseUrl ?? Pick();
        var r = (HttpWebRequest)WebRequest.Create(at + path);
        r.Method = method; r.Timeout = timeoutMs; r.ReadWriteTimeout = timeoutMs; r.Proxy = null;
        r.Headers["Authorization"] = "Bearer " + cfg.token;
        r.Headers["X-Sync-Term"] = Term.ToString();
        r.KeepAlive = true;
        r.ServicePoint.SetTcpKeepAlive(true, 600000, 30000);  // an empty packet every 10 minutes shows whether the other end is still there
        return r;
    }

    // Waits until something changes. While the grid sleeps this is one silent connection, for hours.
    volatile HttpWebRequest line;
    public Dictionary<string, object> Wait(long rev, bool asleep, out int status) {
        try {
            return Json("GET", "/api/v1/wait?since=" + rev + "&asleep=" + (asleep ? 1 : 0) + "&device=" + Uri.EscapeDataString(cfg.device) + "&timeout=" + (asleep ? 21600 : 25),
                null, asleep ? 21660000 : 40000, out status, r => { line = r; });
        } finally { line = null; }
    }
    // The other end may be gone without a word, for example after this PC slept.
    public void EndWait() { var r = line; if (r != null) try { r.Abort(); } catch { } }

    public Dictionary<string, object> Json(string method, string path, object body, int timeoutMs, out int status, Action<HttpWebRequest> with = null) {
        HttpWebRequest r = Req(method, path, timeoutMs);
        if (with != null) with(r);
        try {
            if (body != null) {
                byte[] b = Encoding.UTF8.GetBytes(new JavaScriptSerializer().Serialize(body));
                r.ContentType = "application/json"; r.ContentLength = b.Length;
                using (var s = r.GetRequestStream()) s.Write(b, 0, b.Length);
            }
            using (var resp = (HttpWebResponse)r.GetResponse()) { status = (int)resp.StatusCode; return Read(resp); }
        } catch (WebException e) {
            Gone(e);
            var resp = (HttpWebResponse)e.Response;
            using (resp) {
                status = (int)resp.StatusCode;
                if (status == 401) throw new Exception("server refused the token (401)");
                try { return Read(resp); } catch { return new Dictionary<string, object>(); }
            }
        }
    }

    static Dictionary<string, object> Read(HttpWebResponse resp) {
        using (var sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8)) {
            var js = new JavaScriptSerializer(); js.MaxJsonLength = int.MaxValue;
            return js.Deserialize<Dictionary<string, object>>(sr.ReadToEnd());
        }
    }

    // Whether the server ever had this version of a file.
    public bool Knows(string space, string path, string sha) {
        var r = Req("GET", "/api/v1/spaces/" + space + "/history?path=" + Uri.EscapeDataString(path), 30000);
        try {
            using (var resp = (HttpWebResponse)r.GetResponse())
            using (var sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8)) return sr.ReadToEnd().Contains(sha);
        } catch (WebException e) { Gone(e); e.Response.Close(); throw new Exception("history of " + path + " unavailable"); }
    }

    // `behind`: the server took over without the last changes that this machine already saw.
    public Dictionary<string, Entry> Manifest(string space, Mark seen, out long rev, out Mark now, out bool behind) {
        int st;
        var d = Json("GET", "/api/v1/spaces/" + space + "/manifest?since=0", null, 60000, out st);
        if (st != 200) throw new Exception("manifest " + st);
        rev = Convert.ToInt64(d["rev"]);
        object v;
        now = new Mark { cluster = d.TryGetValue("cluster", out v) ? v as string : null, term = d.TryGetValue("term", out v) ? Convert.ToInt64(v) : 0, rev = rev };
        behind = false;
        if (seen != null && now.term > 0) {
            if (seen.cluster != null && now.cluster != seen.cluster)
                throw new ServerBehind(ServerName + " has lost its files or isn't the server used before; nothing on this PC is touched");
            if (now.term < seen.term || (now.term == seen.term && rev < seen.rev)) {
                baseUrl = null;
                throw new ServerBehind(ServerName + " has older files than this PC has already seen; nothing on this PC is touched");
            }
            if (now.term > seen.term && d.TryGetValue("terms", out v)) {
                behind = true;  // unless what this PC saw is part of the server's own history
                bool own = false;
                foreach (System.Collections.ArrayList t in (System.Collections.ArrayList)v) {
                    if (own) { behind = seen.rev > Convert.ToInt64(t[1]); break; }
                    own = Convert.ToInt64(t[0]) == seen.term;
                }
            }
        }
        Term = now.term;
        Need.Clear();
        if (d.TryGetValue("need", out v) && v is System.Collections.ArrayList) foreach (object x in (System.Collections.ArrayList)v) Need.Add(x as string ?? "");
        var map = new Dictionary<string, Entry>(StringComparer.OrdinalIgnoreCase);
        foreach (Dictionary<string, object> f in (System.Collections.ArrayList)d["files"]) {
            map[(string)f["path"]] = new Entry {
                sha = (string)f["sha"], size = Convert.ToInt64(f["size"]), mtime = Convert.ToInt64(f["mtime"]),
                deleted = (bool)f["deleted"], device = f["device"] as string };
        }
        return map;
    }

    public readonly HashSet<string> Need = new HashSet<string>();  // files the server has lost

    public bool HasBlob(string sha, bool check = false) {  // check: it arrived damaged, so the server should read its own
        var r = Req("HEAD", "/api/v1/blobs/" + sha + (check ? "?check=1" : ""), check ? 60000 : 15000);
        try { using (r.GetResponse()) return true; }
        catch (WebException e) {
            Gone(e);
            e.Response.Close(); return false;
        }
    }

    public void PutBlob(string sha, string file) {
        using (var fs = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)) {
            var r = Req("PUT", "/api/v1/blobs/" + sha, 600000);
            r.ContentType = "application/octet-stream"; r.ContentLength = fs.Length; r.AllowWriteStreamBuffering = false;
            try {
                using (var s = r.GetRequestStream()) fs.CopyTo(s, 1 << 20);
                using (r.GetResponse()) { }
            } catch (WebException e) {
                Gone(e);
                e.Response.Close(); throw new Exception("upload refused (file changed while uploading?)");
            }
        }
    }

    public void GetBlob(string sha, string dest) {
        var r = Req("GET", "/api/v1/blobs/" + sha, 600000);
        try {
            using (var resp = r.GetResponse())
            using (var s = resp.GetResponseStream())
            using (var fs = new FileStream(dest, FileMode.Create, FileAccess.Write)) s.CopyTo(fs, 1 << 20);
        } catch (WebException e) {
            Gone(e);
            e.Response.Close(); throw new Exception("download failed for " + sha);
        }
    }

    public long Commit(string space, string path, Entry e, string baseSha) {
        var body = new Dictionary<string, object>();
        body["path"] = path; body["sha"] = e.deleted ? "" : e.sha; body["size"] = e.size; body["mtime"] = e.mtime;
        body["deleted"] = e.deleted; body["base"] = baseSha ?? ""; body["device"] = cfg.device;
        int st;
        var d = Json("POST", "/api/v1/spaces/" + space + "/commit", body, 30000, out st);
        if (st == 409) throw new Conflict();
        if (st != 200) throw new Exception("commit " + st);
        object v; return d.TryGetValue("rev", out v) && v != null ? Convert.ToInt64(v) : 0;
    }
}

class LocalFile { public string full; public long size; public long mtime; }

class SyncEngine {
    public readonly Config Cfg;
    public readonly Api Api;
    public volatile string Status = "starting";
    public long LastRev;
    public volatile bool Offline = true;  // no server in charge can be reached
    public volatile bool Asleep;  // the whole grid is in sync and quiet: say nothing until something changes
    readonly ManualResetEvent back = new ManualResetEvent(false);
    public void ServerIsBack() { if (Offline) back.Set(); }
    // Waits before the next try, but not a moment longer than until a server in charge is seen.
    public void WaitForServer(int ms) { if (back.WaitOne(ms)) { Thread.Sleep(200); back.Reset(); } }
    static readonly Mutex passMutex = new Mutex(false, Program.MutexName("pass"));

    readonly Dictionary<string, Rules> rules = new Dictionary<string, Rules>();

    public SyncEngine(Config c) {
        Cfg = c; Api = new Api(c);
        foreach (var kv in c.spaces) rules[kv.Key] = new Rules(kv.Value.ignore);
    }

    public bool Ignored(string space, string rel) { return rules[space].Ignored(rel); }

    // The first watched program that runs here (and uses this space, when one is given), or null.
    public string Running(string space = null, bool pausing = false) {
        foreach (var a in Cfg.apps) {
            if (space != null && !a.Uses(space)) continue;
            if (pausing && a.pause != true) continue;
            foreach (string n in a.processes) {
                var ps = Process.GetProcessesByName(Regex.Replace(n, @"\.exe$", "", RegexOptions.IgnoreCase));
                foreach (var p in ps) p.Dispose();
                if (ps.Length > 0) return a.name;
            }
        }
        return null;
    }

    static long Ms(DateTime utc) { return (long)(utc - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalMilliseconds; }
    static DateTime FromMs(long ms) { return new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddMilliseconds(ms); }

    static string Sha(string file) {
        using (var fs = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
        using (var h = SHA256.Create()) {
            var sb = new StringBuilder();
            foreach (byte b in h.ComputeHash(fs)) sb.Append(b.ToString("x2"));
            return sb.ToString();
        }
    }

    // ---- state (the base: what was last synced) ----
    string StateFile(string space) { return Path.Combine(Program.Home, "state", space + ".json"); }

    Dictionary<string, Entry> LoadState(string space, out bool exists, out Mark seen) {
        seen = null;
        var map = new Dictionary<string, Entry>(StringComparer.OrdinalIgnoreCase);
        string f = StateFile(space);
        exists = File.Exists(f);
        if (!exists) return map;
        var js = new JavaScriptSerializer(); js.MaxJsonLength = int.MaxValue;
        var d = js.Deserialize<Dictionary<string, object>>(File.ReadAllText(f, Encoding.UTF8));
        foreach (var kv in (Dictionary<string, object>)d["files"]) {
            var v = (Dictionary<string, object>)kv.Value;
            map[kv.Key] = new Entry { sha = (string)v["sha"], size = Convert.ToInt64(v["size"]), mtime = Convert.ToInt64(v["mtime"]) };
        }
        object c, t, n;
        if (d.TryGetValue("cluster", out c) && d.TryGetValue("term", out t) && d.TryGetValue("rev", out n))
            seen = new Mark { cluster = c as string, term = Convert.ToInt64(t), rev = Convert.ToInt64(n) };
        return map;
    }

    void SaveState(string space, Dictionary<string, Entry> st, Mark seen) {
        var files = new Dictionary<string, object>();
        foreach (var kv in st) {
            var v = new Dictionary<string, object>(); v["sha"] = kv.Value.sha; v["size"] = kv.Value.size; v["mtime"] = kv.Value.mtime;
            files[kv.Key] = v;
        }
        var d = new Dictionary<string, object>(); d["files"] = files;
        if (seen != null && seen.term > 0) { d["cluster"] = seen.cluster; d["term"] = seen.term; d["rev"] = seen.rev; }
        var js = new JavaScriptSerializer(); js.MaxJsonLength = int.MaxValue;
        string f = StateFile(space);
        Directory.CreateDirectory(Path.GetDirectoryName(f));
        File.WriteAllText(f + ".new", js.Serialize(d), new UTF8Encoding(false));
        if (File.Exists(f)) File.Replace(f + ".new", f, null); else File.Move(f + ".new", f);
    }

    Dictionary<string, LocalFile> Scan(string space, string root) {
        var map = new Dictionary<string, LocalFile>(StringComparer.OrdinalIgnoreCase);
        var stack = new Stack<string>(); stack.Push(root);
        while (stack.Count > 0) {
            string dir = stack.Pop();
            string[] subdirs, files;
            try { subdirs = Directory.GetDirectories(dir); files = Directory.GetFiles(dir); } catch { continue; }
            foreach (string sd in subdirs) {
                var di = new DirectoryInfo(sd);
                if ((di.Attributes & FileAttributes.ReparsePoint) != 0) continue;
                string relDir = sd.Substring(root.Length).TrimStart('\\').Replace('\\', '/') + "/";
                if (rules[space].Ignored(relDir)) continue;
                stack.Push(sd);
            }
            foreach (string f in files) {
                string rel = f.Substring(root.Length).TrimStart('\\').Replace('\\', '/');
                if (rules[space].Ignored(rel)) continue;
                var fi = new FileInfo(f);
                map[rel] = new LocalFile { full = f, size = fi.Length, mtime = Ms(fi.LastWriteTimeUtc) };
            }
        }
        return map;
    }

    string KeepCopy(string kind, string space, string rel, string sourceFile) {
        string dest = Path.Combine(Program.Home, kind, DateTime.Now.ToString("yyyyMMdd-HHmmss"), space, rel.Replace('/', '\\'));
        Directory.CreateDirectory(Path.GetDirectoryName(dest));
        File.Copy(sourceFile, dest, true);
        return dest;
    }

    // Returns how many files changed. Throws ServerDown when the server can't be reached.
    int SyncSpace(string space, string root, ref bool pending) {
        if (!Directory.Exists(root)) {
            string parent = Path.GetDirectoryName(root);
            if (parent == null || !Directory.Exists(parent)) { Log.Write(space + ": folder not found, skipped: " + root); return 0; }
            Directory.CreateDirectory(root);  // e.g. the program was never run on this machine yet
            Log.Write(space + ": created " + root);
        }
        long rev;
        bool stateExists, behind;
        Mark seen, mark;
        var state = LoadState(space, out stateExists, out seen);
        var remote = Api.Manifest(space, seen, out rev, out mark, out behind);
        if (behind) Log.Write(space + ": " + Api.ServerName + " took over without the very latest changes; sending those again");
        var local = Scan(space, root);

        foreach (var e in remote) {  // a file the server has lost, and this PC still has exactly that version
            LocalFile f;
            if (e.Value.deleted || !Api.Need.Contains(e.Value.sha) || !local.TryGetValue(e.Key, out f)) continue;
            try {
                if (Sha(f.full) != e.Value.sha) continue;
                Api.PutBlob(e.Value.sha, f.full);
                Api.Need.Remove(e.Value.sha);
                Log.Write(space + ": " + Api.ServerName + " had lost " + e.Key + "; sent it again");
            } catch (ServerDown) { throw; }
            catch (Exception x) { Log.Write(space + ": " + e.Key + ": " + x.Message); }
        }

        int remoteLive = 0;
        foreach (var e in remote.Values) if (!e.deleted) remoteLive++;
        // First sync on a machine that joins a server which already has data: the server's copy wins.
        bool adopt = !stateExists && remoteLive > 0;
        if (adopt) Log.Write(space + ": first sync here, taking the server's copy (local differences kept in " + Path.Combine(Program.Home, "first-sync-backup") + ")");
        if (local.Count == 0 && state.Count > 20) {
            Log.Write(space + ": local folder is empty but " + state.Count + " files were synced before; not deleting anything on the server. Skipped.");
            return 0;
        }

        var paths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var k in local.Keys) paths.Add(k);
        foreach (var k in remote.Keys) if (!rules[space].Ignored(k)) paths.Add(k);
        foreach (var k in new List<string>(state.Keys))  // a file that is ignored from now on is let go, not deleted elsewhere
            if (rules[space].Ignored(k)) state.Remove(k); else paths.Add(k);

        int changes = 0;
        long now = Ms(DateTime.UtcNow);
        bool busy = Running(space) != null;
        foreach (string p in paths) {
            try {
                LocalFile L; local.TryGetValue(p, out L);
                Entry B; state.TryGetValue(p, out B);
                Entry R; remote.TryGetValue(p, out R);
                string rSha = (R != null && !R.deleted) ? R.sha : null;
                string bSha = B != null ? B.sha : null;
                string lSha = null;
                if (L != null) {
                    if (now - L.mtime < 3000) { pending = true; continue; }  // still being written; next pass
                    lSha = (B != null && B.size == L.size && B.mtime == L.mtime) ? B.sha : Sha(L.full);
                }
                if (lSha == rSha) {
                    if (L != null) state[p] = new Entry { sha = lSha, size = L.size, mtime = L.mtime }; else state.Remove(p);
                    continue;
                }
                bool localChanged = lSha != bSha, remoteChanged = rSha != bSha;
                // This version reached only the server that went away: never let an older one replace it.
                if (behind && L != null && !localChanged && remoteChanged && !Api.Knows(space, p, bSha)) localChanged = true;
                if (adopt && R != null) { localChanged = false; remoteChanged = true; }  // files that only this machine has are sent
                bool takeRemote;
                if (!localChanged && remoteChanged) takeRemote = true;
                else if (localChanged && !remoteChanged) takeRemote = false;
                else {
                    long lt = L != null ? L.mtime : now;
                    long rt = R != null ? R.mtime : 0;
                    takeRemote = rt > lt;
                    Log.Write(space + ": both machines changed " + p + "; keeping the " + (takeRemote ? "server's" : "local") + " (newer) one");
                }

                if (takeRemote) {
                    if (busy) { pending = true; continue; }  // wait until the program is closed here
                    string target = Path.Combine(root, p.Replace('/', '\\'));
                    if (L != null && (localChanged || adopt)) {
                        string kept = KeepCopy(adopt ? "first-sync-backup" : "conflicts", space, p, L.full);
                        if (!adopt) Log.Write(space + ": local version kept at " + kept);
                    }
                    if (rSha == null) {
                        if (L != null) {
                            KeepCopy("removed", space, p, L.full);
                            File.Delete(L.full);
                            Log.Write(space + ": removed " + p + " (deleted on " + (R != null ? R.device : "?") + ")");
                        }
                        state.Remove(p);
                    } else {
                        Directory.CreateDirectory(Path.GetDirectoryName(target));
                        string tmp = Path.Combine(Path.GetDirectoryName(target), "~relaygrid-" + Guid.NewGuid().ToString("N") + ".tmp");
                        try {
                            Api.GetBlob(rSha, tmp);
                            if (Sha(tmp) != rSha) { Api.HasBlob(rSha, true); throw new Exception("downloaded file is damaged"); }
                            File.SetLastWriteTimeUtc(tmp, FromMs(R.mtime));
                            if (File.Exists(target)) File.Replace(tmp, target, null, true); else File.Move(tmp, target);
                        } finally { if (File.Exists(tmp)) File.Delete(tmp); }
                        var fi = new FileInfo(target);
                        state[p] = new Entry { sha = rSha, size = fi.Length, mtime = Ms(fi.LastWriteTimeUtc) };
                        Log.Write(space + ": got " + p + " from " + R.device);
                    }
                    changes++;
                } else {
                    if (R != null && rSha != null && remoteChanged) {
                        string tmp = Path.Combine(Program.Home, "tmp-" + Guid.NewGuid().ToString("N"));
                        try { Api.GetBlob(rSha, tmp); Log.Write(space + ": server version kept at " + KeepCopy("conflicts", space, p, tmp)); }
                        finally { if (File.Exists(tmp)) File.Delete(tmp); }
                    }
                    if (L == null) {
                        mark.rev = Math.Max(mark.rev, Api.Commit(space, p, new Entry { deleted = true, mtime = now }, rSha));
                        state.Remove(p);
                        Log.Write(space + ": deleted " + p + " on the server");
                    } else {
                        if (!Api.HasBlob(lSha)) Api.PutBlob(lSha, L.full);
                        if (Sha(L.full) != lSha) { pending = true; continue; }  // changed while uploading
                        mark.rev = Math.Max(mark.rev, Api.Commit(space, p, new Entry { sha = lSha, size = L.size, mtime = L.mtime }, rSha));
                        state[p] = new Entry { sha = lSha, size = L.size, mtime = L.mtime };
                        Log.Write(space + ": sent " + p);
                    }
                    changes++;
                }
            } catch (ServerDown) { SaveState(space, state, behind ? seen : mark); throw; }
            catch (Conflict) { pending = true; }
            catch (Exception e) { pending = true; Log.Write(space + ": " + p + ": " + e.Message); }
        }
        // Until every file is settled, keep checking against the old place in the history.
        SaveState(space, state, behind && pending ? seen : mark);
        LastRev = rev;
        return changes;
    }

    // The spaces that a running program with "pause" uses. Nothing in them is read, sent or fetched until it closes.
    public HashSet<string> Paused() {
        var r = new HashSet<string>();
        foreach (string space in Cfg.spaces.Keys) if (Running(space, true) != null) r.Add(space);
        return r;
    }

    // One pass over every space, except those in `skip`. Returns true when nothing was left waiting.
    public bool Pass(out int changes, HashSet<string> skip = null) {
        changes = 0;
        bool pending = false;
        bool got = false;
        try {
            got = passMutex.WaitOne(TimeSpan.FromMinutes(10));
        } catch (AbandonedMutexException) { got = true; }
        try {
            foreach (var kv in Cfg.spaces) if (skip == null || !skip.Contains(kv.Key)) changes += SyncSpace(kv.Key, Config.Expand(kv.Value.path).TrimEnd('\\'), ref pending);
        } finally { if (got) passMutex.ReleaseMutex(); }
        Status = (pending ? "waiting on some files" : "in sync") + " · " + DateTime.Now.ToString("HH:mm:ss");
        return !pending;
    }

    public int RunOnce() {
        try {
            Api.Pick();
            Log.Write("sync once: " + Api.BaseUrl);
            for (int i = 0; i < 4; i++) {
                int ch;
                bool clean = Pass(out ch);
                if (clean && ch == 0) break;
                if (!clean) Thread.Sleep(3500);
            }
            Heartbeat("synced (one-off)");
            return 0;
        } catch (ServerDown e) { Log.Write("sync once: " + e.Message); return 2; }
        catch (Exception e) { Log.Write("sync once failed: " + e); return 1; }
    }

    // Asks for the whole grid to sleep at once. 0: it does, 4: not now, `said` tells why, 2: no server.
    public int SleepNow(out string said) {
        try {
            var b = new Dictionary<string, object>(); b["device"] = Cfg.device;
            int st; var d = Api.Json("POST", "/api/v1/sleep", b, 15000, out st);
            object v; bool there = d.TryGetValue("asleep", out v) && true.Equals(v);
            said = st == 200 ? (there ? "Everything is asleep until something changes" : "Sending everyone to sleep, one after the other") : st == 404 ? "The server in charge is too old for this" : d.TryGetValue("error", out v) ? v as string : "It didn't work";
            return st == 200 ? 0 : 4;
        } catch (ServerDown) { said = "No server can be reached"; return 2; }
    }

    public bool Heartbeat(string status) {
        try {
            var b = new Dictionary<string, object>(); b["device"] = Cfg.device; b["version"] = Program.Version; b["status"] = status;
            int st; var d = Api.Json("POST", "/api/v1/devices/heartbeat", b, 10000, out st);
            object v; if (st == 200 && d.TryGetValue("servers", out v)) Cfg.Learn(v as System.Collections.ArrayList);
            return st == 200;
        } catch { return false; }
    }

    // 0 ok, 3 another machine holds it (its name on stdout), 2 server unreachable
    public int Lock(string action, string app, out string holder) {
        holder = null;
        try {
            var b = new Dictionary<string, object>();
            b["device"] = Cfg.device; b["action"] = action == "force" ? "acquire" : action; b["force"] = action == "force"; if (app != null) b["app"] = app;
            int st;
            var d = Api.Json("POST", "/api/v1/lock", b, 10000, out st);
            object dev; if (d.TryGetValue("device", out dev)) holder = dev as string;
            return st == 423 ? 3 : 0;
        } catch (ServerDown) { return 2; }
    }

    public int LockCommand(string action, string app) {
        string holder;
        int r = Lock(action, app, out holder);
        if (r == 3) Console.Out.Write(holder ?? "another machine");
        Log.Write("lock " + action + " -> " + r + (holder != null ? " (" + holder + ")" : ""));
        return r;
    }
}

static class Agent {
    static SyncEngine eng;
    static volatile bool dirty = true, asked = false;  // asked: "Sync now" also syncs what is paused
    static volatile bool sleepy;  // "Sleep now" was clicked
    static volatile HashSet<string> paused = new HashSet<string>();
    static DateTime lastEvent = DateTime.MinValue;
    static NotifyIcon tray;
    static LocalDashboard dash;
    static Mutex single;
    static readonly List<FileSystemWatcher> watchers = new List<FileSystemWatcher>();

    public static int Run(SyncEngine e) {
        bool fresh;
        single = new Mutex(true, Program.MutexName("agent"), out fresh);
        if (!fresh) return 0;  // already running
        eng = e;
        Log.Write("agent " + Program.Version + " started as '" + e.Cfg.device + "'");
        foreach (var kv in e.Cfg.spaces) {
            string root = Config.Expand(kv.Value.path).TrimEnd('\\');
            if (!Directory.Exists(root)) continue;
            var w = new FileSystemWatcher(root) { IncludeSubdirectories = true, InternalBufferSize = 64 * 1024,
                NotifyFilter = NotifyFilters.FileName | NotifyFilters.DirectoryName | NotifyFilters.LastWrite | NotifyFilters.Size };
            string space = kv.Key, rootCopy = root;
            FileSystemEventHandler h = (s, a) => {
                if (paused.Contains(space)) return;  // everything is compared once the program closes
                string rel = a.FullPath.Substring(rootCopy.Length).TrimStart('\\').Replace('\\', '/');
                if (eng.Ignored(space, rel)) return;
                dirty = true; lastEvent = DateTime.UtcNow;
            };
            w.Changed += h; w.Created += h; w.Deleted += h;
            w.Renamed += (s, a) => { if (paused.Contains(space)) return; dirty = true; lastEvent = DateTime.UtcNow; };
            w.Error += (s, a) => { if (paused.Contains(space)) return; dirty = true; };
            w.EnableRaisingEvents = true;
            watchers.Add(w);
        }

        dash = LocalDashboard.Start(e, new Watcher(e));
        Application.EnableVisualStyles();
        tray = new NotifyIcon { Icon = MakeIcon(), Text = "RelayGrid", Visible = true };
        var menu = new ContextMenuStrip();
        menu.Items.Add("Sync now", null, (s, a) => { asked = true; dirty = true; lastEvent = DateTime.MinValue; });
        var nap = menu.Items.Add("Sleep now (all PCs and servers)", null, (s, a) => { sleepy = true; });
        menu.Opening += (s, a) => { nap.Enabled = !eng.Asleep; nap.Text = eng.Asleep ? "Asleep until something changes" : "Sleep now (all PCs and servers)"; };
        menu.Items.Add("Open dashboard", null, (s, a) => {
            if (dash != null) { Process.Start(dash.Url); return; }
            string b = eng.Api.BaseUrl ?? eng.Cfg.servers[0];
            Process.Start(b + "/?token=" + Uri.EscapeDataString(eng.Cfg.token));
        });
        menu.Items.Add("Edit settings", null, (s, a) => Process.Start("notepad.exe", "\"" + Config.FilePath + "\""));
        menu.Items.Add("Restart (after editing settings)", null, (s, a) => {
            tray.Visible = false; single.ReleaseMutex(); single.Close();
            Process.Start(Assembly.GetExecutingAssembly().Location, "--agent"); Application.Exit();
        });
        menu.Items.Add("Open log", null, (s, a) => Process.Start("notepad.exe", "\"" + Path.Combine(Program.Home, "relaygrid.log") + "\""));
        menu.Items.Add("Open conflicts folder", null, (s, a) => {
            string d = Path.Combine(Program.Home, "conflicts"); Directory.CreateDirectory(d); Process.Start("explorer.exe", "\"" + d + "\"");
        });
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("Quit RelayGrid", null, (s, a) => { tray.Visible = false; Application.Exit(); });
        tray.ContextMenuStrip = menu;
        tray.DoubleClick += (s, a) => { asked = true; dirty = true; lastEvent = DateTime.MinValue; };

        try { Process.GetCurrentProcess().PriorityClass = ProcessPriorityClass.BelowNormal; } catch { }
        new Thread(Worker) { IsBackground = true, Name = "sync" }.Start();
        new Thread(LongPoll) { IsBackground = true, Name = "poll" }.Start();
        Application.Run();
        foreach (var w in watchers) w.Dispose();
        return 0;
    }

    static Icon MakeIcon() {
        var bmp = new Bitmap(16, 16);
        using (var g = Graphics.FromImage(bmp)) {
            g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            g.Clear(Color.Transparent);
            for (int i = 2; i >= 0; i--)  // three stacked layers
                using (var br = new SolidBrush(i == 0 ? Color.FromArgb(255, 170, 64) : Color.FromArgb(255 - i * 45, 224, 128, 24)))
                    g.FillPolygon(br, new[] { new PointF(8, i * 3.6f), new PointF(16, 4 + i * 3.6f), new PointF(8, 8 + i * 3.6f), new PointF(0, 4 + i * 3.6f) });
        }
        return Icon.FromHandle(bmp.GetHicon());
    }

    static void SetTip(string s) {
        try { string t = "RelayGrid: " + s; tray.Text = t.Length > 63 ? t.Substring(0, 63) : t; } catch { }
    }

    static void LongPoll() {
        int need = 0;
        while (true) {
            if (paused.Count > 0 && paused.Count == eng.Cfg.spaces.Count) { eng.Asleep = false; Thread.Sleep(2000); continue; }
            try {
                int st;
                var d = eng.Api.Wait(eng.LastRev, eng.Asleep, out st);
                object z;
                bool more = st == 200 && Convert.ToInt64(d["rev"]) > eng.LastRev;
                eng.Asleep = st == 200 && !more && d.TryGetValue("sleep", out z) && true.Equals(z);
                if (st != 200) Thread.Sleep(3000);
                int n = st == 200 && d.TryGetValue("need", out z) ? Convert.ToInt32(z) : 0;
                if (n != need) { need = n; if (n > 0) dirty = true; }  // the server lost a file; perhaps this PC has it
                if (more) { dirty = true; Thread.Sleep(1000); }  // the server answers at once until the pass is done
            } catch { if (eng.Asleep) { eng.Asleep = false; dirty = true; } Thread.Sleep(3000); while (eng.Offline) Thread.Sleep(500); }  // Worker looks for the server
        }
    }

    static void Worker() {
        DateTime lastFull = DateTime.MinValue, lastBeat = DateTime.MinValue, lastLock = DateTime.MinValue;
        bool down = false, slept = false; int tries = 0; string lastWhy = null, was = null;
        DateTime rested = DateTime.UtcNow;
        while (true) {
            try {
                if ((DateTime.UtcNow - rested).TotalSeconds > 30) { eng.Asleep = false; eng.Api.EndWait(); dirty = true; }  // this PC itself was asleep
                bool sleeps = eng.Asleep;
                if (sleeps != slept) {
                    Log.Write(sleeps ? "everything is in sync and quiet; sleeping until something changes" : "awake again");
                    if (sleeps) SetTip("asleep, everything is in sync"); else { lastBeat = DateTime.MinValue; SetTip(eng.Status); }
                    slept = sleeps;
                }
                string app = eng.Running();
                paused = app == null ? new HashSet<string>() : eng.Paused();
                bool allPaused = paused.Count > 0 && paused.Count == eng.Cfg.spaces.Count;
                if (app != null) {
                    if (was == null) Log.Write(app + " started here; " + (paused.Count > 0 ? "syncing is paused until it closes" : "incoming changes to its folders wait until it closes"));
                    if (was != app || (DateTime.UtcNow - lastLock).TotalSeconds >= 45) {
                        string holder;
                        if (eng.Lock("acquire", app, out holder) == 3) Log.Write("warning: " + holder + " is using it too");
                        lastLock = DateTime.UtcNow;
                    }
                } else if (was != null) {
                    Log.Write(was + " closed here; syncing");
                    dirty = true; lastEvent = DateTime.MinValue;
                }
                if (sleepy && app == null) dirty = true;  // first send what is new here
                bool due = dirty && (sleepy || (DateTime.UtcNow - lastEvent).TotalSeconds >= 2);
                bool now = asked;
                if (now || (!allPaused && (due || (DateTime.UtcNow - lastFull).TotalMinutes >= (sleeps ? 60 : 5) || (was != null && app == null)))) {
                    dirty = asked = false;
                    int ch;
                    bool clean = eng.Pass(out ch, now ? null : paused);
                    if (!clean) { dirty = true; lastEvent = DateTime.UtcNow; }
                    lastFull = DateTime.UtcNow; eng.Offline = false; tries = 0;
                    if (down) { Log.Write(eng.Api.ServerName + " reachable, syncing again"); down = false; }
                    if (app == null && was != null) { string h; eng.Lock("release", null, out h); }
                    SetTip((app != null ? app + " · " : "") + eng.Status);
                    if (ch > 0) eng.Heartbeat((app != null ? "in use; " : "") + eng.Status);
                } else if (allPaused && was != app) SetTip("paused while " + app + " runs");
                if (sleeps ? lastBeat == DateTime.MinValue : (DateTime.UtcNow - lastBeat).TotalSeconds >= 60) {
                    if (allPaused) eng.Offline = !eng.Heartbeat("in use; syncs when " + app + " closes");
                    else eng.Heartbeat(paused.Count > 0 ? "in use; syncs when " + app + " closes" : (app != null ? "in use; " : "") + eng.Status);
                    lastBeat = eng.Offline ? DateTime.UtcNow.AddSeconds(-50) : DateTime.UtcNow;
                }
                was = app;
                if (sleepy) {
                    sleepy = false;
                    string said = "Some files here are still being written";
                    if (app != null) said = app + " is running here";
                    else if (!dirty) { eng.Heartbeat(eng.Status); eng.SleepNow(out said); }
                    Log.Write("sleep now: " + said);
                    tray.ShowBalloonTip(5000, "RelayGrid", said, ToolTipIcon.None);
                }
                if (app == null && !dirty && Updater.Ready(eng.Cfg)) { tray.Visible = false; Environment.Exit(0); }
            } catch (ServerDown e) {
                if (!down || e.Message != lastWhy) Log.Write("offline: " + e.Message + " (will keep trying)");
                lastWhy = e.Message; down = true; dirty = true; lastEvent = DateTime.UtcNow;
                if (sleepy) { sleepy = false; tray.ShowBalloonTip(5000, "RelayGrid", "No server can be reached", ToolTipIcon.None); }
                SetTip(e is ServerBehind ? "paused, see the log" : "no server, retrying");
                eng.Offline = true;
                if (eng.Asleep) { eng.Asleep = false; eng.Api.EndWait(); }  // that one waits for a server that is gone
                eng.WaitForServer(Math.Min(2000 << Math.Min(tries++, 3), 15000));
                lastBeat = DateTime.MinValue;  // say hello as soon as one answers
            } catch (Exception e) {
                Log.Write("sync error: " + e.Message);
                dirty = true; lastEvent = DateTime.UtcNow;
                Thread.Sleep(10000);
            }
            rested = DateTime.UtcNow;
            for (int i = 0; i < (paused.Count > 0 ? 4 : 1) && !asked; i++) Thread.Sleep(1000);
        }
    }
}

static class Installer {
    public static string Arg(string[] a, string name) {
        for (int i = 0; i < a.Length - 1; i++) if (a[i] == name) return a[i + 1];
        return null;
    }

    static readonly bool Testing = Environment.GetEnvironmentVariable("RELAYGRID_NO_START") != null;  // settings only: no processes, no registry

    static void StopOthers(string name) {
        if (Testing) return;
        foreach (var p in Process.GetProcessesByName(name))
            if (p.Id != Process.GetCurrentProcess().Id) { try { p.Kill(); p.WaitForExit(5000); } catch { } }
    }

    static RegistryKey RunKey() { return Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Run"); }

    // RelayGrid was called GTA6 Sync before 3.0. Its settings and what it had synced are copied, not moved.
    static void FromOldName() {
        string old = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "GTA6Sync");
        if (Environment.GetEnvironmentVariable("RELAYGRID_OLD_HOME") != null) old = Environment.GetEnvironmentVariable("RELAYGRID_OLD_HOME");
        else if (Environment.GetEnvironmentVariable("RELAYGRID_HOME") != null) return;
        if (File.Exists(Config.FilePath) || !File.Exists(Path.Combine(old, "config.json"))) return;
        StopOthers("GTA6Sync");
        Directory.CreateDirectory(Path.Combine(Program.Home, "state"));
        if (Directory.Exists(Path.Combine(old, "state")))
            foreach (string f in Directory.GetFiles(Path.Combine(old, "state"))) File.Copy(f, Path.Combine(Program.Home, "state", Path.GetFileName(f)), true);
        File.Copy(Path.Combine(old, "config.json"), Config.FilePath);
        if (!Testing) using (var k = RunKey()) k.DeleteValue("GTA6Sync", false);
        Log.Write("settings taken over from " + old);
    }

    public static int Install(string[] a) {
        FromOldName();
        Config c = Config.Load() ?? new Config();
        string v;
        if ((v = Arg(a, "--device")) != null) c.device = v;
        if ((v = Arg(a, "--token")) != null) c.token = v;
        if ((v = Arg(a, "--servers")) != null) { c.servers.Clear(); foreach (string u in v.Split(',')) c.servers.Add(u.Trim().TrimEnd('/')); }
        for (int i = 0; i < a.Length - 1; i++) if (a[i] == "--space") {
            int eq = a[i + 1].IndexOf('=');
            if (eq < 1) { Console.Error.WriteLine("--space needs id=PATH"); return 1; }
            var one = new Dictionary<string, object>(); one[a[i + 1].Substring(0, eq)] = a[i + 1].Substring(eq + 1).TrimEnd('\\');
            var d = new Dictionary<string, object>(); d["spaces"] = one; c.AddProfile(d);
        }
        if ((v = Arg(a, "--profile")) != null) {
            string file = Path.GetFullPath(v);
            c.AddProfile(new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(File.ReadAllText(file, Encoding.UTF8)), name => {
                if (name == "PROFILE") return Path.GetDirectoryName(file);  // the folder the profile is in
                if (name == "PARENT") return Path.GetDirectoryName(Path.GetDirectoryName(file));
                string x = Arg(a, "--" + name.ToLowerInvariant());
                if (x == null) throw new Exception("this profile needs --" + name.ToLowerInvariant());
                return Path.GetFullPath(x).TrimEnd('\\');
            });
        }
        if (string.IsNullOrEmpty(c.device)) c.device = Environment.MachineName;
        if (string.IsNullOrEmpty(c.token) || c.servers.Count == 0 || c.spaces.Count == 0) {
            Console.Error.WriteLine("the first install needs --servers, --token and at least one --space or --profile");
            Log.Write("install stopped: servers, token or folders missing");
            return 1;
        }
        Finish(c);
        return 0;
    }

    // Saves the settings, copies the app to its place, starts it now and at every logon.
    public static void Finish(Config c) {
        string bin = Path.Combine(Program.Home, "bin"), me = Assembly.GetExecutingAssembly().Location, dest = Path.Combine(bin, "RelayGrid.exe");
        c.Save();
        if (Testing) return;
        Directory.CreateDirectory(bin);
        StopOthers("RelayGrid");
        if (!string.Equals(Path.GetFullPath(me), Path.GetFullPath(dest), StringComparison.OrdinalIgnoreCase)) File.Copy(me, dest, true);
        using (var k = RunKey()) k.SetValue("RelayGrid", "\"" + dest + "\" --agent");
        Process.Start(dest, "--agent");
        Console.Out.WriteLine("installed to " + dest + " as '" + c.device + "'");
        Log.Write("installed " + Program.Version + " as '" + c.device + "'");
    }

    public static int Uninstall() {
        using (var k = RunKey()) k.DeleteValue("RelayGrid", false);
        StopOthers("RelayGrid");
        Console.Out.WriteLine("startup entry removed and agent stopped; files kept in " + Program.Home);
        return 0;
    }
}

// Shown when the app is started without any settings.
static class Setup {
    public static int Run() {
        Application.EnableVisualStyles();
        var f = new Form { Text = "RelayGrid setup", ClientSize = new Size(560, 430), FormBorderStyle = FormBorderStyle.FixedDialog, MaximizeBox = false,
            StartPosition = FormStartPosition.CenterScreen, Font = new Font("Segoe UI", 9.5f), AutoScaleMode = AutoScaleMode.Dpi };
        Func<string, int, string, TextBox> field = (label, y, text) => {
            f.Controls.Add(new Label { Text = label, Location = new Point(16, y), AutoSize = true });
            var t = new TextBox { Text = text, Location = new Point(16, y + 20), Width = 528 }; f.Controls.Add(t); return t;
        };
        var server = field("Server address (several: separate with commas)", 12, "http://");
        var token = field("Token (RELAYGRID_TOKEN on the server)", 64, ""); token.UseSystemPasswordChar = true;
        var device = field("Name of this PC", 116, Environment.MachineName);
        f.Controls.Add(new Label { Text = "Folders to sync. Give a folder the same name on every PC.", Location = new Point(16, 170), AutoSize = true });
        var grid = new DataGridView { Location = new Point(16, 192), Size = new Size(528, 150), RowHeadersVisible = false, AllowUserToResizeRows = false, BackgroundColor = SystemColors.Window };
        grid.Columns.Add("id", "Name, e.g. saves"); grid.Columns.Add("path", "Folder on this PC");
        grid.Columns[0].Width = 140; grid.Columns[1].AutoSizeMode = DataGridViewAutoSizeColumnMode.Fill;
        f.Controls.Add(grid);
        var add = new Button { Text = "Add folder...", Location = new Point(16, 352), Size = new Size(120, 30) };
        var ok = new Button { Text = "Save and start", Location = new Point(414, 386), Size = new Size(130, 32) };
        f.Controls.Add(add); f.Controls.Add(ok); f.AcceptButton = ok;
        add.Click += (s, e) => {
            using (var d = new FolderBrowserDialog()) if (d.ShowDialog(f) == DialogResult.OK)
                grid.Rows.Add(Regex.Replace(Path.GetFileName(d.SelectedPath).ToLowerInvariant(), "[^a-z0-9]+", "-").Trim('-'), d.SelectedPath);
        };
        bool done = false;
        ok.Click += (s, e) => {
            try {
                grid.EndEdit();
                var c = new Config { device = device.Text.Trim(), token = token.Text.Trim() };
                foreach (string u in server.Text.Split(',')) {
                    if (!Regex.IsMatch(u.Trim(), @"^https?://[^/\s]+/?$")) throw new Exception("The server address should look like http://192.168.1.10:8790");
                    c.servers.Add(u.Trim().TrimEnd('/'));
                }
                if (c.device == "" || c.token == "") throw new Exception("Fill in the token and a name for this PC.");
                var sp = new Dictionary<string, object>();
                foreach (DataGridViewRow r in grid.Rows) {
                    string id = (r.Cells[0].Value as string ?? "").Trim(), path = (r.Cells[1].Value as string ?? "").Trim();
                    if (id != "" && path != "") sp[id] = path.TrimEnd('\\');
                }
                if (sp.Count == 0) throw new Exception("Add at least one folder.");
                var p = new Dictionary<string, object>(); p["spaces"] = sp; c.AddProfile(p);
                int st; new Api(c).Json("GET", "/api/v1/lock", null, 8000, out st);  // is the server there, and is the token right?
                Installer.Finish(c); done = true; f.Close();
            } catch (Exception x) { MessageBox.Show(f, x.Message, "RelayGrid", MessageBoxButtons.OK, MessageBoxIcon.Warning); }
        };
        Application.Run(f);
        if (done) MessageBox.Show("RelayGrid is running. Its icon is next to the clock.", "RelayGrid");
        return done ? 0 : 1;
    }
}
