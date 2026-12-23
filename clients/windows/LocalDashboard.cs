// The dashboard on this PC itself: http://127.0.0.1:8791, whatever happens to the servers.
//
// Watcher asks every known server every few seconds whether it is there, wakes the sync as soon as one is, and writes
// down what goes away and comes back. LocalDashboard serves the same page as the servers do. It passes requests on to the
// server in charge, or to a copy when there is none, adds what this PC sees, and shows the last known state when
// nothing answers. Only programs on this PC can reach it, and they need the key that "Open dashboard" gives the browser.
using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using Obj = System.Collections.Generic.Dictionary<string, object>;

class Watcher {
    class Seen { public string name, role; public long term; public int ms, misses = 99; public double at; public bool Up { get { return misses < 2; } } }

    readonly SyncEngine eng;
    readonly object gate = new object();
    readonly Dictionary<string, Seen> urls = new Dictionary<string, Seen>();
    readonly Dictionary<string, bool> up = new Dictionary<string, bool>();
    readonly ArrayList events = new ArrayList();
    readonly AutoResetEvent look = new AutoResetEvent(false);
    string lead, picture = "";
    long stamp = 1;
    bool ready;
    DateTime viewed = DateTime.MinValue;
    static string StateFile { get { return Path.Combine(Program.Home, "state", "servers.json"); } }

    public Watcher(SyncEngine e) {
        eng = e;
        try {
            var d = Read(File.ReadAllText(StateFile, Encoding.UTF8));
            foreach (var kv in (Obj)d["names"]) urls[kv.Key] = new Seen { name = kv.Value as string };
            foreach (object o in (ArrayList)d["events"]) events.Add(o);
        } catch { }
        new Thread(Loop) { IsBackground = true, Name = "watch" }.Start();
    }

    public static Obj Read(string json) { return new JavaScriptSerializer { MaxJsonLength = int.MaxValue }.Deserialize<Obj>(json); }
    public static string Write(object o) { return new JavaScriptSerializer { MaxJsonLength = int.MaxValue }.Serialize(o); }
    public static double Now { get { return (DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds; } }

    public long Stamp { get { lock (gate) return stamp; } }
    public bool Ready { get { lock (gate) return ready; } }
    public void Viewed() { bool first = (DateTime.UtcNow - viewed).TotalSeconds > 60; viewed = DateTime.UtcNow; if (first) look.Set(); }

    void Loop() {
        while (true) {
            try { Round(); } catch (Exception e) { Log.Write("watching the servers: " + e.Message); }
            bool hurry = eng.Offline || (DateTime.UtcNow - viewed).TotalSeconds < 60;
            if (hurry || !eng.Asleep) look.WaitOne(hurry ? 4000 : 15000);
            else while (eng.Asleep && !look.WaitOne(1000)) { }  // no questions while the grid sleeps, unless somebody opens the dashboard
        }
    }

    void Round() {
        string[] list; lock (eng.Cfg.servers) list = eng.Cfg.servers.ToArray();
        var found = new Api.Found[list.Length]; var threads = new List<Thread>();
        for (int i = 0; i < list.Length; i++) {
            int k = i; var t = new Thread(() => { found[k] = Api.Look(list[k]); }) { IsBackground = true };
            t.Start(); threads.Add(t);
        }
        foreach (var t in threads) t.Join(8000);
        bool save = false, wake;
        lock (gate) {
            for (int i = 0; i < list.Length; i++) {
                Seen s; if (!urls.TryGetValue(list[i], out s)) urls[list[i]] = s = new Seen();
                var f = found[i];
                if (f == null) { if (s.misses < 99) s.misses++; continue; }
                if (f.name != null && f.name != s.name) { s.name = f.name; save = true; }
                s.role = f.role; s.term = f.term; s.ms = f.ms; s.at = Now; s.misses = 0;
            }
            var names = new Dictionary<string, bool>();
            foreach (string u in list) { var s = urls[u]; if (s.name != null) { bool was; names.TryGetValue(s.name, out was); names[s.name] = was || s.Up; } }
            foreach (var kv in names) {
                bool was; bool known = up.TryGetValue(kv.Key, out was);
                if (known ? was != kv.Value : !kv.Value) { Note(kv.Value ? "up" : "down", kv.Key, kv.Value ? "answers this PC again" : "stopped answering this PC"); save = true; }
                up[kv.Key] = kv.Value;
            }
            string u1 = Lead(list), now = u1 == null ? null : urls[u1].name ?? u1;
            if (now != null && now != lead) { if (lead != null) { Note("charge", now, "took charge"); save = true; } lead = now; }
            wake = u1 != null && urls[u1].term >= eng.Api.Term;
            var pic = new StringBuilder(u1);
            foreach (var kv in names) pic.Append('|').Append(kv.Key).Append(kv.Value);
            if (pic.ToString() != picture) { picture = pic.ToString(); stamp++; }
            ready = true;
        }
        if (save) Save();
        if (wake) eng.ServerIsBack();
    }

    void Note(string kind, string server, string text) {
        var o = new Obj(); o["t"] = Now; o["kind"] = kind; o["server"] = server; o["text"] = text;
        events.Insert(0, o); while (events.Count > 60) events.RemoveAt(events.Count - 1);
    }

    void Save() {
        try {
            var d = new Obj(); var n = new Obj();
            lock (gate) {
                foreach (var kv in urls) if (kv.Value.name != null) n[kv.Key] = kv.Value.name;
                d["names"] = n; d["events"] = events; Directory.CreateDirectory(Path.GetDirectoryName(StateFile));
                File.WriteAllText(StateFile, Write(d), new UTF8Encoding(false));
            }
        } catch { }
    }

    string Lead(string[] list) {
        string best = null;
        foreach (string u in list) { var s = urls[u]; if (s.Up && s.role != "copy" && (best == null || s.term > urls[best].term)) best = u; }
        return best;
    }

    // Addresses to ask for the dashboard's data, the best first.
    public List<string> Sources() {
        string[] list; lock (eng.Cfg.servers) list = eng.Cfg.servers.ToArray();
        lock (gate) {
            var r = new List<string>();
            foreach (string u in list) if (!urls.ContainsKey(u)) urls[u] = new Seen();
            string first = Lead(list);
            if (first != null) r.Add(first);
            foreach (string u in list) if (u != first && urls[u].Up) r.Add(u);
            r.Sort(first == null ? 0 : 1, first == null ? r.Count : r.Count - 1, Comparer<string>.Create((a, b) => urls[a].ms.CompareTo(urls[b].ms)));
            return r;
        }
    }

    static object Get(Obj d, string k) { object v; return d.TryGetValue(k, out v) ? v : null; }

    // Turns a server's overview into this PC's view of the grid. `live`: it was fetched just now, and not remembered.
    public Obj View(Obj d, bool live, double fetched) {
        var servers = new ArrayList(); var had = new HashSet<string>();
        lock (gate) {
            var by = new Dictionary<string, KeyValuePair<string, Seen>>();
            foreach (var kv in urls) {
                if (kv.Value.name == null) continue;
                KeyValuePair<string, Seen> old;
                if (!by.TryGetValue(kv.Value.name, out old) || (kv.Value.Up && (!old.Value.Up || kv.Value.ms < old.Value.ms))) by[kv.Value.name] = kv;
            }
            Func<string, Obj> pc = name => {
                KeyValuePair<string, Seen> s; var o = new Obj();
                bool ok = by.TryGetValue(name, out s) && s.Value.Up;
                o["up"] = ok; if (ok) { o["ms"] = s.Value.ms; o["url"] = s.Key; }
                return o;
            };
            var self = Get(d, "server") as Obj ?? new Obj();
            string me = Get(self, "name") as string ?? "";
            self["pc"] = pc(me); self["offline"] = !live; d["server"] = self; had.Add(me);
            foreach (object x in Get(d, "servers") as ArrayList ?? new ArrayList()) {
                var s = x as Obj; if (s == null) continue;
                string n = Get(s, "name") as string ?? "";
                var p = pc(n); s["pc"] = p;
                s["online"] = (bool)p["up"] || (live && true.Equals(Get(s, "online")));
                servers.Add(s); had.Add(n);
            }
            foreach (var kv in by) {
                if (!had.Add(kv.Key)) continue;
                var s = new Obj(); var p = pc(kv.Key);
                s["name"] = kv.Key; s["online"] = p["up"]; s["pc"] = p; s["role"] = kv.Value.Value.role == "primary" && kv.Key == lead ? "primary" : "copy"; s["state"] = ""; s["note"] = "";
                s["urls"] = new[] { kv.Value.Key }; s["seen"] = kv.Value.Value.at; s["host"] = null;
                foreach (string z in new[] { "rev", "behind", "files", "stored_bytes", "disk_free", "disk_total", "verified" }) s[z] = 0;
                servers.Add(s);
            }
            d["servers"] = servers;
            if (events.Count > 0 || !live) d["events"] = events.Clone();
        }
        double now = Convert.ToDouble(Get(d, "now") ?? 0);
        if (!live) { now += Math.Max(0, Now - fetched); d["now"] = now; }
        var devices = Get(d, "devices") as ArrayList ?? new ArrayList(); Obj mine = null;
        foreach (object x in devices) {
            var m = x as Obj; if (m == null) continue;
            if (!live) m["online"] = false;
            if ((Get(m, "name") as string) == eng.Cfg.device) mine = m;
        }
        if (mine == null) { mine = new Obj(); mine["name"] = eng.Cfg.device; mine["addr"] = ""; devices.Add(mine); d["devices"] = devices; }
        mine["online"] = true; mine["version"] = Program.Version;
        if (!live || !mine.ContainsKey("status")) { mine["status"] = eng.Offline ? "waiting for a server" : eng.Status; mine["seen"] = now; }
        var l = new Obj();
        l["device"] = eng.Cfg.device; l["version"] = Program.Version; l["live"] = live; l["known"] = fetched; l["stamp"] = Stamp; l["syncing"] = !eng.Offline;
        d["local"] = l;
        return d;
    }
}

class LocalDashboard {
    readonly SyncEngine eng;
    readonly Watcher watch;
    readonly string key;
    TcpListener listener;
    int port, streams;
    readonly object gate = new object();
    string lastJson; double lastAt, savedAt;
    static string CacheFile { get { return Path.Combine(Program.Home, "state", "overview.json"); } }

    public string Url { get { return "http://127.0.0.1:" + port + "/?key=" + key; } }

    // A program that this one starts (an update) must not take the port along.
    [System.Runtime.InteropServices.DllImport("kernel32.dll")] static extern bool SetHandleInformation(IntPtr handle, uint mask, uint flags);
    static void KeepHere(Socket s) { SetHandleInformation(s.Handle, 1, 0); }

    // Null when it is turned off or no port is free.
    public static LocalDashboard Start(SyncEngine e, Watcher w) {
        if (e.Cfg.dashboard <= 0) return null;
        var d = new LocalDashboard(e, w);
        int tries = 0;
        for (int p = e.Cfg.dashboard; p < e.Cfg.dashboard + 10 && p < 65536; p++) {  // a second set-up on this PC takes the next one
            try {
                d.listener = new TcpListener(IPAddress.Loopback, p) { ExclusiveAddressUse = true };
                d.listener.Start(); KeepHere(d.listener.Server); d.port = p; break;
            } catch (SocketException) { if (p == e.Cfg.dashboard && tries++ < 6) { Thread.Sleep(500); p--; } }  // the version before this one may just be ending
        }
        if (d.port == 0) { Log.Write("no free port for this PC's own dashboard"); return null; }
        try { File.WriteAllText(Path.Combine(Program.Home, "state", "dashboard-port.txt"), d.port.ToString()); } catch { }
        new Thread(d.Accept) { IsBackground = true, Name = "dashboard" }.Start();
        Log.Write("this PC's own dashboard is on http://127.0.0.1:" + d.port);
        return d;
    }

    LocalDashboard(SyncEngine e, Watcher w) {
        eng = e; watch = w;
        using (var h = SHA256.Create()) key = BitConverter.ToString(h.ComputeHash(Encoding.UTF8.GetBytes("relaygrid-local:" + e.Cfg.token))).Replace("-", "").ToLowerInvariant().Substring(0, 40);
        Directory.CreateDirectory(Path.GetDirectoryName(CacheFile));
        try {
            string[] two = File.ReadAllText(CacheFile, Encoding.UTF8).Split(new[] { '\n' }, 2);
            lastAt = double.Parse(two[0], System.Globalization.CultureInfo.InvariantCulture); Watcher.Read(two[1]); lastJson = two[1];
        } catch { lastJson = null; }
    }

    void Accept() {
        while (true) {
            TcpClient c;
            try { c = listener.AcceptTcpClient(); KeepHere(c.Client); } catch { Thread.Sleep(1000); continue; }
            new Thread(() => {
                using (c) {
                    try { c.NoDelay = true; c.ReceiveTimeout = 10000; c.SendTimeout = 30000; var s = c.GetStream(); Handle(s); s.Flush(); }
                    catch (Exception) { }  // the browser went away
                }
            }) { IsBackground = true, Name = "dashboard request" }.Start();
        }
    }

    static string Line(Stream s, ref int left) {
        var sb = new StringBuilder();
        while (true) {
            int b = s.ReadByte();
            if (b < 0 || --left < 0) throw new IOException("bad request");
            if (b == '\n') return sb.ToString().TrimEnd('\r');
            sb.Append((char)b);
        }
    }

    static void Send(Stream s, int code, string type, byte[] body, string more = "") {
        byte[] h = Encoding.ASCII.GetBytes("HTTP/1.1 " + code + " " + (code == 200 ? "OK" : code == 302 ? "Found" : "Error") + "\r\nContent-Type: " + type + "\r\nContent-Length: " + body.Length +
            "\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nX-Frame-Options: SAMEORIGIN\r\nReferrer-Policy: no-referrer\r\nConnection: close\r\n" + more + "\r\n");
        s.Write(h, 0, h.Length); s.Write(body, 0, body.Length);
    }
    static void Send(Stream s, int code, string json, string more = "") { Send(s, code, "application/json", Encoding.UTF8.GetBytes(json), more); }

    string Cookie { get { return "Set-Cookie: relaygrid_local=" + key + "; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict\r\n"; } }

    void Handle(Stream s) {
        int left = 32768;
        string[] first = Line(s, ref left).Split(' ');
        if (first.Length != 3) return;
        string method = first[0], target = first[1], line;
        var head = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        while ((line = Line(s, ref left)) != "") { int i = line.IndexOf(':'); if (i > 0) head[line.Substring(0, i).Trim()] = line.Substring(i + 1).Trim(); }
        string host, v;
        head.TryGetValue("Host", out host);
        byte[] body = new byte[0];
        if (method == "POST") {
            int n = 0; if (head.TryGetValue("Content-Length", out v) && (!int.TryParse(v, out n) || n < 0 || n > 65536)) { Send(s, 413, "{\"error\":\"too large\"}"); return; }
            body = new byte[n]; for (int at = 0; at < n;) { int r = s.Read(body, at, n - at); if (r <= 0) return; at += r; }
        }
        // Another website must not be able to use this page: not through a name of its own, nor with a form.
        if (host != "127.0.0.1:" + port && host != "localhost:" + port) { Send(s, 403, "{\"error\":\"wrong host\"}"); return; }
        if (method == "POST" && head.TryGetValue("Origin", out v) && v != "http://" + host) { Send(s, 403, "{\"error\":\"wrong origin\"}"); return; }
        if (method != "GET" && method != "POST") { Send(s, 405, "{\"error\":\"not here\"}"); return; }
        int q = target.IndexOf('?');
        string path = q < 0 ? target : target.Substring(0, q), query = q < 0 ? "" : target.Substring(q);
        if (method == "GET" && (path == "/" || path == "/index.html")) {
            if (query == "?key=" + key) { Send(s, 302, "text/plain", new byte[0], Cookie + "Location: /\r\n"); return; }
            using (var m = new MemoryStream())
            using (var page = System.Reflection.Assembly.GetExecutingAssembly().GetManifestResourceStream("dashboard.html")) { page.CopyTo(m); Send(s, 200, "text/html; charset=utf-8", m.ToArray()); }
            return;
        }
        if (!path.StartsWith("/api/v1/")) { Send(s, 404, "{\"error\":\"not found\"}"); return; }
        if (path == "/api/v1/login") {
            object t = null; try { Watcher.Read(Encoding.UTF8.GetString(body)).TryGetValue("token", out t); } catch { }
            if ((t as string) == eng.Cfg.token) { Send(s, 200, "{\"ok\":true}", Cookie); return; }
            Thread.Sleep(1000); Send(s, 401, "{\"error\":\"wrong token\"}"); return;
        }
        if (path == "/api/v1/logout") { Send(s, 200, "{\"ok\":true}", "Set-Cookie: relaygrid_local=; Path=/; Max-Age=0\r\n"); return; }
        bool ok = false;
        if (head.TryGetValue("Cookie", out v)) foreach (string one in v.Split(';')) if (one.Trim() == "relaygrid_local=" + key) ok = true;
        if (!ok) { Send(s, 401, "{\"error\":\"unauthorized\"}"); return; }
        watch.Viewed();
        for (int i = 0; i < 40 && !watch.Ready; i++) Thread.Sleep(100);
        if (method == "POST" && !Regex.IsMatch(path, "^/api/v1/(servers/promote|spaces/[a-z0-9-]+/restore)$")) { Send(s, 404, "{\"error\":\"not found\"}"); return; }
        if (path == "/api/v1/overview") Overview(s);
        else if (path == "/api/v1/wait") Wait(s, query);
        else if (path == "/api/v1/live") Live(s);
        else Forward(s, method, target, body);
    }

    // As a browser would ask, so that looking at the dashboard doesn't count as syncing.
    HttpWebRequest Ask(string method, string url, int ms) {
        var r = (HttpWebRequest)WebRequest.Create(url);
        r.Method = method; r.Timeout = ms; r.ReadWriteTimeout = ms; r.Proxy = null; r.AllowAutoRedirect = false; r.KeepAlive = false;
        r.ServicePoint.ConnectionLimit = 64;  // open pages must not keep the sync waiting
        r.Headers["Cookie"] = "relaygrid=" + eng.Cfg.token;
        return r;
    }

    string Fetch(string url, int ms) {
        using (var resp = Ask("GET", url, ms).GetResponse())
        using (var sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8)) return sr.ReadToEnd();
    }

    void Overview(Stream s) {
        foreach (string u in watch.Sources()) {
            try {
                string json = Fetch(u + "/api/v1/overview", 8000);
                var d = Watcher.Read(json); double now = Watcher.Now;
                lock (gate) {
                    lastJson = json; lastAt = now;
                    if (now - savedAt > 60) { savedAt = now; try { File.WriteAllText(CacheFile, now.ToString(System.Globalization.CultureInfo.InvariantCulture) + "\n" + json, new UTF8Encoding(false)); } catch { } }
                }
                Send(s, 200, Watcher.Write(watch.View(d, true, now)));
                return;
            } catch (WebException) { } catch (IOException) { if (!s.CanWrite) return; } catch (ArgumentException) { }
        }
        string old; double at; lock (gate) { old = lastJson; at = lastAt; }
        Obj known = old != null ? Watcher.Read(old) : Watcher.Read("{\"now\":" + (long)Watcher.Now + ",\"rev\":0,\"version\":\"" + Program.Version + "\",\"uptime\":0,\"devices\":[],\"launchers\":[],\"recent\":[],\"servers\":[],\"events\":[],\"host\":null," +
            "\"server\":{\"name\":\"No server yet\",\"role\":\"primary\",\"state\":\"\"},\"lock\":{\"held\":false,\"device\":null,\"app\":null,\"since\":0,\"seen\":0},\"storage\":{\"versions\":0,\"stored_bytes\":0,\"disk_free\":0,\"disk_total\":1},\"activity\":{\"start\":" + ((long)Watcher.Now / 3600 - 47) * 3600 + ",\"hours\":48,\"series\":{}},\"traffic\":null}");
        Send(s, 200, Watcher.Write(watch.View(known, false, at)));
    }

    void Wait(Stream s, string query) {
        var m = Regex.Match(query, @"[?&]since=(\d+)"); long since = m.Success ? long.Parse(m.Groups[1].Value) : 0;
        foreach (string u in watch.Sources()) {
            try {
                var d = Watcher.Read(Fetch(u + "/api/v1/wait?since=" + since + "&timeout=5", 12000));
                d["stamp"] = watch.Stamp; Send(s, 200, Watcher.Write(d)); return;
            } catch (WebException) { }
        }
        long was = watch.Stamp; for (int i = 0; i < 10 && watch.Stamp == was; i++) Thread.Sleep(500);
        Obj l = null; lock (gate) if (lastJson != null) l = Watcher.Read(lastJson);
        var r = new Obj(); r["rev"] = l != null ? l["rev"] : 0; r["stamp"] = watch.Stamp;
        r["lock"] = l != null ? l["lock"] : Watcher.Read("{\"held\":false,\"device\":null}");
        Send(s, 200, Watcher.Write(r));
    }

    void Live(Stream s) {
        if (Interlocked.Increment(ref streams) > 12) { Interlocked.Decrement(ref streams); Send(s, 503, "{\"error\":\"too many pages\"}"); return; }
        try {
            byte[] h = Encoding.ASCII.GetBytes("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n");
            var from = watch.Sources();
            if (from.Count == 0) {  // stays open until a server is there; the browser then connects again
                s.Write(h, 0, h.Length);
                byte[] hi = Encoding.ASCII.GetBytes("retry: 1000\ndata: {\"kind\":\"hello\",\"moving\":[]}\n\n"), ping = Encoding.ASCII.GetBytes(": waiting\n\n");
                s.Write(hi, 0, hi.Length);
                while (watch.Sources().Count == 0) { Thread.Sleep(2000); watch.Viewed(); s.Write(ping, 0, ping.Length); }
                return;
            }
            var r = Ask("GET", from[0] + "/api/v1/live", 60000);
            try {
                using (var resp = r.GetResponse()) using (var i = resp.GetResponseStream()) {
                    s.Write(h, 0, h.Length);
                    var b = new byte[16384]; int n;
                    while ((n = i.Read(b, 0, b.Length)) > 0) {
                        s.Write(b, 0, n); watch.Viewed();
                        var now = watch.Sources(); if (now.Count > 0 && now[0] != from[0]) break;  // another one is in charge
                    }
                }
            } finally { r.Abort(); }
        } finally { Interlocked.Decrement(ref streams); }
    }

    void Forward(Stream s, string method, string target, byte[] body) {
        foreach (string u in watch.Sources()) {
            HttpWebResponse resp;
            try {
                var r = Ask(method, u + target, 120000);
                if (method == "POST") { r.ContentType = "application/json"; r.ContentLength = body.Length; using (var o = r.GetRequestStream()) o.Write(body, 0, body.Length); }
                resp = (HttpWebResponse)r.GetResponse();
            } catch (WebException e) {
                resp = e.Response as HttpWebResponse;
                if (resp == null && method == "GET") continue;  // gone: ask the next one
                if (resp == null) break;
            }
            using (resp) using (var i = resp.GetResponseStream()) {
                var h = new StringBuilder("HTTP/1.1 " + (int)resp.StatusCode + " Answer\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n");
                foreach (string k in new[] { "Content-Type", "Content-Length", "Content-Disposition" }) if (resp.Headers[k] != null) h.Append(k + ": " + resp.Headers[k] + "\r\n");
                byte[] b = Encoding.UTF8.GetBytes(h + "\r\n"); s.Write(b, 0, b.Length); i.CopyTo(s, 1 << 16);
            }
            return;
        }
        Send(s, 503, "{\"error\":\"no sync server can be reached right now\"}");
    }
}
