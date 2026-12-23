"""The dashboard on this machine itself: http://127.0.0.1:8791, whatever happens to the servers.

The same as clients/windows/LocalDashboard.cs. Watcher asks every known server every few seconds whether it is there,
wakes the sync as soon as one is, and writes down what goes away and comes back. The page is the servers' own; requests are
passed on to the server in charge, or to a copy when there is none, and when nothing answers the last known state is shown.
Only programs on this machine can reach it, and they need the key that `relaygrid.py dashboard` prints.
"""
import hashlib, http.client, http.server, json, os, re, shutil, threading, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
NOTHING = {"rev": 0, "uptime": 0, "devices": [], "launchers": [], "recent": [], "servers": [], "events": [], "host": None, "traffic": None,
           "server": {"name": "No server yet", "role": "primary", "state": ""}, "storage": {"versions": 0, "stored_bytes": 0, "disk_free": 0, "disk_total": 1},
           "lock": {"held": False, "device": None, "app": None, "since": 0, "seen": 0}}


def key_of(cfg):
    return hashlib.sha256(("relaygrid-local:" + cfg["token"]).encode()).hexdigest()[:40]


class Watcher:
    def __init__(self, sync, home, version, log):
        self.sync, self.cfg, self.version, self.log = sync, sync.cfg, version, log
        self.file = os.path.join(home, "state", "servers.json")
        self.gate, self.look = threading.RLock(), threading.Event()
        self.urls, self.up, self.events, self.lead, self.picture, self.stamp, self.ready, self.last_view = {}, {}, [], None, None, 1, False, 0
        try:
            with open(self.file, encoding="utf-8") as f:
                d = json.load(f)
            self.urls = {u: self.blank(n) for u, n in d["names"].items()}
            self.events = d["events"]
        except (OSError, ValueError, KeyError, AttributeError):
            pass
        threading.Thread(target=self.loop, daemon=True).start()

    @staticmethod
    def blank(name=None):
        return {"name": name, "role": None, "term": 0, "ms": 0, "misses": 99, "at": 0}

    def viewed(self):
        first, self.last_view = time.time() - self.last_view > 60, time.time()
        if first:
            self.look.set()

    def loop(self):
        while True:
            try:
                self.round()
            except Exception as e:
                self.log(f"watching the servers: {e}")
            hurry = self.sync.offline or time.time() - self.last_view < 60
            if hurry or not self.sync.asleep:
                self.look.wait(4 if hurry else 15)
            else:  # no questions while the grid sleeps, unless somebody opens the dashboard
                while self.sync.asleep and not self.look.wait(1):
                    pass
            self.look.clear()

    def round(self):
        urls, found = list(self.cfg["servers"]), {}

        def look(u):
            t = time.monotonic()
            try:
                with opener.open(u + "/api/v1/health", timeout=3) as r:
                    found[u] = (json.load(r), int((time.monotonic() - t) * 1000))
            except (OSError, ValueError, http.client.HTTPException):
                pass
        ts = [threading.Thread(target=look, args=(u,), daemon=True) for u in urls]
        [t.start() for t in ts]
        [t.join(8) for t in ts]
        found, save = dict(found), False
        with self.gate:
            for u in urls:
                s = self.urls.setdefault(u, self.blank())
                if u not in found:
                    s["misses"] += 1
                    continue
                h, ms = found[u]
                save |= bool(h.get("name")) and h["name"] != s["name"]
                s.update(name=h.get("name") or s["name"], role=h.get("role", "primary"), term=h.get("term", 1), ms=ms, at=time.time(), misses=0)
            names = {}
            for u in urls:
                if self.urls[u]["name"]:
                    names[self.urls[u]["name"]] = names.get(self.urls[u]["name"], False) or self.is_up(u)
            for n, up in names.items():
                if self.up.get(n, True) != up:
                    self.note("up" if up else "down", n, "answers this PC again" if up else "stopped answering this PC")
                    save = True
                self.up[n] = up
            u = self.leader(urls)
            now = u and (self.urls[u]["name"] or u)
            if now and now != self.lead:
                if self.lead:
                    self.note("charge", now, "took charge")
                    save = True
                self.lead = now
            wake = u and self.urls[u]["term"] >= self.sync.api.term
            if (u, names) != self.picture:
                self.picture = (u, names)
                self.stamp += 1
            self.ready = True
            if save:
                try:
                    os.makedirs(os.path.dirname(self.file), exist_ok=True)
                    with open(self.file, "w", encoding="utf-8") as f:
                        json.dump({"names": {u: s["name"] for u, s in self.urls.items() if s["name"]}, "events": self.events}, f)
                except OSError:
                    pass
        if wake and self.sync.offline:
            self.sync.back.set()

    def note(self, kind, server, text):
        self.events = [dict(t=time.time(), kind=kind, server=server, text=text), *self.events][:60]

    def is_up(self, u):
        return self.urls[u]["misses"] < 2

    def leader(self, urls):
        return max((u for u in urls if u in self.urls and self.is_up(u) and self.urls[u]["role"] != "copy"), key=lambda u: self.urls[u]["term"], default=None)

    def sources(self):
        """Addresses to ask for the dashboard's data, the best first."""
        with self.gate:
            urls = list(self.cfg["servers"])
            first = self.leader(urls)
            return [first] * bool(first) + sorted((u for u in urls if u != first and u in self.urls and self.is_up(u)), key=lambda u: self.urls[u]["ms"])

    def view(self, d, live, fetched):
        """Turns a server's overview into this machine's view of the grid. `live`: fetched just now, not remembered."""
        with self.gate:
            by = {}
            for u, s in self.urls.items():
                if s["name"] and (s["name"] not in by or (not self.is_up(u), s["ms"]) < (not self.is_up(by[s["name"]]), self.urls[by[s["name"]]]["ms"])):
                    by[s["name"]] = u

            def pc(name):
                u = by.get(name)
                return {"up": True, "ms": self.urls[u]["ms"], "url": u} if u and self.is_up(u) else {"up": False}
            me = d["server"].get("name", "")
            d["server"].update(pc=pc(me), offline=not live)
            for s in d["servers"]:
                s["pc"] = pc(s["name"])
                s["online"] = s["pc"]["up"] or (live and s["online"])
            for n, u in by.items():
                if n != me and n not in [s["name"] for s in d["servers"]]:
                    d["servers"].append(dict(dict.fromkeys(("rev", "behind", "files", "stored_bytes", "disk_free", "disk_total", "verified"), 0), name=n,
                                             online=self.is_up(u), pc=pc(n), urls=[u], seen=self.urls[u]["at"], host=None, state="", note="",
                                             role="primary" if self.urls[u]["role"] == "primary" and n == self.lead else "copy"))
            if self.events or not live:
                d["events"] = list(self.events)
        if not live:
            d["now"] += max(0, time.time() - fetched)
        for m in d["devices"]:
            m["online"] = m["online"] and live
        name = self.cfg["device"]
        mine = next((m for m in d["devices"] if m["name"] == name), None)
        if not mine:
            mine = {"name": name, "addr": ""}
            d["devices"].append(mine)
        mine.update(online=True, version=self.version)
        if not live or "status" not in mine:
            mine.update(status="waiting for a server" if self.sync.offline else self.sync.status, seen=d["now"])
        d["local"] = dict(device=name, version=self.version, live=live, known=fetched, stamp=self.stamp, syncing=not self.sync.offline)
        return d


def start(sync, home, version, log):
    """Starts both. The port is "dashboard" in config.json; 0 turns the page off, the watching goes on."""
    watch, cfg = Watcher(sync, home, version, log), sync.cfg
    first = cfg.get("dashboard", 8791)
    if not first:
        return
    key, cache, gate, state = key_of(cfg), os.path.join(home, "state", "overview.json"), threading.Lock(), {"last": None, "at": 0, "saved": 0}
    streams = threading.BoundedSemaphore(12)
    try:
        with open(cache, encoding="utf-8") as f:
            at, text = f.read().split("\n", 1)
        json.loads(text)
        state.update(last=text, at=float(at))
    except (OSError, ValueError):
        pass

    def ask(method, url, timeout, body=None):  # as a browser would, so that looking at the dashboard doesn't count as syncing
        return opener.open(urllib.request.Request(url, body, {"Cookie": "relaygrid=" + cfg["token"], "Content-Type": "application/json"}, method=method), timeout=timeout)

    def page():
        for p in (os.path.join(HERE, "dashboard.html"), os.path.join(HERE, "..", "..", "server", "dashboard.html"), os.path.join(home, "state", "dashboard.html")):
            if os.path.isfile(p):
                with open(p, "rb") as f:
                    return f.read()
        for u in watch.sources():
            try:
                with ask("GET", u + "/", 10) as r:
                    b = r.read()
                with open(os.path.join(home, "state", "dashboard.html"), "wb") as f:
                    f.write(b)
                return b
            except (OSError, http.client.HTTPException):
                pass
        return b"The dashboard comes from a server the first time, and none answers. Reload this page later."

    class Page(http.server.BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, *a):
            pass

        def send(self, code, body, kind="application/json", **more):
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            for k, v in {"Content-Type": kind, "Content-Length": len(body), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                         "X-Frame-Options": "SAMEORIGIN", "Referrer-Policy": "no-referrer", **{k.replace("_", "-"): v for k, v in more.items()}}.items():
                self.send_header(k, str(v))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            try:
                self.answer(b"")
            except (OSError, http.client.HTTPException):
                self.close_connection = True  # the browser went away

        def do_POST(self):
            n = self.headers.get("Content-Length") or "0"
            if not n.isdigit() or int(n) > 65536:
                return self.send(413, {"error": "too large"})
            try:
                self.answer(self.rfile.read(int(n)))
            except (OSError, http.client.HTTPException):
                self.close_connection = True

        def answer(self, body):
            host, post = self.headers.get("Host"), self.command == "POST"
            # Another website must not be able to use this page: not through a name of its own, nor with a form.
            if host not in (f"127.0.0.1:{port}", f"localhost:{port}") or post and self.headers.get("Origin", "http://" + host) != "http://" + host:
                return self.send(403, {"error": "wrong host"})
            path, _, query = self.path.partition("?")
            cookie = f"relaygrid_local={key}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict"
            if not post and path in ("/", "/index.html"):
                if query == "key=" + key:
                    return self.send(302, b"", "text/plain", Location="/", Set_Cookie=cookie)
                return self.send(200, page(), "text/html; charset=utf-8")
            if not path.startswith("/api/v1/"):
                return self.send(404, {"error": "not found"})
            if path == "/api/v1/login":
                try:
                    ok = json.loads(body)["token"] == cfg["token"]
                except (ValueError, KeyError, TypeError):
                    ok = False
                if ok:
                    return self.send(200, {"ok": True}, Set_Cookie=cookie)
                time.sleep(1)
                return self.send(401, {"error": "wrong token"})
            if path == "/api/v1/logout":
                return self.send(200, {"ok": True}, Set_Cookie="relaygrid_local=; Path=/; Max-Age=0")
            if "relaygrid_local=" + key not in [c.strip() for c in self.headers.get("Cookie", "").split(";")]:
                return self.send(401, {"error": "unauthorized"})
            watch.viewed()
            for _ in range(40):
                if not watch.ready:
                    time.sleep(.1)
            if post and not re.fullmatch(r"/api/v1/(servers/promote|spaces/[a-z0-9-]+/restore)", path):
                return self.send(404, {"error": "not found"})
            if path == "/api/v1/overview":
                return self.overview()
            if path == "/api/v1/wait":
                return self.wait(query)
            if path == "/api/v1/live":
                return self.live()
            self.forward(body if post else None)

        def overview(self):
            for u in watch.sources():
                try:
                    with ask("GET", u + "/api/v1/overview", 8) as r:
                        text = r.read().decode()
                    d, now = json.loads(text), time.time()
                except (OSError, ValueError, http.client.HTTPException):
                    continue
                with gate:
                    state.update(last=text, at=now)
                    if now - state["saved"] > 60:
                        state["saved"] = now
                        with open(cache, "w", encoding="utf-8") as f:
                            f.write(f"{now}\n{text}")
                return self.send(200, watch.view(d, True, now))
            with gate:
                text, at = state["last"], state["at"]
            now = time.time()
            self.send(200, watch.view(json.loads(text if text else json.dumps(dict(NOTHING, now=now, version=version, activity={
                "start": (int(now) // 3600 - 47) * 3600, "hours": 48, "series": {}}))), False, at if text else now))

        def wait(self, query):
            since = urllib.parse.parse_qs(query).get("since", ["0"])[0]
            for u in watch.sources():
                try:
                    with ask("GET", f"{u}/api/v1/wait?since={int(since) if since.isdigit() else 0}&timeout=5", 12) as r:
                        return self.send(200, dict(json.load(r), stamp=watch.stamp))
                except (urllib.error.URLError, TimeoutError, ValueError, http.client.HTTPException):
                    continue
            was, end = watch.stamp, time.time() + 5
            while watch.stamp == was and time.time() < end:
                time.sleep(.5)
            d = json.loads(state["last"]) if state["last"] else NOTHING
            self.send(200, {"rev": d["rev"], "lock": d["lock"], "stamp": watch.stamp})

        def live(self):
            if not streams.acquire(blocking=False):
                return self.send(503, {"error": "too many pages"})
            try:
                came = watch.sources()
                source = ask("GET", came[0] + "/api/v1/live", 60) if came else None
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if not source:  # stays open until a server is there; the browser then connects again
                    self.wfile.write(b'retry: 1000\ndata: {"kind":"hello","moving":[]}\n\n')
                    while not watch.sources():
                        time.sleep(2)
                        watch.viewed()
                        self.wfile.write(b": waiting\n\n")
                    return
                with source:
                    while b := source.read1(16384):
                        self.wfile.write(b)
                        watch.viewed()
                        now = watch.sources()
                        if now and now[0] != came[0]:  # another one is in charge
                            break
            finally:
                streams.release()

        def forward(self, body):
            for u in watch.sources():
                try:
                    r = ask(self.command, u + self.path, 120, body)
                except urllib.error.HTTPError as e:
                    r = e
                except (OSError, http.client.HTTPException):
                    if body is None:
                        continue  # gone: ask the next one
                    break
                with r:
                    self.send_response(r.status)
                    for k in ("Content-Type", "Content-Length", "Content-Disposition"):
                        if r.headers.get(k):
                            self.send_header(k, r.headers[k])
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    shutil.copyfileobj(r, self.wfile)
                return
            self.send(503, {"error": "no sync server can be reached right now"})

    class Server(http.server.ThreadingHTTPServer):
        daemon_threads, allow_reuse_address = True, os.name != "nt"  # on Windows it would share a port that is in use

        def handle_error(self, *a):
            pass
    for port in range(first, min(first + 10, 65536)):  # a second set-up on this machine takes the next one
        try:
            srv = Server(("127.0.0.1", port), Page)
            break
        except OSError:
            continue
    else:
        return log("no free port for this machine's own dashboard")
    os.makedirs(os.path.join(home, "state"), exist_ok=True)
    with open(os.path.join(home, "state", "dashboard-port.txt"), "w") as f:
        f.write(str(port))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"this machine's own dashboard is on http://127.0.0.1:{port} (relaygrid.py dashboard prints the link)")
