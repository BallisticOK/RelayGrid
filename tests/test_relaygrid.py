"""End-to-end tests: real servers and real clients on this machine. Standard library only, about a minute.

    python -m unittest discover -s tests -v
"""
import functools, hashlib, http.client, http.server, json, os, socket, sqlite3, subprocess, sys, tempfile, threading, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN = "test-token"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Grid(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="relaygrid-test-", ignore_cleanup_errors=True)
        self.dir, self.procs, self.ports = self.tmp.name, {}, {}

    def tearDown(self):
        for n in list(self.procs):
            self.stop(n)
        self.tmp.cleanup()

    # -- servers
    def start(self, *names, first=None, wait=True, **extra):
        for n in names:
            self.ports.setdefault(n, free_port())
        for n in names:
            env = {k: v for k, v in os.environ.items() if not k.startswith(("RELAYGRID_", "GTA6SYNC_"))}
            env.update(RELAYGRID_DATA=os.path.join(self.dir, n), RELAYGRID_TOKEN=TOKEN, RELAYGRID_PORT=str(self.ports[n]), RELAYGRID_NAME=n,
                       RELAYGRID_TAKEOVER="4", RELAYGRID_URLS=self.url(n), RELAYGRID_PEERS=",".join(f"{o}={self.url(o)}" for o in self.ports if o != n), **extra)
            if first and n != first:
                env["RELAYGRID_PRIMARY"] = self.url(first)
            with open(os.path.join(self.dir, n + ".log"), "a") as out:
                self.procs[n] = subprocess.Popen([sys.executable, "-B", os.path.join(ROOT, "server", "app.py")], env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        for n in names if wait else ():
            self.until(lambda: self.health(n), f"{n} starts")

    def stop(self, n):
        p = self.procs.pop(n)
        p.kill()
        p.wait()

    def url(self, n):
        return f"http://127.0.0.1:{self.ports[n]}"

    def req(self, n, method, path, body=None, token=TOKEN):
        c = http.client.HTTPConnection("127.0.0.1", self.ports[n], timeout=20)
        try:
            c.request(method, path, json.dumps(body) if isinstance(body, dict) else body, {"Authorization": "Bearer " + token})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def get(self, n, path):
        return json.loads(self.req(n, "GET", path)[1])

    def health(self, n):
        try:
            return self.get(n, "/api/v1/health")
        except OSError:
            return None

    def until(self, test, what, seconds=40):
        end = time.time() + seconds
        while time.time() < end:
            try:
                if test():
                    return
            except (OSError, KeyError, ValueError):
                pass
            time.sleep(.15)
        logs = "".join(f"\n--- {n}\n" + open(os.path.join(self.dir, n + ".log")).read()[-1500:] for n in self.ports if os.path.exists(os.path.join(self.dir, n + ".log")))
        self.fail("timed out: " + what + logs)

    # -- clients
    def client(self, name, *args, **settings):
        home, folder = os.path.join(self.dir, name, "home"), os.path.join(self.dir, name, "files")
        cfg = os.path.join(home, "config.json")
        if settings or not os.path.exists(cfg):
            os.makedirs(home, exist_ok=True)
            os.makedirs(folder, exist_ok=True)
            with open(cfg, "w") as f:
                json.dump({"device": name, "servers": [self.url(n) for n in self.ports], "token": TOKEN,
                           "spaces": {"files": {"path": folder, "ignore": settings.get("ignore", [])}}, "apps": settings.get("apps", [])}, f)
        return subprocess.run([sys.executable, "-B", os.path.join(ROOT, "clients", "python", "relaygrid.py"), *(args or ("sync",))],
                              env={**os.environ, "RELAYGRID_HOME": home}, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def agent_command(self):
        return [sys.executable, "-B", os.path.join(ROOT, "clients", "python", "relaygrid.py"), "run"]

    def sync(self, *names):
        for n in names:
            r = self.client(n)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def write(self, name, path, text, ago=30):
        f = os.path.join(self.dir, name, "files", path)
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f, "w") as h:
            h.write(text)
        os.utime(f, (time.time() - ago,) * 2)

    def read(self, name, path):
        try:
            with open(os.path.join(self.dir, name, "files", path)) as f:
                return f.read()
        except FileNotFoundError:
            return None

    def same(self, *names):
        return len({json.dumps(self.get(n, "/api/v1/replica/digest")) for n in names}) == 1

    # -- tests
    def test_two_machines(self):
        self.start("one")
        self.write("a", "notes/x.txt", "first")
        self.write("a", "cache/big.bin", "junk")
        self.client("a", ignore=["cache/"])
        self.sync("b")
        self.assertEqual(self.read("b", "notes/x.txt"), "first")
        self.assertIsNone(self.read("b", "cache/big.bin"))
        # a change, then a deletion
        self.write("b", "notes/x.txt", "second", 10)
        self.sync("b", "a")
        self.assertEqual(self.read("a", "notes/x.txt"), "second")
        self.assertEqual([v["size"] for v in self.get("one", "/api/v1/spaces/files/history?path=notes/x.txt")], [6, 5])
        # both change it: the newer one wins, the other is kept
        self.write("a", "notes/x.txt", "older edit", 9)
        self.write("b", "notes/x.txt", "newer edit", 5)
        self.sync("a", "b", "a")
        self.assertEqual((self.read("a", "notes/x.txt"), self.read("b", "notes/x.txt")), ("newer edit",) * 2)
        kept = [f for d, _, fs in os.walk(os.path.join(self.dir, "b", "home", "conflicts")) for f in fs]
        self.assertEqual(kept, ["x.txt"])
        os.remove(os.path.join(self.dir, "a", "files", "notes", "x.txt"))
        self.sync("a", "b")
        self.assertIsNone(self.read("b", "notes/x.txt"))

    def blob(self, server, text):
        sha = hashlib.sha256(text.encode()).hexdigest()
        return os.path.join(self.dir, server, "blobs", sha[:2], sha)

    def holds(self, server, text):
        try:
            with open(self.blob(server, text)) as f:
                return f.read() == text
        except FileNotFoundError:
            return False

    def spoil(self, server, text, new=None):
        """Damages a stored file (same size, so only reading it shows), or removes it."""
        p = self.blob(server, text)
        os.chmod(p, 0o644)
        if new is None:
            os.remove(p)
        else:
            with open(p, "w") as f:
                f.write(new)

    def test_servers_repair_their_files(self):
        self.start("one", "two", "three", first="one", RELAYGRID_COMPARE_AFTER="1")
        self.write("a", "x.txt", "good text")
        self.write("a", "y.txt", "other text")
        self.sync("a")
        self.until(lambda: self.holds("two", "good text") and self.holds("three", "other text"), "copied")
        prints = lambda: {self.get(n, "/api/v1/overview")["server"]["manifest"] for n in ("one", "two", "three")}
        self.until(lambda: len(prints()) == 1 and all(self.get(n, "/api/v1/overview")["server"]["verified"] for n in ("two", "three")), "all show the same manifest")
        whole = lambda n: self.get(n, "/api/v1/overview")["server"]["lacking"] == 0

        # the server in charge loses a file while running: it notices when somebody asks, and a copy has it
        self.spoil("one", "good text")
        sha = os.path.basename(self.blob("one", "good text"))
        self.req("one", "GET", "/api/v1/blobs/" + sha)
        self.until(lambda: self.holds("one", "good text") and whole("one"), "the server in charge gets a missing file from a copy")
        # damaged: whoever gets it makes the server read its own
        self.spoil("one", "good text", "bad  text")
        self.client("b")
        self.until(lambda: self.holds("one", "good text") and whole("one"), "the server in charge replaces a damaged file")
        self.sync("b")
        self.assertEqual(self.read("b", "x.txt"), "good text")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "one", "damaged", sha)))

        # damaged while it was off: found at the start
        self.stop("two")
        self.spoil("two", "other text", "OTHER TEXT")
        con = sqlite3.connect(os.path.join(self.dir, "two", "manifest.db"))  # and its manifest is wrong as well
        con.execute("UPDATE files SET size=1, sha=? WHERE path='x.txt'", ("0" * 64,))
        con.execute("INSERT INTO files SELECT space, 'ghost.txt', sha, size, mtime, deleted, rev, device, updated FROM files WHERE path='y.txt'")
        con.commit()
        con.close()
        self.start("two", RELAYGRID_COMPARE_AFTER="1")
        self.until(lambda: self.holds("two", "other text") and whole("two") and len(prints()) == 1, "a copy repairs its files and its manifest")

        # no server has it any more: a PC with that version sends it, one with another version does not
        for n in ("one", "two", "three"):  # all of them before anyone notices, or a server gets it back from the next one
            self.spoil(n, "good text")
        for n in ("one", "two", "three"):
            self.req(n, "GET", "/api/v1/blobs/" + sha)
        self.until(lambda: self.get("one", "/api/v1/spaces/files/manifest")["need"] == [sha], "the server says what it needs")
        self.write("b", "x.txt", "different", 60 * 60)
        os.rename(os.path.join(self.dir, "b", "files", "x.txt"), os.path.join(self.dir, "b", "files", "z.txt"))
        self.assertFalse(self.holds("one", "good text"))
        self.sync("a")
        self.until(lambda: all(self.holds(n, "good text") and whole(n) for n in ("one", "two", "three")), "a PC gives back what every server lost")

    def test_joining_with_files_of_its_own(self):
        self.start("one")
        self.write("a", "both.txt", "from a")
        self.write("a", "gone.txt", "x")
        self.sync("a")
        os.remove(os.path.join(self.dir, "a", "files", "gone.txt"))
        self.sync("a")
        self.write("b", "both.txt", "newer, from b", 5)
        self.write("b", "only-b.txt", "mine")
        self.write("b", "gone.txt", "old copy")
        self.sync("b", "a")
        self.assertEqual([self.read("b", p) for p in ("both.txt", "only-b.txt", "gone.txt")], ["from a", "mine", None])
        self.assertEqual(self.read("a", "only-b.txt"), "mine")
        kept = sorted(f for d, _, fs in os.walk(os.path.join(self.dir, "b", "home", "first-sync-backup")) for f in fs)
        self.assertEqual(kept, ["both.txt", "gone.txt"])

    def test_ignoring_a_synced_file_deletes_nothing(self):
        self.start("one")
        self.write("a", "keep.txt", "k")
        self.write("a", "log.txt", "l")
        self.sync("a", "b")
        self.client("a", ignore=["log.txt"])
        self.sync("a", "b")
        self.assertEqual((self.read("a", "log.txt"), self.read("b", "log.txt")), ("l", "l"))

    def test_running_program_holds_incoming_changes(self):
        self.start("one")
        self.write("a", "save.dat", "1")
        self.sync("a", "b")
        self.write("a", "save.dat", "2", 5)
        self.sync("a")
        me = os.path.basename(os.path.realpath(sys.executable))  # certainly running
        names = [me, "python", "python3", os.path.basename(sys.executable)]
        self.client("b", apps=[{"name": "My Game", "processes": names}])
        self.assertEqual(self.read("b", "save.dat"), "1")
        self.assertEqual(self.client("b", "lock", "acquire", "--app", "My Game").returncode, 0)
        r = self.client("a", "lock", "acquire")
        self.assertEqual((r.returncode, r.stdout.strip()), (3, "b"))
        self.assertEqual(self.get("one", "/api/v1/lock")["app"], "My Game")
        self.client("b", apps=[{"name": "My Game", "processes": ["surely-not-running"]}])
        self.assertEqual(self.read("b", "save.dat"), "2")

    def test_pause_syncs_nothing_until_the_program_closes(self):
        self.start("one")
        self.write("a", "save.dat", "1")
        self.sync("a", "b")
        me = os.path.basename(os.path.realpath(sys.executable))
        game = {"name": "My Game", "processes": [me, "python", "python3", os.path.basename(sys.executable)], "pause": True}
        cfg = os.path.join(self.dir, "a", "home", "config.json")

        def agent(app):
            with open(cfg) as f:
                c = json.load(f)
            with open(cfg, "w") as f:
                json.dump({**c, "apps": [app]}, f)
            self.procs["agent"] = subprocess.Popen(self.agent_command(), env={**os.environ, "RELAYGRID_HOME": os.path.dirname(cfg)},
                                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        agent(game)
        self.until(lambda: self.get("one", "/api/v1/lock")["device"] == "a", "the program is noticed")
        rev = self.get("one", "/api/v1/health")["rev"]
        self.write("a", "save.dat", "2")
        self.write("a", "new.dat", "n")
        self.write("b", "other.dat", "from b")
        self.sync("b")
        time.sleep(9)
        self.assertEqual(self.get("one", "/api/v1/health")["rev"], rev + 1)  # only b's file
        self.assertIsNone(self.read("a", "other.dat"))
        self.stop("agent")
        agent({**game, "processes": ["surely-not-running"]})
        self.until(lambda: self.read("a", "other.dat") == "from b" and self.get("one", "/api/v1/health")["rev"] == rev + 3, "everything syncs afterwards")
        self.stop("agent")
        self.sync("b")
        self.assertEqual((self.read("b", "save.dat"), self.read("b", "new.dat")), ("2", "n"))

    def test_token_and_paths(self):
        self.start("one")
        for method, path in (("GET", "/api/v1/overview"), ("GET", "/api/v1/spaces/files/manifest"), ("POST", "/api/v1/lock"), ("POST", "/api/v1/servers/promote"), ("GET", "/api/v1/replica")):
            self.assertEqual(self.req("one", method, path, token="wrong")[0], 401, path)
        self.assertEqual(self.req("one", "POST", "/api/v1/login", {"token": TOKEN}, token="")[0], 200)
        for body in ({"token": "wrong"}, {"token": None}, b"[]", b"x" * (2 << 20)):  # the last one is refused unread
            try:
                self.assertEqual(self.req("one", "POST", "/api/v1/login", body, token="")[0], 401)
            except ConnectionError:
                pass
        sha = hashlib.sha256(b"x").hexdigest()
        self.assertEqual(self.req("one", "PUT", "/api/v1/blobs/" + sha, b"x")[0], 200)
        self.assertNotEqual(self.req("one", "PUT", "/api/v1/blobs/" + "0" * 64, b"x")[0], 200)
        for bad in ("../x", "a/../../x", "a\\..\\x", "C:/x", ""):
            self.assertEqual(self.req("one", "POST", "/api/v1/spaces/files/commit", {"path": bad, "sha": sha, "size": 1, "mtime": 1, "device": "t"})[0], 400, bad)

    def test_views_without_and_with_a_layout(self):
        self.start("one")
        for p in ("photos/a.jpg", "photos/b.jpg", "todo.txt"):
            self.write("a", p, p)
        self.sync("a")
        g = self.get("one", "/api/v1/overview")["launchers"]
        self.assertEqual([(x["name"], sorted((f["name"], f["files"]) for f in x["folders"])) for x in g], [("Files", [("Other files", 1), ("photos", 2)])])
        self.stop("one")
        with open(os.path.join(self.dir, "one", "layout.json"), "w") as f:
            json.dump({"groups": [{"id": "me", "name": "Mine", "spaces": {"files": {"retention_days": 5}}, "folders": [
                {"id": "pics", "name": "Pictures", "space": "files", "match": "^photos/"}, {"id": "rest", "name": "Rest", "space": "files", "match": ".*"}]}]}, f)
        self.start("one")
        g = self.get("one", "/api/v1/overview")["launchers"]
        self.assertEqual([(x["name"], [(f["name"], f["files"]) for f in x["folders"]]) for x in g], [("Mine", [("Pictures", 2), ("Rest", 1)])])
        self.assertEqual(len(self.get("one", "/api/v1/browse?launcher=me&folder=pics")), 2)

    def test_takeover_with_three_servers(self):
        self.start("one", "two", "three", first="one")
        self.write("a", "save.dat", "v1")
        self.sync("a", "b")
        self.until(lambda: self.same("one", "two", "three"), "all three match")
        self.stop("one")

        def lead():
            self.client("a")
            up = [n for n in ("two", "three") if self.health(n)["role"] == "primary"]
            self.assertLess(len(up), 2, "two servers in charge")
            return up
        self.until(lead, "a copy takes over")
        self.write("a", "save.dat", "v2", 5)
        self.until(lambda: self.client("a").returncode == 0, "the client follows")
        self.sync("b")
        self.assertEqual(self.read("b", "save.dat"), "v2")
        self.until(lambda: self.same("two", "three"), "the other copy follows the new one")
        self.start("one")
        self.assertEqual(self.health("one")["role"], "copy")
        self.until(lambda: self.same("one", "two", "three"), "the old one catches up")
        self.assertEqual(self.req("one", "POST", "/api/v1/servers/promote", {})[0], 200)
        self.until(lambda: [self.health(n)["role"] for n in ("one", "two", "three")] == ["primary", "copy", "copy"], "put back in charge")
        self.sync("a", "b")

    def test_main_server_takes_charge_again(self):
        names, quick = ("one", "two", "three"), dict(RELAYGRID_GREET_EVERY="1", RELAYGRID_RETURN_AFTER="1")
        for n in names:
            self.ports[n] = free_port()
        self.start("one", RELAYGRID_MAIN="1", **quick)
        self.start("two", "three", first="one", **quick)
        self.write("a", "save.dat", "v1")
        self.sync("a")
        self.until(lambda: self.same(*names), "all three match")
        seen = lambda n: {p["name"]: p["online"] for p in self.get(n, "/api/v1/overview")["servers"]}
        for n in names:  # every server shows every other one and the machine, not only the one in charge
            self.until(lambda: seen(n) == {o: True for o in names if o != n}, f"{n} sees the others")
            self.until(lambda: [d["name"] for d in self.get(n, "/api/v1/overview")["devices"] if d["online"]] == ["a"], f"{n} knows the machine")
        self.stop("one")
        role = lambda n: self.health(n)["role"]
        self.until(lambda: self.client("a") and "primary" in (role("two"), role("three")), "a copy takes over")
        self.write("a", "save.dat", "v2", 5)
        self.until(lambda: self.client("a").returncode == 0, "the client follows")
        self.assertEqual(self.client("a", "lock", "acquire", "--app", "My Game").returncode, 0)
        for n in ("two", "three"):
            self.until(lambda: self.get(n, "/api/v1/lock")["app"] == "My Game", f"{n} knows who is playing")
            self.until(lambda: seen(n)["one"] is False, f"{n} notices that one is gone")
        # it comes back with an old file, fetches the new one, and only then takes charge
        self.start("one", RELAYGRID_MAIN="1", **quick)
        self.assertEqual(role("one"), "copy")
        self.until(lambda: [role(n) for n in names] == ["primary", "copy", "copy"], "the main server is in charge again")
        self.until(lambda: self.same(*names), "all three match again")
        self.assertEqual([v["size"] for v in self.get("one", "/api/v1/spaces/files/history?path=save.dat")], [2, 2])
        lock = self.get("one", "/api/v1/lock")
        self.assertEqual((lock["device"], lock["app"]), ("a", "My Game"))
        self.sync("a", "b")
        self.assertEqual(self.read("b", "save.dat"), "v2")
        kinds = {(e["kind"], e["server"]) for e in self.get("two", "/api/v1/overview")["events"]}
        self.assertLessEqual({("down", "one"), ("up", "one")}, kinds)
        # a choice made by hand stands, until the main server restarts
        self.assertEqual(self.req("two", "POST", "/api/v1/servers/promote", {})[0], 200)
        time.sleep(5)
        self.assertEqual([role(n) for n in names], ["copy", "primary", "copy"])
        self.stop("one")
        self.start("one", RELAYGRID_MAIN="1", **quick)
        self.until(lambda: [role(n) for n in names] == ["primary", "copy", "copy"], "back after a restart")

    def test_dashboard_on_the_machine_itself(self):
        quick = dict(RELAYGRID_GREET_EVERY="1", RELAYGRID_RETURN_AFTER="1")
        self.ports = {"one": free_port(), "two": free_port()}
        self.start("one", RELAYGRID_MAIN="1", **quick)
        self.start("two", first="one", **quick)
        self.write("a", "save.dat", "v1")
        self.sync("a")
        self.until(lambda: self.same("one", "two"), "both match")
        home = os.path.join(self.dir, "a", "home")
        with open(os.path.join(home, "config.json")) as f:
            c = json.load(f)
        port = free_port()
        with open(os.path.join(home, "config.json"), "w") as f:
            json.dump(dict(c, dashboard=port), f)
        exe = os.environ.get("RELAYGRID_TEST_AGENT")  # to try the Windows app instead: the path of a RelayGrid.exe
        self.procs["agent"] = subprocess.Popen([exe, "--agent"] if exe else self.agent_command(), env={**os.environ, "RELAYGRID_HOME": home},
                                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.until(lambda: os.path.exists(os.path.join(home, "state", "dashboard-port.txt")), "the page is there")
        key = hashlib.sha256(("relaygrid-local:" + TOKEN).encode()).hexdigest()[:40]

        def ask(method, path, body=None, **headers):
            k = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            try:
                k.request(method, path, body, headers)
                r = k.getresponse()
                return r.status, r.read(), dict(r.getheaders())
            finally:
                k.close()
        mine = {"Cookie": "relaygrid_local=" + key}
        view = lambda: json.loads(ask("GET", "/api/v1/overview", **mine)[1])
        # nobody else gets in
        self.assertEqual(ask("GET", "/api/v1/overview")[0], 401)
        self.assertEqual(ask("GET", "/api/v1/overview", Cookie="relaygrid_local=wrong")[0], 401)
        self.assertEqual(ask("GET", "/api/v1/overview", Host="evil.example:%d" % port, **mine)[0], 403)
        self.assertEqual(ask("POST", "/api/v1/servers/promote", "{}", Origin="http://evil.example", **mine)[0], 403)
        self.assertEqual(ask("POST", "/api/v1/spaces/files/commit", "{}", **mine)[0], 404)
        self.assertEqual(ask("POST", "/api/v1/login", '{"token": "wrong"}')[0], 401)
        self.assertIn(key, ask("POST", "/api/v1/login", json.dumps({"token": TOKEN}))[2]["Set-Cookie"])
        st, page, _ = ask("GET", "/")
        self.assertTrue(st == 200 and b"RelayGrid" in page and TOKEN.encode() not in page)
        # it follows the grid through every kind of trouble
        self.until(lambda: view()["server"]["name"] == "one" and [p["pc"]["up"] for p in view()["servers"]] == [True], "both servers seen")
        self.assertEqual(json.loads(ask("GET", "/api/v1/spaces/files/history?path=save.dat", **mine)[1])[0]["size"], 2)
        self.stop("one")
        self.until(lambda: view()["server"]["name"] == "two" and view()["server"]["role"] == "primary", "the copy that took over is shown")
        self.until(lambda: {p["name"]: p["online"] for p in view()["servers"]} == {"one": False}, "and the lost one is shown as offline")
        self.write("a", "save.dat", "v2", 5)
        self.until(lambda: [v["size"] for v in self.get("two", "/api/v1/spaces/files/history?path=save.dat")] == [2, 2], "the agent moved over by itself")
        self.stop("two")
        self.until(lambda: view()["server"]["offline"] and "down" == view()["events"][0]["kind"], "nothing is left")
        d = view()
        self.assertEqual((d["local"]["live"], [m["online"] for m in d["devices"]], [p["online"] for p in d["servers"]]), (False, [True], [False]))
        self.assertEqual(sum(f["files"] for g in d["launchers"] for f in g["folders"]), 1)  # the last known state
        self.assertEqual(ask("GET", "/api/v1/browse?launcher=files", **mine)[0], 503)
        self.start("two", first="one", **quick)
        self.start("one", RELAYGRID_MAIN="1", **quick)
        self.until(lambda: view()["server"]["name"] == "one" and view()["local"]["syncing"], "the main server is back")
        self.assertLessEqual({("down", "one"), ("charge", "two"), ("down", "two"), ("up", "one")}, {(e["kind"], e["server"]) for e in view()["events"]})
        self.write("a", "save.dat", "v3!", 5)
        self.until(lambda: self.get("one", "/api/v1/spaces/files/history?path=save.dat")[0]["size"] == 3, "and syncs again")

    def test_client_updates_itself(self):
        self.start("one")
        self.write("a", "x.txt", "x")
        self.sync("a")
        code, new, home = os.path.join(self.dir, "code"), os.path.join(self.dir, "new"), os.path.join(self.dir, "a", "home")
        src = os.path.join(ROOT, "clients", "python")
        for d in (code, new):
            os.makedirs(d)
            for n in ("relaygrid.py", "dashboard.py"):
                with open(os.path.join(src, n), encoding="utf-8") as f, open(os.path.join(d, n), "w", encoding="utf-8") as g:
                    g.write(f.read())
        main = os.path.join(new, "relaygrid.py")
        with open(main, encoding="utf-8") as f:
            text = f.read()
        old = next(l for l in text.splitlines() if l.startswith("VERSION = "))

        def offer(version, extra=""):
            with open(main + "~", "w", encoding="utf-8") as f:
                f.write(text.replace(old, f'VERSION = "{version}"' + extra))
            os.replace(main + "~", main)
        with open(os.path.join(home, "config.json")) as f:
            c = json.load(f)
        with open(os.path.join(home, "config.json"), "w") as f:
            json.dump(dict(c, update=main, dashboard=0), f)
        offer("90.0.0", "\nraise SystemExit('broken')")
        with open(os.path.join(self.dir, "agent.log"), "w") as out:
            self.procs["agent"] = subprocess.Popen([sys.executable, "-B", os.path.join(code, "relaygrid.py"), "run"], env={**os.environ, "RELAYGRID_HOME": home},
                                                   stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        log = lambda: open(os.path.join(self.dir, "agent.log")).read()
        self.until(lambda: "this one stays" in log(), "a broken version is refused")
        offer("91.0.0", "\nif 'run' in sys.argv: raise SystemExit('ended by the test')")  # passes the check, says so, and ends
        self.until(lambda: "to 91.0.0" in log() and "ended by the test" in log(), "a good one takes over")
        with open(os.path.join(code, "relaygrid.py"), encoding="utf-8") as f:
            self.assertIn('VERSION = "91.0.0"', f.read())
        self.assertTrue(os.path.exists(os.path.join(code, "relaygrid.py.old")))

    def test_sleep_now(self):
        exe = os.environ.get("RELAYGRID_TEST_AGENT")
        self.start("one", first="one", RELAYGRID_GREET_EVERY="1", RELAYGRID_SLEEP_PACE="0.5")
        self.start("two", first="one", RELAYGRID_GREET_EVERY="1", RELAYGRID_SLEEP_PACE="0.5")
        self.write("a", "x.txt", "1")
        self.sync("a", "b")
        home = os.path.join(self.dir, "a", "home")

        def nap():
            r = subprocess.run([exe, "--sleep"], env={**os.environ, "RELAYGRID_HOME": home}, capture_output=True, text=True, timeout=30) if exe else self.client("a", "sleep")
            return r.returncode, r.stdout
        asleep = lambda: [self.health(n)["asleep"] for n in ("one", "two")]
        steps = []

        def watch():
            c = http.client.HTTPConnection("127.0.0.1", self.ports["one"], timeout=30)
            c.request("GET", "/api/v1/live", headers={"Authorization": "Bearer " + TOKEN})
            r = c.getresponse()
            while not steps or steps[-1][0] != "wake":
                line = r.readline()
                if line.startswith(b"data:"):
                    e = json.loads(line[5:])
                    if e.get("kind") == "sleep":
                        steps.append((e["stage"], e["device"], e.get("ok")))
            c.close()
        time.sleep(1)
        w = threading.Thread(target=watch, daemon=True)
        w.start()
        time.sleep(1)
        self.until(lambda: nap()[0] == 0, "it goes to sleep long before the usual time", 15)
        self.assertEqual(asleep(), [False, False])  # one after the other, not at once
        self.until(lambda: asleep() == [False, True], "the copy first", 10)
        self.until(lambda: asleep() == [True, True], "the server in charge last", 10)
        self.assertEqual(nap()[0], 0)
        self.write("b", "x.txt", "2", ago=0)
        self.sync("b")
        self.until(lambda: asleep() == [False, False] and self.same("one", "two"), "a change still wakes them", 10)
        w.join(10)
        self.assertEqual(steps, [("ask", "a", None), ("send", "two", None), ("down", "two", True), ("all", "one", None), ("wake", "one", None)])
        self.assertEqual(nap()[0], 0)  # a game that starts on the way stops it
        self.req("one", "POST", "/api/v1/lock", {"device": "b", "app": "Game"})
        time.sleep(3)
        code, said = nap()
        self.assertEqual(code, 4)
        self.assertIn("Game is running on b", said)
        self.assertEqual(asleep(), [False, False])
        self.req("one", "POST", "/api/v1/lock", {"device": "b", "action": "release"})
        self.req("one", "POST", "/api/v1/devices/heartbeat", {"device": "b", "version": "1", "status": "waiting on some files"})
        self.assertEqual(nap()[0], 4)

    def test_sleeps_until_something_changes(self):
        exe = os.environ.get("RELAYGRID_TEST_AGENT")
        self.start("one", first="one", RELAYGRID_SLEEP_AFTER="3", RELAYGRID_SLEEP_PACE="0.2", RELAYGRID_GREET_EVERY="1", RELAYGRID_MAIN="1", RELAYGRID_RETURN_AFTER="1")
        self.start("two", "three", first="one", RELAYGRID_SLEEP_AFTER="3", RELAYGRID_SLEEP_PACE="0.2", RELAYGRID_GREET_EVERY="1")
        self.stop("one")  # again, now that it can know the others
        self.start("one", RELAYGRID_SLEEP_AFTER="3", RELAYGRID_SLEEP_PACE="0.2", RELAYGRID_GREET_EVERY="1", RELAYGRID_MAIN="1", RELAYGRID_RETURN_AFTER="1")
        self.write("a", "x.txt", "1")
        self.sync("a", "b")
        for n in "ab":
            home = os.path.join(self.dir, n, "home")
            with open(os.path.join(home, "config.json")) as f:
                c = json.load(f)
            with open(os.path.join(home, "config.json"), "w") as f:
                json.dump(dict(c, servers=[self.url(s) for s in self.ports], dashboard=0), f)
            with open(os.path.join(self.dir, f"agent-{n}.log"), "w") as out:
                self.procs["agent-" + n] = subprocess.Popen([exe, "--agent"] if exe else self.agent_command(), env={**os.environ, "RELAYGRID_HOME": home}, stdin=subprocess.DEVNULL, stdout=out, stderr=out)

        def log(n):
            with open(os.path.join(self.dir, n, "home", "relaygrid.log") if exe else os.path.join(self.dir, f"agent-{n}.log"), encoding="utf-8") as f:
                return f.read()
        asleep = lambda *names: all(self.health(n)["asleep"] for n in names)
        apps = lambda: all(log(n).count("sleeping until") == log(n).count("awake again") + 1 for n in "ab")
        self.until(lambda: asleep("one", "two", "three") and apps(), "everything sleeps")
        since = self.get("one", "/api/v1/overview")["sleep"]["since"]
        time.sleep(7)  # longer than every timer here
        d = self.get("two", "/api/v1/overview")  # looking wakes nobody, and shows who is there
        self.assertTrue(asleep("one", "two", "three") and apps())
        self.assertEqual(self.get("one", "/api/v1/overview")["sleep"]["since"], since)
        self.assertEqual([s["online"] for s in d["servers"]], [True, True])
        self.assertEqual({m["name"]: m["online"] for m in d["devices"]}, {"a": True, "b": True})

        self.write("a", "x.txt", "2", ago=0)
        self.until(lambda: self.read("b", "x.txt") == "2", "a change wakes the other machine", 15)
        self.until(lambda: self.same("one", "two", "three"), "and the copies", 10)
        self.until(lambda: asleep("one", "two", "three") and apps(), "and everything sleeps again")

        self.stop("one")  # the main server goes away in the night
        self.write("b", "x.txt", "3", ago=0)
        self.until(lambda: self.read("a", "x.txt") == "3", "another server takes over from sleep")
        self.start("one", RELAYGRID_SLEEP_AFTER="3", RELAYGRID_SLEEP_PACE="0.2", RELAYGRID_GREET_EVERY="1", RELAYGRID_MAIN="1", RELAYGRID_RETURN_AFTER="1")
        self.until(lambda: self.health("one")["role"] == "primary" and self.same("one", "two", "three"), "the main server returns before the grid sleeps")
        self.until(lambda: asleep("one", "two", "three") and apps(), "and everything sleeps once more")

    def test_servers_update_themselves(self):
        with open(os.path.join(ROOT, "server", "app.py"), encoding="utf-8") as f:
            text = f.read()
        with open(os.path.join(ROOT, "server", "dashboard.html"), "rb") as f:
            page = f.read()
        old = next(l for l in text.splitlines() if l.startswith("VERSION = "))
        site = os.path.join(self.dir, "site")
        os.makedirs(site)

        def release(version, extra="", spoil=b""):
            app = text.replace(old, f'VERSION = "{version}"\n' + extra).encode()
            sums = {n: hashlib.sha256(b).hexdigest() for n, b in (("app.py", app), ("dashboard.html", page))}
            for n, b in (("app.py", app + spoil), ("dashboard.html", page), ("server.json", json.dumps({"version": version, "files": sums}).encode())):
                with open(os.path.join(site, n + "~"), "wb") as f:
                    f.write(b)
                os.replace(os.path.join(site, n + "~"), os.path.join(site, n))

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass
        web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=site))
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        extra = dict(RELAYGRID_UPDATE=f"http://127.0.0.1:{web.server_port}", RELAYGRID_UPDATE_EVERY="1", RELAYGRID_GREET_EVERY="1")
        release("90.0.0", spoil=b"#")
        for n in ("one", "two"):
            self.ports[n] = free_port()
        go = {"one": lambda: self.start("one", wait=False, **extra), "two": lambda: self.start("two", first="one", wait=False, **extra)}
        [f() for f in go.values()]
        self.until(lambda: self.health("one") and self.health("two"), "both start")

        def until(test, what):  # and does what docker does: starts a server again that ended
            def check():
                for n in go:
                    if self.procs[n].poll() is not None:
                        go[n]()
                return test()
            self.until(check, what, 60)

        def log(n):
            with open(os.path.join(self.dir, n + ".log")) as f:
                return f.read()
        version = lambda n: (self.health(n) or {}).get("version")
        self.write("a", "x.txt", "kept")
        self.sync("a")
        until(lambda: "is damaged" in log("one") and "is damaged" in log("two"), "a damaged download is refused")
        release("91.0.0", "raise SystemExit('broken')")
        until(lambda: "91.0.0 was not installed" in log("one") and "91.0.0 was not installed" in log("two"), "one that can't start is refused")
        self.req("one", "POST", "/api/v1/lock", {"device": "a", "app": "Game"})
        self.until(lambda: self.get("two", "/api/v1/overview")["lock"]["held"], "the copy knows of the game")
        release("92.0.0")
        until(lambda: self.get("one", "/api/v1/overview")["update"]["offer"] == "92.0.0", "a good one is found")
        time.sleep(3)
        self.assertNotIn("92.0.0", (version("one"), version("two")), "nobody updates during a game")
        self.req("one", "POST", "/api/v1/lock", {"device": "a", "action": "release"})
        until(lambda: version("one") == version("two") == "92.0.0", "both update")
        self.assertEqual((self.health("one")["role"], self.health("two")["role"]), ("primary", "copy"))
        until(lambda: any(e["text"].endswith("to 92.0.0") for e in self.get("one", "/api/v1/overview")["events"]), "it is good, and in the log")
        until(lambda: any(e["text"].endswith("to 92.0.0") for e in self.get("two", "/api/v1/overview")["events"]), "on both")
        release("93.0.0", "import os\nif os.environ.get('RELAYGRID_BOOT'): raise SystemExit('only fails for real')")
        until(lambda: "93.0.0 did not stay up" in log("one") + log("two") and version("one") == "92.0.0", "one that fails later is taken back")
        until(lambda: "93.0.0 did not stay up" in log("one") and "93.0.0 did not stay up" in log("two") and version("one") == version("two") == "92.0.0", "on both servers")
        self.sync("b")
        self.assertEqual(self.read("b", "x.txt"), "kept")

    def test_blank_server_never_empties_a_machine(self):
        self.start("one")
        for i in range(5):
            self.write("a", f"f{i}.txt", "x")
        self.sync("a")
        self.stop("one")
        os.rename(os.path.join(self.dir, "one"), os.path.join(self.dir, "gone"))
        self.start("one")
        self.assertEqual(self.client("a").returncode, 2)
        self.assertEqual(self.read("a", "f0.txt"), "x")


if __name__ == "__main__":
    unittest.main()
