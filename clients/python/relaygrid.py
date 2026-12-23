#!/usr/bin/env python3
"""RelayGrid client for Linux, macOS and Windows. Python 3.11+, standard library only.

  relaygrid.py setup --servers URL[,URL] --token TOKEN [--device NAME] --space id=PATH [--space ...]
  relaygrid.py run                 keep syncing (stop with Ctrl+C; see docs/clients.md for systemd)
  relaygrid.py sync                one full sync, then exit (0 ok, 2 no server, 1 error)
  relaygrid.py lock acquire|force|release [--app NAME]   (0 ok, 3 held by another machine, 2 no server)
  relaygrid.py status              what the server knows

Settings: ~/.config/relaygrid/config.json, the same format as the Windows app (docs/configuration.md).
It follows the same rules as clients/windows/RelayGrid.cs; docs/protocol.md explains them.
"""
import argparse, hashlib, http.client, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.parse, urllib.request

VERSION = "3.0.0"
HOME = os.environ.get("RELAYGRID_HOME") or os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "relaygrid")
CONFIG = os.path.join(HOME, "config.json")
COMMON = ["*.lock", "*.tmp", "~relaygrid-*", "~gta6sync-*", "desktop.ini", "Thumbs.db", ".DS_Store"]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ServerDown(Exception): pass
class ServerBehind(ServerDown): pass
class Conflict(Exception): pass


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, file=sys.stderr, flush=True)


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.chmod(path + ".new", 0o600)  # config.json holds the token
    os.replace(path + ".new", path)


def rule(p):
    """An ignore pattern as a regular expression; the syntax is in docs/configuration.md."""
    if p.startswith("re:"):
        return re.compile(p[3:], re.I)
    folder, top = p.endswith("/"), "/" in p.rstrip("/")
    body = "".join({"**": ".*", "*": "[^/]*", "?": "[^/]"}.get(t) or re.escape(t) for t in re.findall(r"\*\*|.", p.strip("/"), re.S))
    return re.compile(("^" if top else "(^|/)") + body + ("/" if folder else "(/|$)"), re.I)


def sha_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def load_config():
    with open(CONFIG, encoding="utf-8-sig") as f:
        c = json.load(f)
    c["spaces"] = {k: v if isinstance(v, dict) else {"path": v} for k, v in c["spaces"].items()}
    for k in c["spaces"]:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", k):
            raise SystemExit(f"space id {k!r} may only have a-z, 0-9 and -")
    c.setdefault("apps", [])
    return c


class Api:
    """Talks to whichever server is in charge."""

    def __init__(self, cfg):
        self.cfg, self.base, self.name = cfg, None, "the sync server"
        self.term_file = os.path.join(HOME, "state", "term.txt")
        try:
            self.term = int(open(self.term_file).read())
        except (OSError, ValueError):
            self.term = 0

    def saw_term(self, term):
        if term > self.term:
            self.term = term
            os.makedirs(os.path.dirname(self.term_file), exist_ok=True)
            with open(self.term_file, "w") as f:
                f.write(str(term))

    def open(self, method, url, body=None, timeout=30, headers=None):
        h = {"Authorization": "Bearer " + self.cfg["token"], "X-Sync-Term": str(self.term), **(headers or {})}
        return opener.open(urllib.request.Request(url, body, h, method=method), timeout=timeout)

    def pick(self):
        """Finds the server in charge. When there is none, tells the copies, so that one of them takes over."""
        urls, found = list(self.cfg["servers"]), {}

        def look(u):
            try:
                with opener.open(u + "/api/v1/health", timeout=3) as r:
                    found[u] = json.load(r)
            except (OSError, ValueError, http.client.HTTPException):
                pass
        ts = [threading.Thread(target=look, args=(u,), daemon=True) for u in urls]
        [t.start() for t in ts]
        [t.join(8) for t in ts]
        seen = [(u, dict(found[u])) for u in urls if u in found]
        lead = [x for x in seen if x[1].get("role", "primary") != "copy"]
        best = max(lead, key=lambda x: x[1].get("term", 1), default=None)  # on a tie the first address wins
        self.base = None
        if best and best[1].get("term", 1) >= self.term:
            if best[1].get("name", self.name) != self.name:
                log(f"syncing with {best[1]['name']} ({best[0]})")
            self.name, self.base = best[1].get("name", self.name), best[0]
            self.saw_term(best[1].get("term", 1))
            return
        copies = ([best] if best else []) + [x for x in seen if x not in lead]
        for u, _ in copies:
            try:
                self.open("POST", u + "/api/v1/devices/heartbeat", json.dumps(
                    {"device": self.cfg["device"], "version": VERSION, "status": "looking for a server"}).encode(), 5,
                    {"Content-Type": "application/json"}).close()
            except (OSError, http.client.HTTPException):
                pass
        if best:
            raise ServerDown(f"{best[1].get('name', best[0])} is behind the server used last; waiting for one of them to take charge")
        if copies:
            raise ServerDown(f"the main sync server can't be reached; {copies[0][1].get('name', 'a copy')} takes over in about a minute")
        raise ServerDown("no sync server can be reached")

    def call(self, method, path, body=None, timeout=30, headers=None):
        """(status, response). The caller closes the response."""
        if not self.base:
            self.pick()
        try:
            return 200, self.open(method, self.base + path, body, timeout, headers)
        except urllib.error.HTTPError as e:
            if e.code == 421:  # this server is a copy now
                self.base = None
                raise ServerDown(f"{self.name} is no longer in charge")
            if e.code == 401:
                raise PermissionError("server refused the token (401)")
            return e.code, e
        except (OSError, http.client.HTTPException) as e:
            self.base = None
            raise ServerDown(str(e))

    def json(self, method, path, body=None, timeout=30):
        st, r = self.call(method, path, None if body is None else json.dumps(body).encode(), timeout, {"Content-Type": "application/json"} if body is not None else None)
        with r:
            try:
                return st, json.load(r)
            except ValueError:
                return st, {}
            except (OSError, http.client.HTTPException) as e:
                self.base = None
                raise ServerDown(str(e))

    def manifest(self, space, seen):
        """(files, where in the history this is, whether the server took over without changes this machine saw)."""
        st, d = self.json("GET", f"/api/v1/spaces/{space}/manifest?since=0", timeout=60)
        if st != 200:
            raise RuntimeError(f"manifest {st}")
        mark, behind = {"cluster": d.get("cluster"), "term": d.get("term", 0), "rev": d["rev"]}, False
        if seen and mark["term"]:
            if seen["cluster"] and mark["cluster"] != seen["cluster"]:
                raise ServerBehind(f"{self.name} has lost its files or isn't the server used before; nothing on this machine is touched")
            if (mark["term"], mark["rev"]) < (seen["term"], seen["rev"]):
                self.base = None
                raise ServerBehind(f"{self.name} has older files than this machine has already seen; nothing on this machine is touched")
            if mark["term"] > seen["term"] and "terms" in d:
                behind, own = True, False  # unless what this machine saw is part of the server's own history
                for term, start in d["terms"]:
                    if own:
                        behind = seen["rev"] > start
                        break
                    own = term == seen["term"]
        self.saw_term(mark["term"])
        return {f["path"]: f for f in d["files"]}, mark, behind

    def knows(self, space, path, sha):
        st, d = self.json("GET", f"/api/v1/spaces/{space}/history?path={urllib.parse.quote(path, safe='')}")
        if st != 200:
            raise RuntimeError("history unavailable")
        return any(v["sha"] == sha for v in d)

    def put_blob(self, sha, path):
        st, r = self.call("HEAD", "/api/v1/blobs/" + sha)
        r.close()
        if st == 200:
            return
        with open(path, "rb") as f:
            st, r = self.call("PUT", "/api/v1/blobs/" + sha, f, 600, {"Content-Length": str(os.fstat(f.fileno()).st_size), "Content-Type": "application/octet-stream"})
        r.close()
        if st != 200:
            raise RuntimeError("upload refused (file changed while uploading?)")

    def get_blob(self, sha, dest):
        st, r = self.call("GET", "/api/v1/blobs/" + sha, timeout=600)
        with r, open(dest, "wb") as f:
            if st != 200:
                raise RuntimeError("download failed")
            try:
                shutil.copyfileobj(r, f, 1 << 20)
            except (OSError, http.client.HTTPException) as e:
                self.base = None
                raise ServerDown(str(e))
        if sha_of(dest) != sha:
            raise RuntimeError("downloaded file is damaged")

    def commit(self, space, path, base, sha="", size=0, mtime=0, deleted=False):
        st, d = self.json("POST", f"/api/v1/spaces/{space}/commit", dict(
            path=path, sha=sha, size=size, mtime=mtime, deleted=deleted, base=base or "", device=self.cfg["device"]))
        if st == 409:
            raise Conflict()
        if st != 200:
            raise RuntimeError(f"commit {st}")
        return d.get("rev") or 0


class Sync:
    def __init__(self, cfg):
        self.cfg, self.api, self.rev, self.status = cfg, Api(cfg), 0, "starting"
        self.rules = {s: [rule(p) for p in COMMON + v.get("ignore", []) if p.strip()] for s, v in cfg["spaces"].items()}

    def ignored(self, space, rel):
        return any(r.search(rel) for r in self.rules[space])

    def root(self, space):
        return os.path.abspath(os.path.expanduser(os.path.expandvars(self.cfg["spaces"][space]["path"])))

    def running(self):
        """The watched programs that run on this machine."""
        if not self.cfg["apps"]:
            return []
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True).stdout
            names = {l.split('"')[1].lower() for l in out.splitlines() if l.startswith('"')}
        else:
            out = subprocess.run(["ps", "-A", "-o", "comm="], capture_output=True, text=True).stdout
            names = {os.path.basename(l.strip()).lower() for l in out.splitlines()}
        names |= {n[:-4] for n in names if n.endswith(".exe")}
        # Linux cuts process names off at 15 characters
        return [a for a in self.cfg["apps"] if any(p.lower() in names or p.lower()[:15] in names for p in a["processes"])]

    def scan(self, space, root):
        out = {}
        for d, dirs, files in os.walk(root):
            rel = os.path.relpath(d, root).replace(os.sep, "/")
            rel = "" if rel == "." else rel + "/"
            dirs[:] = [x for x in dirs if not os.path.islink(os.path.join(d, x)) and not self.ignored(space, rel + x + "/")]
            for f in files:
                full = os.path.join(d, f)
                if self.ignored(space, rel + f) or os.path.islink(full) or not os.path.isfile(full):
                    continue
                st = os.stat(full)
                out[rel + f] = (full, st.st_size, st.st_mtime_ns // 1000000)
        return out

    def keep(self, kind, space, rel, source):
        dest = os.path.join(HOME, kind, time.strftime("%Y%m%d-%H%M%S"), space, *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(source, dest)
        return dest

    def sync_space(self, space, busy):
        """(files changed, whether something has to wait)."""
        root, api = self.root(space), self.api
        if not os.path.isdir(root):
            if not os.path.isdir(os.path.dirname(root)):
                log(f"{space}: folder not found, skipped: {root}")
                return 0, False
            os.makedirs(root)
        state_file = os.path.join(HOME, "state", space + ".json")
        first = not os.path.exists(state_file)
        saved = {"files": {}} if first else json.load(open(state_file, encoding="utf-8"))
        state = saved["files"]
        seen = {k: saved[k] for k in ("cluster", "term", "rev")} if saved.get("term") else None
        remote, mark, behind = api.manifest(space, seen)
        rev = mark["rev"]
        if behind:
            log(f"{space}: {api.name} took over without the very latest changes; sending those again")
        local = self.scan(space, root)
        # The first sync of a machine that joins a server which already has files: the server's copy wins.
        adopt = first and any(not r["deleted"] for r in remote.values())
        if not local and len(state) > 20:
            log(f"{space}: the folder is empty but {len(state)} files were synced before; not deleting anything on the server. Skipped.")
            return 0, False
        for p in [p for p in state if self.ignored(space, p)]:  # ignored from now on: let go, not deleted elsewhere
            del state[p]
        changes, pending, now = 0, False, int(time.time() * 1000)

        def save(done):
            write_json(state_file, {"files": state, **(mark if done or not seen else seen)})
        try:
            for p in sorted(set(local) | set(state) | {p for p in remote if not self.ignored(space, p)}):
                try:
                    here, base, there = local.get(p), state.get(p), remote.get(p)
                    if ".." in p.split("/") or p.startswith("/") or "\\" in p:
                        continue
                    r_sha = there["sha"] if there and not there["deleted"] else None
                    b_sha = base["sha"] if base else None
                    l_sha = None
                    if here:
                        if now - here[2] < 3000 and here[2] - now < 3000:  # still being written; next pass
                            pending = True
                            continue
                        l_sha = b_sha if base and (base["size"], base["mtime"]) == here[1:] else sha_of(here[0])
                    if l_sha == r_sha:
                        if here:
                            state[p] = {"sha": l_sha, "size": here[1], "mtime": here[2]}
                        else:
                            state.pop(p, None)
                        continue
                    mine, theirs = l_sha != b_sha, r_sha != b_sha
                    # This version reached only the server that went away: never let an older one replace it.
                    if behind and here and not mine and theirs and not api.knows(space, p, b_sha):
                        mine = True
                    if adopt and there:  # files that only this machine has are sent
                        mine, theirs = False, True
                    take = theirs and (not mine or (there["mtime"] if there else 0) > (here[2] if here else now))
                    if mine and theirs:
                        log(f"{space}: both machines changed {p}; keeping the {'server' if take else 'local'} (newer) one")
                    if take and busy:  # wait until the program is closed here
                        pending = True
                        continue
                    if take:
                        if here and (mine or adopt):
                            self.keep("first-sync-backup" if adopt else "conflicts", space, p, here[0])
                        if r_sha is None:
                            if here:
                                self.keep("removed", space, p, here[0])
                                os.remove(here[0])
                                log(f"{space}: removed {p} (deleted on {there['device'] if there else '?'})")
                            state.pop(p, None)
                        else:
                            target = os.path.join(root, *p.split("/"))
                            os.makedirs(os.path.dirname(target), exist_ok=True)
                            fd, tmp = tempfile.mkstemp(prefix="~relaygrid-", suffix=".tmp", dir=os.path.dirname(target))
                            os.close(fd)
                            try:
                                api.get_blob(r_sha, tmp)
                                mode = os.stat(target).st_mode & 0o777 if os.path.exists(target) else 0o666 & ~UMASK
                                os.chmod(tmp, mode)
                                os.utime(tmp, ns=(there["mtime"] * 1000000,) * 2)
                                os.replace(tmp, target)
                            finally:
                                if os.path.exists(tmp):
                                    os.remove(tmp)
                            st = os.stat(target)
                            state[p] = {"sha": r_sha, "size": st.st_size, "mtime": st.st_mtime_ns // 1000000}
                            log(f"{space}: got {p} from {there['device']}")
                    else:
                        if r_sha and theirs:  # the server's version loses, but is kept here too
                            fd, tmp = tempfile.mkstemp(dir=HOME)
                            os.close(fd)
                            try:
                                api.get_blob(r_sha, tmp)
                                self.keep("conflicts", space, p, tmp)
                            finally:
                                os.remove(tmp)
                        if not here:
                            mark["rev"] = max(mark["rev"], api.commit(space, p, r_sha, mtime=now, deleted=True))
                            state.pop(p, None)
                            log(f"{space}: deleted {p} on the server")
                        else:
                            api.put_blob(l_sha, here[0])
                            if sha_of(here[0]) != l_sha:  # changed while uploading
                                pending = True
                                continue
                            mark["rev"] = max(mark["rev"], api.commit(space, p, r_sha, l_sha, here[1], here[2]))
                            state[p] = {"sha": l_sha, "size": here[1], "mtime": here[2]}
                            log(f"{space}: sent {p}")
                    changes += 1
                except Conflict:
                    pending = True
                except (ServerDown, PermissionError) as e:
                    if isinstance(e, PermissionError) and "401" not in str(e):
                        pending = True
                        log(f"{space}: {p}: {e}")
                        continue
                    raise
                except (OSError, RuntimeError) as e:
                    pending = True
                    log(f"{space}: {p}: {e}")
        except (ServerDown, PermissionError):
            save(not behind)
            raise
        save(not (behind and pending))
        self.rev = rev
        return changes, pending

    def run_pass(self):
        apps, total, waiting = self.running(), 0, False
        for space in self.cfg["spaces"]:
            busy = any(not a.get("spaces") or space in a["spaces"] for a in apps)
            n, w = self.sync_space(space, busy)
            total, waiting = total + n, waiting or w
        self.status = ("waiting on some files" if waiting else "in sync") + " · " + time.strftime("%H:%M:%S")
        return total, waiting

    def heartbeat(self, status):
        st, d = self.api.json("POST", "/api/v1/devices/heartbeat", {"device": self.cfg["device"], "version": VERSION, "status": status}, 10)
        new = [u for u in d.get("servers", []) if re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d+)?", u) and u not in self.cfg["servers"]] if st == 200 else []
        if new and len(self.cfg["servers"]) < 12:  # the servers know each other's addresses
            self.cfg["servers"] += new
            write_json(CONFIG, self.cfg)
            log("new server addresses: " + ", ".join(new))

    def lock(self, action, app=None):
        st, d = self.api.json("POST", "/api/v1/lock", {"device": self.cfg["device"], "action": "release" if action == "release" else "acquire", "force": action == "force", "app": app}, 10)
        return st, d.get("device")

    def once(self):
        for _ in range(4):
            n, waiting = self.run_pass()
            if not n and not waiting:
                break
            if waiting:
                time.sleep(3.5)
        self.heartbeat("synced (one-off)")

    def fingerprint(self):
        """Changes when a local file does. Cheap enough for every few seconds."""
        return hash(tuple(sorted((s, p, x[1], x[2]) for s in self.cfg["spaces"] for p, x in self.scan(s, self.root(s)).items())))

    def poll(self, wake):  # the server answers as soon as something changes there
        api = Api(self.cfg)
        while True:
            try:
                st, d = api.json("GET", f"/api/v1/wait?since={self.rev}&timeout=25", timeout=40)
                if st == 200 and d["rev"] > self.rev:
                    wake.set()
                    time.sleep(1)
            except Exception:
                time.sleep(15)

    def run(self, every=3):
        wake, last, was, beat, full, down = threading.Event(), None, None, 0, 0, None
        log(f"RelayGrid {VERSION} started as {self.cfg['device']!r}")
        threading.Thread(target=self.poll, args=(wake,), daemon=True).start()
        while True:
            try:
                apps = self.running()
                app = apps[0]["name"] if apps else None
                if app:
                    st, who = self.lock("acquire", app)
                    if st == 423 and was != app:
                        log(f"warning: {who} is using it too")
                now = self.fingerprint()
                if now != last or wake.is_set() or app != was or time.time() - full > 300:
                    wake.clear()
                    n, waiting = self.run_pass()
                    last, full = None if waiting and not app else self.fingerprint(), time.time()
                    if was and not app:
                        self.lock("release")
                    if n:
                        beat = 0
                if time.time() - beat > 60:
                    self.heartbeat(("in use; " if app else "") + self.status)
                    beat = time.time()
                was, down = app, None
            except ServerDown as e:
                if str(e) != down:
                    log(f"offline: {e} (will keep trying)")
                down, last = str(e), None
                time.sleep(12)
            except (OSError, RuntimeError, ValueError) as e:
                log(f"sync error: {e}")
                last = None
                time.sleep(7)
            wake.wait(every)


UMASK = os.umask(0)
os.umask(UMASK)


def main():
    p = argparse.ArgumentParser(description="RelayGrid client", epilog="Documentation: docs/clients.md")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup", help="write the settings (can be repeated to add folders)")
    s.add_argument("--servers"); s.add_argument("--token"); s.add_argument("--device")
    s.add_argument("--space", action="append", default=[], metavar="ID=PATH")
    sub.add_parser("run", help="keep syncing"); sub.add_parser("sync", help="sync once"); sub.add_parser("status", help="show the server's view")
    k = sub.add_parser("lock", help="tell the other machines that a program is in use here")
    k.add_argument("action", choices=["acquire", "force", "release"]); k.add_argument("--app")
    a = p.parse_args()
    if a.cmd == "setup":
        c = load_config() if os.path.exists(CONFIG) else {"device": socket.gethostname(), "servers": [], "token": "", "spaces": {}, "apps": []}
        c["servers"] = [u.strip().rstrip("/") for u in a.servers.split(",")] if a.servers else c["servers"]
        c["token"], c["device"] = a.token or c["token"], a.device or c["device"]
        for x in a.space:
            sid, eq, path = x.partition("=")
            if not eq or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", sid):
                raise SystemExit("--space needs id=PATH, with an id of a-z, 0-9 and -")
            c["spaces"].setdefault(sid, {"ignore": []})["path"] = path
        if not c["servers"] or not c["token"] or not c["spaces"]:
            raise SystemExit("the first setup needs --servers, --token and at least one --space")
        write_json(CONFIG, c)
        print("saved", CONFIG)
        return 0
    if not os.path.exists(CONFIG):
        raise SystemExit("not set up yet: run  relaygrid.py setup --help")
    sync = Sync(load_config())
    try:
        if a.cmd == "run":
            sync.run()
        elif a.cmd == "sync":
            sync.once()
        elif a.cmd == "lock":
            st, who = sync.lock(a.action, a.app)
            if st == 423:
                print(who)
                return 3
        else:
            st, d = sync.api.json("GET", "/api/v1/overview")
            print(f"{d['server']['name']} {d['version']}, revision {d['rev']}, in use: {d['lock']['device'] or 'no'}")
            for m in d["devices"] + d["servers"]:
                print(f"  {m['name']}: {'online' if m['online'] else 'offline'}")
        return 0
    except ServerDown as e:
        log(str(e))
        return 2
    except KeyboardInterrupt:
        return 0
    except (OSError, RuntimeError) as e:
        log(str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
