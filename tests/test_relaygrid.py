"""End-to-end tests: real servers and real clients on this machine. Standard library only, about a minute.

    python -m unittest discover -s tests -v
"""
import hashlib, http.client, json, os, socket, subprocess, sys, tempfile, time, unittest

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
    def start(self, *names, first=None, **extra):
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
        for n in names:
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
