"""RelayGrid server: keeps folders in step between machines, with history, live view and automatic takeover.

Storage (RELAYGRID_DATA)
  blobs/      every file version, named by its SHA-256 (read-only)
  manifest.db which blob each path holds now, every older version, machines, settings
  library/    a browsable view: library/<Group>/<Folder>/<path>, hard links to the blobs
              (no extra disk space; read-only, rebuilt from the manifest)
  rescued/    versions only this server had when another one took over, if a newer one existed there
  layout.json optional: how spaces are grouped and named on the dashboard (docs/layouts.md)

A sync "space" is one folder that clients keep in step, named by a short id such as "saves".
Without a layout every space is its own group, with one folder per top-level directory.

Only the Python standard library is used. Documentation: docs/ in the repository.
"""
import collections
import hashlib
import hmac
import http.client
import json
import os
import re
import shutil
import select
import socket
import runpy
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
import zipfile
import zlib
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "3.8.2"


def env(name, default=""):
    """RELAYGRID_<name>. The GTA6SYNC_ names from before 3.0 still work."""
    return os.environ.get("RELAYGRID_" + name, os.environ.get("GTA6SYNC_" + name, default))


DATA = env("DATA", "/data")
# Where new versions come from: "github", or the https address of a folder with a server.json. Empty: no updates.
UPDATE = env("UPDATE", "").strip().rstrip("/")
if UPDATE.lower() == "github":
    UPDATE = "https://github.com/BallisticOK/RelayGrid/releases/latest/download"
UPDATE_EVERY = float(env("UPDATE_EVERY", "21600"))  # seconds between two looks
UPDATES = os.path.join(DATA, "update")  # downloaded versions, a folder each, and state.json


def ver(s):
    m = re.fullmatch(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})", str(s or ""))
    return tuple(map(int, m.groups())) if m else (0, 0, 0)


def update_state(**new):
    """good: the last version that stayed up. next: one being tried, `tries` times so far. bad: never again."""
    p = os.path.join(UPDATES, "state.json")
    try:
        with open(p, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    s = {"good": "", "next": "", "tries": 0, "bad": [], "from": "", **s, **new}
    if new:
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(s, f)
        os.replace(p + ".tmp", p)
    return s


def start_newest():
    """Hands over to the newest downloaded version, if that is newer than this file. Two failed starts, and it is out."""
    s = update_state()
    if s["next"] and s["tries"] >= 2:
        print(f"version {s['next']} did not stay up; going back", flush=True)
        s = update_state(next="", tries=0, bad=[*s["bad"], s["next"]][-20:])
    v = s["next"] or s["good"]
    app = os.path.join(UPDATES, v, "app.py")
    if ver(v) > ver(VERSION) and os.path.exists(app):
        if s["next"]:
            update_state(tries=s["tries"] + 1)
        os.environ["RELAYGRID_BOOT"] = os.path.abspath(__file__)
        runpy.run_path(app, run_name="__main__")
        raise SystemExit


if __name__ == "__main__" and UPDATE and not os.environ.get("RELAYGRID_BOOT") and os.path.isdir(UPDATES):
    start_newest()
TOKEN = env("TOKEN", "")
PORT = int(env("PORT", "8790"))
LOCK_TTL = int(env("LOCK_TTL", "180"))
NAME = re.sub(r"[^\w .-]", "", env("NAME", ""), flags=re.A).strip()[:40] or "Sync server"
START_AS_COPY = bool(env("PRIMARY", "").strip())  # only for the very first start; the role is remembered
PEERS = {n.strip(): [u.strip().rstrip("/") for u in us.split("|") if u.strip()]  # the other servers: "nova=http://a:1|http://b:1,..."
         for n, _, us in (p.partition("=") for p in env("PEERS", "").split(",") if "=" in p)}
MAIN = env("MAIN", "").strip().lower() in ("1", "true", "yes", "on")  # takes charge again when it is back and has everything
RETURN_AFTER = int(env("RETURN_AFTER", "20"))  # seconds the main server has to be in sync before it does
GREET_EVERY = float(env("GREET_EVERY", "15"))  # seconds between two rounds of news among the servers
SLEEP_AFTER = float(env("SLEEP_AFTER", "600"))  # seconds without any change until the whole grid goes quiet; 0: never
COMPARE_AFTER = float(env("COMPARE_AFTER", "60"))  # seconds after a change until a copy compares its manifest again
SLEEP_PACE = float(env("SLEEP_PACE", "3"))  # seconds for each step on the way to sleep; the dashboard shows them
HOLD = 6 * 3600  # how long a sleeping machine or copy waits on one silent connection
TAKEOVER = int(env("TAKEOVER", "60"))  # seconds without the server in charge before a copy steps in
URLS = [u.strip().rstrip("/") for u in env("URLS", "").split(",") if u.strip()]  # where browsers find it
MIN_FREE = 2 << 30  # a copy stops before it fills the disk
HERE = os.path.dirname(os.path.abspath(__file__))
KEEP_MIN = 5  # old versions kept of every file, however old
RETENTION_DAYS = int(env("RETENTION_DAYS", "30"))  # for spaces that the layout does not mention
AUTO_FOLDERS = 10  # top-level directories shown on their own for such a space
SPACE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")

if not TOKEN:
    raise SystemExit("RELAYGRID_TOKEN is not set")

# ---------------------------------------------------------------- layout
def load_layout():
    os.makedirs(DATA, exist_ok=True)
    p = os.path.join(DATA, "layout.json")
    lay = {"launchers": []}
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                lay = json.load(f)
            lay = {"launchers": lay.get("groups") or lay.get("launchers") or []}  # "launchers" is the pre-3.0 name
            for la in lay["launchers"]:
                la["id"], la["name"], la["folders"], la["spaces"] = str(la["id"]), str(la.get("name") or la["id"]), la.get("folders") or [], la["spaces"]
                for fo in la["folders"]:
                    fo["name"], fo["_re"] = str(fo.get("name") or fo["id"]), re.compile(fo.get("match") or ".*", re.I)
                    if fo["space"] not in la["spaces"]:
                        raise ValueError(f"folder {fo['id']!r} uses the unknown space {fo['space']!r}")
        except Exception as e:
            print("layout.json ignored:", repr(e), flush=True)
            lay = {"launchers": []}
    space_owner, folders_by_space, retention = {}, {}, {}
    for la in lay["launchers"]:
        for sid, s in la["spaces"].items():
            space_owner[sid] = la
            retention[sid] = int((s or {}).get("retention_days", RETENTION_DAYS))
        for fo in la["folders"]:
            folders_by_space.setdefault(fo["space"], []).append(fo)
    return lay, space_owner, folders_by_space, retention


LAYOUT, SPACE_OWNER, FOLDERS_BY_SPACE, RETENTION = load_layout()
auto_groups = {}  # space -> the group made up for it
auto_lock = threading.Lock()


def auto_group(space):
    with auto_lock:
        if space not in auto_groups:
            name = space.replace("-", " ")
            auto_groups[space] = {"id": space, "name": name[:1].upper() + name[1:], "description": "", "folders": [], "_tops": {},
                                  "spaces": {space: {"label": "", "retention_days": RETENTION_DAYS}}}
        return auto_groups[space]


def auto_folder(la, space, path):
    """The folder for a path that the layout does not place: its top-level directory, or "Other files"."""
    top = path.split("/", 1)[0] if "/" in path and "_tops" in la else None
    with auto_lock:
        tops = la.setdefault("_tops", {})
        if top is not None and top not in tops and len(tops) >= AUTO_FOLDERS:
            top = None
        fo = tops.get(top)
        if not fo:
            slug = re.sub(r"[^a-z0-9]+", "-", (top or "").lower()).strip("-")[:30]
            taken = {f["id"] for f in la["folders"]}
            fid = slug if slug and slug not in taken else f"{slug or 'files'}-{zlib.crc32((top or space).encode()):x}" if slug or "files" in taken else "files"
            fo = tops[top] = {"id": fid, "name": top or "Other files", "icon": "folder", "space": space}
            la["folders"].append(fo)
        return fo


def classify(space, path):
    """(group, folder) for a path."""
    for fo in FOLDERS_BY_SPACE.get(space, []):
        if fo["_re"].search(path):
            return SPACE_OWNER[space], fo
    la = SPACE_OWNER.get(space) or auto_group(space)
    return la, auto_folder(la, space, path)


def groups():
    """Every group with something in it, the ones from the layout first."""
    for (space,) in q("SELECT DISTINCT space FROM files"):
        if space not in SPACE_OWNER:
            auto_group(space)
    return LAYOUT["launchers"] + [auto_groups[k] for k in sorted(auto_groups)]


# ---------------------------------------------------------------- storage
for d in ("blobs", "tmp", "library"):
    os.makedirs(os.path.join(DATA, d), exist_ok=True)

db = sqlite3.connect(os.path.join(DATA, "manifest.db"), check_same_thread=False, isolation_level=None)
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA synchronous=FULL")
db.executescript(
    """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS files(space TEXT, path TEXT, sha TEXT, size INTEGER, mtime INTEGER,
    deleted INTEGER, rev INTEGER, device TEXT, updated REAL, PRIMARY KEY(space, path));
CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY AUTOINCREMENT, space TEXT, path TEXT, sha TEXT,
    size INTEGER, mtime INTEGER, deleted INTEGER, rev INTEGER, device TEXT, updated REAL);
CREATE INDEX IF NOT EXISTS history_path ON history(space, path, rev);
CREATE INDEX IF NOT EXISTS history_updated ON history(updated);
CREATE INDEX IF NOT EXISTS files_rev ON files(space, rev);
CREATE TABLE IF NOT EXISTS devices(name TEXT PRIMARY KEY, version TEXT, status TEXT, seen REAL, addr TEXT);
CREATE TABLE IF NOT EXISTS servers(name TEXT PRIMARY KEY, info TEXT, seen REAL);
CREATE INDEX IF NOT EXISTS history_rev ON history(rev);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, kind TEXT, server TEXT, text TEXT);
"""
)
for row in db.execute("SELECT space, path FROM history GROUP BY space, path ORDER BY MIN(rev)").fetchall():
    classify(*row)  # the same order on every server gives the same folders
dblock = threading.Lock()
changed = threading.Condition()
lock_state = {"device": None, "app": None, "since": 0.0, "seen": 0.0}
started = time.time()


def q(sql, args=()):
    with dblock:
        return db.execute(sql, args).fetchall()


def current_rev():
    r = q("SELECT v FROM meta WHERE k='rev'")
    return int(r[0][0]) if r else 0


def blob_path(sha):
    return os.path.join(DATA, "blobs", sha[:2], sha)


def norm_path(p):
    p = p.replace("\\", "/").strip("/")
    parts = p.split("/")
    if not p or any(x in ("", ".", "..") for x in parts) or ":" in p or len(p) > 1024:
        raise ValueError("bad path")
    return p


SAFE_NAME = re.compile(r'[<>:"|?*\x00-\x1f]')


def library_path(space, path):
    la, fo = classify(space, path)
    top = SAFE_NAME.sub("_", la["name"]) if la else "_unsorted"
    sub = SAFE_NAME.sub("_", fo["name"]) if fo else space
    return os.path.join(DATA, "library", top, sub, *path.split("/"))


def force_remove(p):
    try:
        os.remove(p)
    except PermissionError:
        os.chmod(p, 0o644)  # read-only blob links (Windows won't delete them otherwise)
        os.remove(p)


def rm_tree(path):
    for root, dirs, files in os.walk(path, topdown=False):
        for f in files:
            force_remove(os.path.join(root, f))
        for d in dirs:
            os.rmdir(os.path.join(root, d))
    os.rmdir(path)


def library_set(space, path, sha):
    """Point library/<Launcher>/<Folder>/<path> at the blob (hard link), or remove it when sha is empty."""
    lp = library_path(space, path)
    try:
        if os.path.lexists(lp):
            force_remove(lp)
        if sha:
            os.makedirs(os.path.dirname(lp), exist_ok=True)
            try:
                os.link(blob_path(sha), lp)
            except OSError:
                shutil.copy2(blob_path(sha), lp)
        else:
            d = os.path.dirname(lp)
            root = os.path.join(DATA, "library")
            while d != root and os.path.isdir(d) and not os.listdir(d):
                os.rmdir(d)
                d = os.path.dirname(d)
    except OSError as e:
        print("library:", path, e, flush=True)


def library_rebuild():
    root = os.path.join(DATA, "library")
    tmp = root + ".old"
    if os.path.exists(tmp):
        rm_tree(tmp)
    os.rename(root, tmp)
    os.makedirs(root)
    n = 0
    for space, path, sha in q("SELECT space, path, sha FROM files WHERE deleted=0"):
        if os.path.exists(blob_path(sha)):
            library_set(space, path, sha)
            n += 1
    try:
        rm_tree(tmp)
    except OSError as e:
        print("library cleanup:", e, flush=True)
    readme = os.path.join(root, "README.txt")
    with open(readme, "w", encoding="utf-8") as f:
        f.write("RelayGrid library: the current copy of every synced file, sorted by group and folder.\n"
                "These are hard links to the stored versions. Treat them as READ-ONLY: to change a file,\n"
                "change it on a PC (or use Restore on the dashboard) and it syncs here.\n"
                "Folders come from layout.json next to manifest.db.\n")
    print(f"library rebuilt: {n} files", flush=True)


class NotInCharge(Exception):
    pass


def commit(space, path, sha, size, mtime, deleted, base, device):
    """Change one path if the server still holds `base` there. Returns (ok, row)."""
    mirror.touch()
    with dblock:
        if mirror.role != "primary":
            raise NotInCharge()
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute(
                "SELECT sha, size, mtime, deleted, rev, device FROM files WHERE space=? AND path=?", (space, path)
            ).fetchone()
            cur = "" if (row is None or row[3]) else row[0]
            if (base or "") != cur:
                db.execute("ROLLBACK")
                return False, row
            if deleted and (row is None or row[3]):
                db.execute("ROLLBACK")
                return True, None
            if row is not None and not deleted and not row[3] and row[0] == sha:
                db.execute("ROLLBACK")
                return True, row
            r = db.execute("SELECT v FROM meta WHERE k='rev'").fetchone()
            rev = (int(r[0]) if r else 0) + 1
            db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('rev', ?)", (str(rev),))
            now = time.time()
            vals = (space, path, "" if deleted else sha, 0 if deleted else size, mtime, 1 if deleted else 0, rev, device, now)
            db.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?,?,?,?)", vals)
            db.execute(
                "INSERT INTO history(space, path, sha, size, mtime, deleted, rev, device, updated) VALUES(?,?,?,?,?,?,?,?,?)",
                vals,
            )
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
    library_set(space, path, "" if deleted else sha)
    with changed:
        changed.notify_all()
    emit("change", device=device, sha=vals[2], size=vals[3], deleted=bool(deleted), rev=rev, **place(space, path))
    return True, (vals[2], vals[3], vals[4], vals[5], rev, device)


# ---------------------------------------------------------------- live feed (the dashboard's Live map)
# What the machines are doing right now, kept only in memory. Nothing here may ever get in the way of a
# sync, so emit() never raises and never waits for a viewer.
feed = collections.deque(maxlen=3000)
feed_cond = threading.Condition()
feed_state = {"seq": 0, "viewers": 0}
moving = {}  # transfers under way: id -> its last event
device_at = {r[1]: r[0] for r in q("SELECT name, addr FROM devices ORDER BY seen")}
MAX_VIEWERS = 12


def emit(kind, **ev):
    try:
        with feed_cond:
            feed_state["seq"] += 1
            ev.update(seq=feed_state["seq"], kind=kind, t=time.time())
            feed.append(ev)
            if "id" in ev:
                if kind == "end":
                    moving.pop(ev["id"], None)
                else:
                    moving[ev["id"]] = ev
            feed_cond.notify_all()
    except Exception as e:
        print("live feed:", e, flush=True)


traffic = {}  # machine -> {"up": {minute: bytes}, "down": {minute: bytes}}, the last hour only
traffic_lock = threading.Lock()


def count_bytes(device, way, n):
    m = int(time.time()) // 60
    with traffic_lock:
        bins = traffic.setdefault(device, {"up": {}, "down": {}})[way]
        bins[m] = bins.get(m, 0) + n
        for old in [k for k in bins if k < m - 60] if len(bins) > 61 else ():
            del bins[old]


def traffic_report():
    first = int(time.time()) // 60 - 59
    with traffic_lock:
        return {"start": first * 60, "minutes": 60,
                "series": {d: {w: [b.get(first + i, 0) for i in range(60)] for w, b in ways.items()} for d, ways in traffic.items()}}


def host_report():
    # how busy this server itself is; None where the system doesn't say
    try:
        with open("/proc/meminfo") as f:
            mem = {k: int(v.split()[0]) * 1024 for k, v in (line.split(":", 1) for line in f)}
        return {"load": os.getloadavg()[0], "cpus": os.cpu_count() or 1, "mem_total": mem["MemTotal"], "mem_free": mem["MemAvailable"]}
    except (OSError, KeyError, ValueError, AttributeError, IndexError):
        return None


TOPICS = {"wait": "wait", "heartbeat": "heartbeat", "manifest": "manifest", "commit": "commit", "lock": "lock",
          "replica": "replica", "digest": "digest", "hello": "server", "overview": "page", "browse": "page", "history": "page"}


class Transfer:
    """Reports one blob on its way in ("up") or out ("down")."""

    def __init__(self, way, device, sha, size):
        self.ev = dict(id=uuid.uuid4().hex[:12], way=way, device=device, sha=sha, size=size)
        self.done, self.last = 0, time.time()
        try:
            if way == "down":
                row = q("SELECT space, path FROM files WHERE sha=? AND deleted=0 LIMIT 1", (sha,))
                if row:
                    self.ev.update(place(*row[0]))
        except Exception as e:
            print("live feed:", e, flush=True)
        emit("start", done=0, **self.ev)

    def moved(self, n):
        self.done += n
        count_bytes(self.ev["device"], self.ev["way"], n)
        now = time.time()
        if now - self.last > 0.15:
            self.last = now
            emit("progress", done=self.done, **self.ev)

    def end(self, ok):
        emit("end", done=self.done, ok=ok, **self.ev)


def place(space, path):
    la, fo = classify(space, path)
    return dict(space=space, path=path, launcher=la["id"] if la else "", folder=fo["id"] if fo else "")


def housekeeping():
    last = 0
    while True:
        time.sleep(3600)
        if mirror.asleep and time.time() - last < 86400:
            continue
        last = time.time()
        try:
            now = time.time()
            for s in [r[0] for r in q("SELECT DISTINCT space FROM history")]:
                cutoff = now - RETENTION.get(s, 30) * 86400
                q(
                    """DELETE FROM history WHERE space=? AND updated<? AND id NOT IN (
                         SELECT id FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY path ORDER BY rev DESC) n
                                         FROM history WHERE space=?) WHERE n<=?)""",
                    (s, cutoff, s, KEEP_MIN),
                )
            keep = {r[0] for r in q("SELECT sha FROM files WHERE deleted=0 UNION SELECT sha FROM history WHERE deleted=0")}
            root = os.path.join(DATA, "blobs")
            for d in os.listdir(root):
                for f in os.listdir(os.path.join(root, d)):
                    p = os.path.join(root, d, f)
                    if f not in keep and now - os.path.getmtime(p) > 86400:
                        force_remove(p)
            for f in os.listdir(os.path.join(DATA, "tmp")):
                p = os.path.join(DATA, "tmp", f)
                if now - os.path.getmtime(p) > 86400:
                    os.remove(p)
        except Exception as e:
            print("housekeeping:", e, flush=True)


# ---------------------------------------------------------------- stats cache
_stats = {"t": 0, "v": None}


def storage_stats():
    if time.time() - _stats["t"] < 60 and _stats["v"]:
        return _stats["v"]
    total = count = 0
    root = os.path.join(DATA, "blobs")
    for d in os.listdir(root):
        for f in os.listdir(os.path.join(root, d)):
            try:
                total += os.path.getsize(os.path.join(root, d, f))
                count += 1
            except OSError:
                pass
    du = shutil.disk_usage(DATA)
    v = {"stored_bytes": total, "blobs": count, "disk_total": du.total, "disk_free": du.free,
         "versions": q("SELECT COUNT(*) FROM history")[0][0]}
    _stats.update(t=time.time(), v=v)
    return v


# ---------------------------------------------------------------- several servers
# One server is in charge (the primary) and takes every change. The others are read-only copies: they
# replay the primary's numbered history in order, so they hold the same files, old versions and revision
# numbers, and any of them can take over.
#
# Each time a server takes charge it starts a new, higher term at the revision it had reached. A primary
# that meets a higher term steps down, so an old primary coming back becomes a copy. Changes only it had
# (accepted in the last moment before it went away) are sent on to the new primary, or put in rescued/
# when that file has moved on. A copy takes over when it has not heard from the primary for TAKEOVER
# seconds AND a PC that cannot reach the primary either has turned up here.
HISTORY_COLS = "space, path, sha, size, mtime, deleted, rev, device, updated"
URL_RE = re.compile(r"^https?://[A-Za-z0-9.\-\[\]:]+$")
SERVER_ONLINE = max(3, GREET_EVERY * 3)


def get_meta(k, default=None):
    r = q("SELECT v FROM meta WHERE k=?", (k,))
    return r[0][0] if r else default


def set_meta(k, v):
    q("INSERT OR REPLACE INTO meta(k, v) VALUES(?, ?)", (k, v))


if not get_meta("server_id"):
    set_meta("server_id", uuid.uuid4().hex)


def event(kind, server, text):
    """The log of the servers: down, up, charge. Every server keeps its own, as it saw things."""
    try:
        q("INSERT INTO events(t, kind, server, text) VALUES(?,?,?,?)", (time.time(), kind, server, text[:200]))
        q("DELETE FROM events WHERE id <= (SELECT MAX(id) FROM events) - 500")
    except Exception as e:
        print("event:", e, flush=True)


def replica(since, limit):
    with dblock:
        rows = db.execute(f"SELECT {HISTORY_COLS}, EXISTS(SELECT 1 FROM files f WHERE f.space=h.space AND f.path=h.path AND f.rev=h.rev)"
                          " FROM history h WHERE rev>? ORDER BY rev LIMIT ?", (since, limit)).fetchall()
        at = db.execute(f"SELECT {HISTORY_COLS} FROM history WHERE rev=?", (since,)).fetchone()
        rev = db.execute("SELECT v FROM meta WHERE k='rev'").fetchone()
        sid = db.execute("SELECT v FROM meta WHERE k='server_id'").fetchone()[0]
        terms, term = mirror.terms, mirror.term
    return {"id": mirror.cluster() or sid, "name": NAME, "rev": int(rev[0]) if rev else 0, "at": at, "rows": rows, "term": term, "terms": terms}


FILE_COLS = "space, path, sha, size, mtime, deleted, rev, device, updated"


def file_sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


_print = {"of": None, "v": ""}


def manifest_print():
    """Short name for the whole list of files. Two servers that show the same one hold the same files."""
    of = (current_rev(), mirror.term, mirror.verified)
    if _print["of"] != of:
        _print.update(v=digest()["digest"][:8], of=of)
    return _print["v"]


def digest():
    """One fingerprint for everything the server holds now, to compare two servers."""
    h = hashlib.sha256()
    with dblock:
        rev = db.execute("SELECT v FROM meta WHERE k='rev'").fetchone()
        n = 0
        for row in db.execute("SELECT space, path, sha, size, mtime, deleted, rev FROM files ORDER BY space, path"):
            h.update(json.dumps(row).encode() + b"\n")
            n += 1
    return {"rev": int(rev[0]) if rev else 0, "digest": h.hexdigest(), "rows": n}


def self_report():
    s = storage_stats()
    r = dict(name=NAME, version=VERSION, rev=current_rev(), urls=URLS, host=host_report(), blobs=s["blobs"],
             stored_bytes=s["stored_bytes"], disk_free=s["disk_free"], disk_total=s["disk_total"],
             files=q("SELECT COUNT(*) FROM files WHERE deleted=0")[0][0], role=mirror.role, term=mirror.term, main=MAIN, offer=updates.offer,
             manifest=manifest_print(), lacking=len(mirror.lacking))
    if mirror.role == "copy":
        r.update(state=mirror.state, note=mirror.note, verified=mirror.verified)
    return r


# Connections on which a sleeping machine or copy waits. Nothing is sent over them, but a closed one shows.
held, held_lock = {}, threading.Lock()


def keep_alive(sock):
    """Lets the system notice, with an empty packet every 10 minutes, that the other end is gone."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for o, v in (("TCP_KEEPIDLE", 600), ("TCP_KEEPINTVL", 30), ("TCP_KEEPCNT", 4)):
            if hasattr(socket, o):
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, o), v)
    except OSError:
        pass


def look_at_held():
    """Whoever still holds a connection is there, although it says nothing."""
    with held_lock:
        waiting = list(held.items())
    for k, (server, name, sock) in waiting:
        try:
            gone = bool(select.select([sock], [], [], 0)[0]) and not sock.recv(1, socket.MSG_PEEK)
        except (OSError, ValueError):
            gone = True
        if gone:
            with held_lock:
                held.pop(k, None)
        elif server:
            mirror.heard_from[name] = time.time()
        else:
            q("UPDATE devices SET seen=? WHERE name=?", (time.time(), name))


# News that servers pass on, so that each of them can show the whole grid. Times travel as ages, because the clocks
# of two servers may differ.
def news():
    look_at_held()
    now = time.time()
    n = {"devices": [dict(name=d[0], version=d[1], status=d[2], addr=d[4], age=max(0, now - d[3]))
                     for d in q("SELECT name, version, status, seen, addr FROM devices ORDER BY seen DESC LIMIT 100")]}
    if mirror.role == "primary":
        n["lock"] = lock_share()
        if mirror.took_over and mirror.took_over.get("chosen"):
            n["chosen_ago"] = max(0, now - mirror.took_over["t"])
    return n


def is_age(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x < 1e10


def learn(b):
    """Takes in another server's news about the machines; whoever heard from a machine last is right."""
    now, have = time.time(), dict(q("SELECT name, seen FROM devices"))
    for d in (b.get("devices") if isinstance(b.get("devices"), list) else [])[:100]:
        if not isinstance(d, dict) or not isinstance(d.get("name"), str) or not d["name"] or not is_age(d.get("age")):
            continue
        name, seen = d["name"][:64], now - d["age"]
        if seen > have.get(name, 0) + 2:  # more than the time the message took, or two servers would keep a machine alive
            q("INSERT OR REPLACE INTO devices VALUES(?,?,?,?,?)",
              (name, str(d.get("version") or "")[:32], str(d.get("status") or "")[:500], seen, str(d.get("addr") or "")[:64]))


def lock_share():
    i, now = lock_info(), time.time()
    return {"device": i["device"], "app": i["app"], "since": now - i["since"], "seen": now - i["seen"]} if i["held"] else None


def lock_adopt(x):
    """Carries on the lock that the server in charge before held."""
    if isinstance(x, dict) and isinstance(x.get("device"), str) and is_age(x.get("since")) and is_age(x.get("seen")) and x["seen"] < LOCK_TTL:
        now = time.time()
        with dblock:
            if mirror.role == "primary" and not lock_state["device"]:
                lock_state.update(device=x["device"][:64], app=str(x.get("app") or "")[:60] or None, since=now - x["since"], seen=now - x["seen"])


def clean_report(b):
    """Only the expected fields, in the expected shape: the dashboard shows these."""
    num = lambda k: b[k] if isinstance(b.get(k), (int, float)) and not isinstance(b.get(k), bool) else 0
    out = {k: num(k) for k in ("rev", "blobs", "stored_bytes", "disk_free", "disk_total", "files", "verified", "term", "lacking")}
    out.update({k: str(b.get(k) or "")[:200] for k in ("version", "state", "note", "role", "manifest")})
    out["urls"] = [u for u in (b.get("urls") if isinstance(b.get("urls"), list) else []) if isinstance(u, str) and URL_RE.match(u)][:4]
    out["main"] = b.get("main") is True
    h = b.get("host")
    out["host"] = {k: h[k] for k in ("load", "cpus", "mem_total", "mem_free")} if isinstance(h, dict) and all(
        isinstance(h.get(k), (int, float)) for k in ("load", "cpus", "mem_total", "mem_free")) else None
    return out


def servers_report():
    """The other servers as this one sees them, also those it has never reached."""
    now, copy = time.time(), mirror.role == "copy"
    known = {name: dict(json.loads(info), seen=seen) for name, info, seen in q("SELECT name, info, seen FROM servers") if name != NAME}
    for name, urls in PEERS.items():
        known.setdefault(name, dict(clean_report({"urls": urls}), seen=0))
    boss = mirror.primary.get("name") if copy else None
    if boss and boss != NAME:
        i = known.setdefault(boss, dict(clean_report({}), seen=0))
        if mirror.seen >= i["seen"]:
            known[boss] = dict(i, **{k: v for k, v in mirror.primary.items() if v or k not in i}, seen=mirror.seen)
    rev = max(current_rev(), mirror.leader_rev) if copy else current_rev()
    out = []
    for name, i in sorted(known.items()):
        told = i["seen"]  # when it last said how it is; one from before 3.2 may answer without saying
        i["seen"] = max(told, mirror.heard_from.get(name, 0))
        lead = name == boss  # one that went away while in charge still calls itself that
        out.append(dict(i, name=name, role="primary" if lead else "copy", online=now - i["seen"] < SERVER_ONLINE,
                        state="" if lead or i.get("role") == "primary" else i.get("state", ""), behind=0 if lead or not told else max(0, rev - i["rev"])))
    return out


class Stop(Exception):
    """The primary does not look like the one being copied. Keep what is here and touch nothing."""


class Mirror:
    """This server's place among the others: which one is in charge, and copying from it."""
    CHECK_EVERY = 3600
    REHASH_EVERY = 86400
    WITNESS_FOR = 75

    def __init__(self):
        self.role = get_meta("role") or ("copy" if START_AS_COPY else "primary")
        self.term = int(get_meta("term", "1"))
        self.terms = json.loads(get_meta("terms", "[[1, 0]]"))  # [term, revision it started after]
        self.leader_rev = int(get_meta("leader_rev", "0"))  # the newest revision known to exist
        self.took_over = json.loads(get_meta("took_over", "null"))
        self.rescued = int(get_meta("rescued", "0"))
        self.state, self.note, self.verified, self.seen = "starting", "", 0, 0.0
        self.primary = json.loads(get_meta("primary_info", "null")) or {}
        self.checked = self.rehashed = self.looked = self.witness = 0.0
        self.checked_rev = -1  # the revision at which the manifests were last found equal
        self.lacking, self.care = {}, threading.Event()  # current files that are not here: sha -> size, space, path, since
        self.heard = 0  # the highest term a PC has mentioned
        self.contact = time.time()  # last sign of life from a primary
        self.falling, self.slept, self.down = None, set(), []  # on the way to sleep: who asked, who was told to, who does
        self.waits = {}  # who waited here for news lately, and can sleep
        self.asleep, self.asleep_since, self.active = False, 0.0, time.time()  # see maybe_sleep
        self.line, self.greeted = None, 0.0  # the connection a sleeping copy waits on; the last round of news
        self.recheck = False  # the server being copied may no longer be the one in charge
        self.steady = 0.0  # in sync without a break since
        self.not_before = 0.0  # when the main server may ask for its place again
        self.boss_lock, self.boss_lock_at, self.chosen_at = None, 0.0, 0.0  # news from the primary
        self.heard_from, self.up, self.good_url = {}, {}, {}  # the other servers: last contact, whether up, address that works
        self.base = None  # address of the primary
        self.nudge, self.wake = threading.Event(), threading.Event()
        self.turn = threading.RLock()  # one role change at a time

    def cluster(self):
        """Names the shared history. Servers with a different one never copy from each other."""
        return get_meta("primary_id") or (get_meta("server_id") if current_rev() else None)

    def health(self):
        return {"ok": True, "version": VERSION, "rev": current_rev(), "name": NAME, "role": self.role, "term": self.term, "cluster": self.cluster(), "main": MAIN, "asleep": self.asleep}

    def all_urls(self):
        return URLS + [u for us in PEERS.values() for u in us]

    def who(self):
        return self.primary.get("name") or "the main server"

    # ---- talking to the others
    # ---- sleeping
    def touch(self):
        """Something changes: everybody is needed."""
        if self.role != "primary":
            return
        self.active = time.time()
        self.stop_falling()
        if self.asleep:
            self.rise("something changed")

    def sleeps(self, name):
        return self.asleep or name in self.slept

    def fall_asleep(self, active, who, why):
        """One after the other: each is told, and has to be seen sleeping before the next one. This server goes last."""
        with changed:
            if self.falling is not None or self.asleep:
                return True
            if self.active != active:
                return False
            self.falling, self.slept, self.down = why, set(), []
        threading.Thread(target=self.fall, args=(active, who, why), daemon=True).start()
        return True

    def fall(self, active, who, why):
        fine = lambda: self.falling is not None and self.active == active and self.role == "primary"

        def rest(seconds, until=lambda: False):
            end = time.time() + seconds
            while time.time() < end and fine() and not until():
                time.sleep(min(.1, SLEEP_PACE))
            return fine()
        try:
            show = lambda stage, name, way="", **x: emit("sleep", stage=stage, device=name, way=way, pace=SLEEP_PACE, why=why, **x)
            lately = {n for n, t in list(self.waits.items()) if time.time() - t < 60}
            servers = [p["name"] for p in servers_report() if p["online"] and p["name"] in lately]
            order = servers + sorted(lately - set(servers) - set(PEERS), key=lambda n: (n == who, n))
            if who:
                show("ask", who, "up")
                rest(SLEEP_PACE * 1.2)
            for name in order:
                if not fine():
                    break
                show("send", name, "down")
                if not rest(SLEEP_PACE):
                    break
                with changed:
                    if not fine():
                        break
                    self.slept.add(name)
                    changed.notify_all()

                def there():
                    with held_lock:
                        return any(h[1] == name for h in held.values())
                rest(8, there)  # it comes back on its silent connection: it sleeps
                ok = there()
                if ok:
                    self.down.append(name)
                if not fine():
                    break
                show("down", name, "up", ok=ok)
                rest(SLEEP_PACE * .6)
            rest(SLEEP_PACE * .6)
            if self.role == "primary" and self.lie_down(active):
                show("all", NAME)
                event("sleep", NAME, why)
        finally:
            self.stop_falling()

    def stop_falling(self):
        with changed:
            if self.falling is None:
                return
            self.falling, self.slept, self.down = None, set(), []
            changed.notify_all()
        emit("sleep", stage="stop", device=NAME, way="", pace=SLEEP_PACE, why="something changed")

    def rise(self, why=""):
        self.stop_falling()
        if not self.asleep:
            return
        look_at_held()  # those are not away just because they said nothing all night
        now = time.time()
        with changed:
            self.asleep, self.asleep_since, self.active = False, 0.0, now
            for n in PEERS:
                if self.up.get(n):
                    self.heard_from[n] = max(now, self.heard_from.get(n, 0))
            changed.notify_all()  # everyone who waits hears it at once
        if self.role == "primary" and why:
            event("wake", NAME, why)
            emit("sleep", stage="wake", device=NAME, way="", pace=SLEEP_PACE, why=why)
        self.nudge.set()
        self.wake.set()

    def lie_down(self, unless_after=None):
        with changed:
            if unless_after is not None and self.active != unless_after:
                return False  # something came in just now
            self.asleep, self.asleep_since = True, time.time()
            self.falling, self.slept, self.down = None, set(), []
            changed.notify_all()
        return True

    def hang_up(self):
        """Ends the silent wait of a sleeping copy, because the server at the other end may be gone."""
        line = self.line
        if self.asleep and line:
            try:
                line.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def maybe_sleep(self):
        """The server in charge sends the whole grid to sleep, once every server has everything and nothing happens."""
        if not SLEEP_AFTER or self.asleep or self.falling is not None or self.role != "primary":
            return
        now, active = time.time(), self.active
        quiet = now - active
        if lock_info()["held"] or moving or self.repairing():
            self.active = now
            return
        here = [s or "" for s, seen in q("SELECT status, seen FROM devices") if now - seen < 120]
        if quiet < (SLEEP_AFTER if here else min(SLEEP_AFTER, 120)) or any(not s.startswith(("in sync", "synced")) for s in here):
            return
        for p in servers_report():
            if not p["online"] or p["state"] != "in sync" or p["behind"] or not p["verified"] or p.get("lacking"):
                return
            if p.get("main") and not (self.took_over or {}).get("chosen"):
                return  # that one is about to take its place back
        if self.role == "primary":
            self.fall_asleep(active, "", "everything is in sync and nothing changes")

    def sleep_now(self, who):
        """Somebody asks for it. Returns why not, or nothing: a server that is away is no reason, unsynced files are."""
        active = self.active
        if self.asleep or self.falling is not None:
            return ""
        lock = lock_info()
        if lock["held"]:
            return f"{lock['app'] or 'A program'} is running on {lock['device']}"
        if moving:
            return "Files are being moved right now"
        if self.repairing():
            return "A missing file is being fetched"
        now = time.time()
        for name, status, seen in q("SELECT name, status, seen FROM devices"):
            if now - seen < 120 and not (status or "").startswith(("in sync", "synced")):
                return f"{name} is not in sync yet"
        for p in servers_report():
            if p["online"] and (p["state"] != "in sync" or p["behind"]):
                return f"{p['name']} is still copying files"
            if p["online"] and p.get("main") and not (self.took_over or {}).get("chosen"):
                return f"{p['name']} is about to take charge again"
        return "" if self.fall_asleep(active, who, f"{who} asked for it") else "Something changed just now"

    def request(self, method, path, body=None, timeout=40, base=None, size=None):
        u = urllib.parse.urlsplit(base or self.base or "")
        if not u.hostname:
            raise OSError("no server is in charge")
        c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
        try:
            if timeout > HOLD:
                c.timeout = 10  # to connect
                c.connect()
                c.sock.settimeout(timeout)
                keep_alive(c.sock)
                self.line = c.sock
            c.request(method, path, body, {"Authorization": "Bearer " + TOKEN, "X-Sync-Server": NAME,
                                            **({"Content-Length": str(size)} if size is not None else {})})
            return c, c.getresponse()
        except BaseException:
            c.close()
            raise

    def ask(self, topic, method, path, body=None, timeout=40):
        data = json.dumps(body).encode() if body is not None else None
        n = len(path) + 120 + len(data or b"")
        count_bytes(self.who(), "down", n)
        emit("talk", way="down", device=self.who(), topic=topic, size=n, code=0, news=False)
        c, r = self.request(method, path, data, timeout)
        try:
            raw = r.read()
        finally:
            c.close()
        count_bytes(self.who(), "up", len(raw))
        emit("talk", way="up", device=self.who(), topic=topic, size=len(raw), code=r.status, news=False)
        if r.status != 200:
            raise OSError(f"{self.who()} answered {r.status}")
        self.contact = time.time()
        return json.loads(raw)

    def look(self):
        """Every other server's health, None for the ones that do not answer."""
        out = {}

        def one(name, urls):
            for u in urls:
                try:
                    c, r = self.request("GET", "/api/v1/health", timeout=4, base=u)
                    try:
                        h = json.loads(r.read())
                    finally:
                        c.close()
                    if r.status == 200 and isinstance(h, dict) and h.get("ok"):
                        out[name] = dict(h, base=u, role=h.get("role") or "unknown", term=int(h.get("term") or 0), rev=int(h.get("rev") or 0))
                        return
                except (OSError, ValueError, http.client.HTTPException):
                    pass
        ts = [threading.Thread(target=one, args=x, daemon=True) for x in PEERS.items()]
        [t.start() for t in ts]
        [t.join(9) for t in ts]
        return {n: out.get(n) for n in PEERS}

    # ---- changing roles
    def save(self):  # with dblock held
        for k, v in (("role", self.role), ("term", self.term), ("terms", json.dumps(self.terms)), ("leader_rev", self.leader_rev),
                     ("took_over", json.dumps(self.took_over))):
            db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES(?, ?)", (k, str(v)))

    def step_down(self, why):
        with self.turn:
            with dblock:
                if self.role != "primary":
                    return
                self.role, self.base, self.took_over = "copy", None, None
                r = db.execute("SELECT v FROM meta WHERE k='rev'").fetchone()
                self.leader_rev = int(r[0]) if r else 0
                self.save()
                lock_state.update(device=None, app=None, since=0.0, seen=0.0)
            self.state, self.note, self.contact, self.witness, self.checked = "waiting", "Finding the server in charge", time.time(), 0.0, 0.0
            self.steady, self.boss_lock = 0.0, None
        self.active = time.time()
        self.rise()
        event("copy", NAME, why)
        print("stepped down:", why, flush=True)
        self.wake.set()

    def promote(self, why, above=0, chosen=False, lock=None):
        with self.turn:
            old = dict(self.primary)
            with dblock:
                if self.role == "primary":
                    return
                r = db.execute("SELECT v FROM meta WHERE k='rev'").fetchone()
                # Terms end in digits that belong to one server, so two servers can never start the same one.
                self.term = (max(self.term, above, self.heard) // 100 + 1) * 100 + zlib.crc32(NAME.encode()) % 97
                self.terms = [*self.terms, [self.term, int(r[0]) if r else 0]]
                self.role, self.took_over = "primary", {"t": time.time(), "from": old.get("name", ""), "why": why, "chosen": chosen}
                self.save()
                if old.get("name"):  # keep showing the server that was in charge
                    db.execute("INSERT OR REPLACE INTO servers VALUES(?,?,?)",
                               (old["name"], json.dumps(dict(clean_report(old), role="copy", state="")), self.seen))
        print(f"IN CHARGE, term {self.term}: {why}", flush=True)
        event("charge", NAME, why)
        self.active = time.time()
        self.looked = 0.0  # what this server now answers for should really be here
        self.care.set()
        self.hang_up()
        self.rise()
        if lock is None and self.boss_lock:
            lock = dict(self.boss_lock, **{k: self.boss_lock[k] + time.time() - self.boss_lock_at for k in ("since", "seen")})
        lock_adopt(lock)
        self.nudge.set()  # tell the others now
        with changed:
            changed.notify_all()

    def rank(self, term, rev, name):
        return (term, rev, [-ord(c) for c in name])

    def maybe_take_over(self, found):
        if any(h and h["role"] in ("primary", "unknown") for h in found.values()) or not self.cluster():
            return
        rev = current_rev()
        if rev < self.leader_rev:
            self.note = f"{self.who()} is away and has {self.leader_rev - rev} changes this copy never got"
            return
        mine = self.rank(self.term, rev, NAME)
        if any(h and h.get("cluster") == self.cluster() and self.rank(h["term"], h["rev"], n) > mine for n, h in found.items()):
            return  # that one is at least as up to date and will do it
        quiet, everyone = time.time() - self.contact, all(found.values())
        if everyone and quiet >= min(15, TAKEOVER):
            self.promote("no server was in charge")
        elif quiet >= TAKEOVER and time.time() - self.witness < self.WITNESS_FOR:
            self.promote(f"{self.who()} could not be reached")

    def take_charge(self, force, why="chosen on the dashboard", chosen=True):
        """Someone asked for this server to be in charge. The old primary stops first, so nothing is missed."""
        with self.turn:
            if self.role == "primary":
                return
            if not self.cluster():
                raise Stop("there is nothing on this server yet")
            found, lock = self.look(), None
            boss = max((h for h in found.values() if h and h["role"] == "primary"), key=lambda h: h["term"], default=None)
            if boss:
                self.base = boss["base"]
                if boss["rev"] - current_rev() > 500:
                    raise Stop("this copy is still catching up")
                d = self.ask("server", "POST", "/api/v1/servers/stepdown", {})
                lock = d.get("lock") or {}
                self.pull()
                if current_rev() < d["rev"]:
                    raise Stop("could not get the last changes")
            elif current_rev() < self.leader_rev and not force:
                raise Stop(f"this copy is missing {self.leader_rev - current_rev()} changes")
            self.promote(why, max([h["term"] for h in found.values() if h] or [0]), chosen, lock)

    def maybe_return(self):
        """The main server takes its place back: once it has every change, compared its files and stayed in sync for a while."""
        now = time.time()
        if not MAIN or self.role != "copy" or self.state != "in sync" or not self.steady or now < self.not_before:
            return
        if not self.checked or not self.rehashed or self.repairing() or current_rev() < self.leader_rev or self.primary.get("main"):
            return
        if self.chosen_at > started:  # somebody put the other one in charge while this server was up: respect that until it restarts
            return
        # A server that keeps crashing must not cause switch after switch: every return within an hour doubles the wait.
        back = [t for t in json.loads(get_meta("returns", "[]")) if now - t < 3600]
        if now - self.steady < min(RETURN_AFTER * 2 ** len(back), 900):
            return
        self.not_before = now + 60
        self.take_charge(False, "the main server is back and has everything", False)
        set_meta("returns", json.dumps([*back, now]))

    def first_look(self):
        """Before serving: has another server taken over, or does it have more than this one?"""
        if self.role != "primary" or not PEERS:
            return
        for n, h in self.look().items():
            if not h:
                continue
            if h["role"] == "primary" and h["term"] > self.term:
                return self.step_down(f"{n} took over")
            if h.get("cluster") and h["rev"] > 0 and not current_rev():
                return self.step_down(f"nothing is stored here, {n} has everything")
            if h["role"] == "copy" and h.get("cluster") == self.cluster() and h["term"] >= self.term and h["rev"] > current_rev():
                return self.step_down(f"{n} has newer files than this server")

    def watch(self):
        for n, h in self.look().items():
            if h and h["role"] == "primary" and h.get("cluster") == self.cluster() and (h["term"], n) > (self.term, NAME):
                return self.step_down(f"{n} took over")

    # ---- copying
    def fetch(self, sha, size, where, needed, base=None, name=None):
        """Get one blob, checked against its own name before it is kept. From the primary, unless another server is named."""
        name = name or self.who()
        dest = blob_path(sha)
        if os.path.exists(dest):
            return True
        if shutil.disk_usage(DATA).free < size + MIN_FREE:
            raise OSError("this server's disk is nearly full")
        c, r = self.request("GET", "/api/v1/blobs/" + sha, timeout=60, base=base)
        tmp = os.path.join(DATA, "tmp", uuid.uuid4().hex)
        try:
            if r.status == 404 and not needed:
                return False  # an old version the primary no longer stores
            if r.status != 200:
                raise OSError(f"{name} answered {r.status} for a file")
            tr = Transfer("up", name, sha, size)
            tr.ev.update(where)
            h, ok = hashlib.sha256(), False
            try:
                with open(tmp, "wb") as f:
                    while b := r.read(1 << 20):
                        h.update(b)
                        f.write(b)
                        tr.moved(len(b))
                    f.flush()
                    os.fsync(f.fileno())
                ok = h.hexdigest() == sha
            finally:
                tr.end(ok)
            if not ok:
                c2, r2 = self.request("HEAD", f"/api/v1/blobs/{sha}?check=1", timeout=60, base=base)  # perhaps it is damaged there
                c2.close()
                raise OSError("a file arrived damaged, fetching it again")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            os.chmod(tmp, 0o444)
            os.replace(tmp, dest)
            return True
        finally:
            c.close()
            if os.path.exists(tmp):
                os.remove(tmp)

    def apply(self, row):
        space, path, sha, size, mtime, deleted, rev, device, updated, current = row
        if not SPACE_RE.match(space) or norm_path(path) != path or not (deleted or SHA_RE.match(sha)):
            raise Stop("the primary sent a change that does not make sense")
        if not deleted:
            self.fetch(sha, size, place(space, path), bool(current))
        vals = (space, path, sha, size, mtime, deleted, rev, device, updated)
        with dblock:
            db.execute("BEGIN IMMEDIATE")
            try:
                if not db.execute("SELECT 1 FROM history WHERE rev=?", (rev,)).fetchone():
                    db.execute(f"INSERT INTO history({HISTORY_COLS}) VALUES(?,?,?,?,?,?,?,?,?)", vals)
                old = db.execute("SELECT space, path, sha, size, mtime, deleted, rev, device, updated FROM files WHERE space=? AND path=?",
                                 (space, path)).fetchone()
                news = old is None or old[6] < rev or (old[6] == rev and old != vals)
                if news:
                    db.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?,?,?,?)", vals)
                r = db.execute("SELECT v FROM meta WHERE k='rev'").fetchone()
                if not r or int(r[0]) < rev:
                    db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('rev', ?)", (str(rev),))
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        if news:
            library_set(space, path, "" if deleted else sha)
            with changed:
                changed.notify_all()
            emit("change", device=self.who(), sha=sha, size=size, deleted=bool(deleted), rev=rev, **place(space, path))

    def rejoin(self, d):
        """Another server took over while this one still held changes of its own: hand those on, then forget them."""
        mine, theirs = [list(x) for x in self.terms], [list(x) for x in d["terms"]]
        n = 0
        while n < min(len(mine), len(theirs)) and mine[n] == theirs[n]:
            n += 1
        fork = min([x[n][1] for x in (mine, theirs) if n < len(x)], default=None)  # where the two histories part
        if fork is None or current_rev() <= fork:
            return
        rows = q(f"SELECT {HISTORY_COLS} FROM history WHERE rev>? ORDER BY rev", (fork,))
        last = {(r[0], r[1]): r for r in rows}
        print(f"{len(rows)} changes were only here; handing them to {self.who()}", flush=True)
        for (space, path), r in last.items():
            sha = r[2]
            if r[5]:
                continue  # a deletion: the file simply stays
            theirs = self.ask("history", "GET", f"/api/v1/spaces/{space}/history?path={urllib.parse.quote(path)}")
            if any(x["sha"] == sha for x in theirs):
                continue
            before = q("SELECT sha, deleted FROM history WHERE space=? AND path=? AND rev<=? ORDER BY rev DESC LIMIT 1", (space, path, fork))
            base = "" if not before or before[0][1] else before[0][0]
            now = "" if not theirs or theirs[0]["deleted"] else theirs[0]["sha"]
            if now == base and self.hand_on(space, path, r, base):
                continue
            keep = os.path.join(DATA, "rescued", f"{time.strftime('%Y-%m-%d', time.localtime(r[8]))}-change-{r[6]}", space, *path.split("/"))
            if os.path.exists(keep):
                continue
            os.makedirs(os.path.dirname(keep), exist_ok=True)
            shutil.copyfile(blob_path(sha), keep)
            self.rescued += 1
            set_meta("rescued", str(self.rescued))
            print("newer version exists, this one is kept in rescued/:", path, flush=True)
        with dblock:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("DELETE FROM history WHERE rev>?", (fork,))
                for space, path in last:
                    db.execute("DELETE FROM files WHERE space=? AND path=?", (space, path))
                    db.execute(f"INSERT INTO files SELECT {HISTORY_COLS} FROM history WHERE space=? AND path=? ORDER BY rev DESC LIMIT 1", (space, path))
                db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('rev', ?)", (str(fork),))
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        for space, path in last:
            r = q("SELECT sha FROM files WHERE space=? AND path=? AND deleted=0", (space, path))
            library_set(space, path, r[0][0] if r else "")
        self.checked = 0.0

    def hand_on(self, space, path, row, base):
        sha, size, mtime, device = row[2], row[3], row[4], row[7]
        with open(blob_path(sha), "rb") as f:
            c, r = self.request("PUT", "/api/v1/blobs/" + sha, f, timeout=120, size=os.path.getsize(blob_path(sha)))
            r.read()
            c.close()
        if r.status != 200:
            raise OSError(f"{self.who()} answered {r.status} for a file")
        body = json.dumps(dict(path=path, sha=sha, size=size, mtime=mtime, base=base, device=device)).encode()
        c, r = self.request("POST", f"/api/v1/spaces/{space}/commit", body)
        r.read()
        c.close()
        if r.status not in (200, 409):
            raise OSError(f"{self.who()} answered {r.status}")
        return r.status == 200

    def pull(self, since=None):
        """Replay the primary's history. Returns when there is nothing newer."""
        first = True
        while True:
            at = current_rev() if since is None else since
            d = self.ask("replica", "GET", f"/api/v1/replica?since={at}&limit=200")
            d.setdefault("term", self.term)
            d.setdefault("terms", self.terms)
            mine, known = current_rev(), self.cluster()
            if known is None:
                set_meta("primary_id", d["id"])
            elif known != d["id"]:
                raise Stop(f"{d['name']} is not the server this copy was made from")
            if first and d["term"] > self.term:
                first = False
                self.rejoin(d)
                if since is None:
                    at = current_rev()
                    if at != mine:
                        d2 = self.ask("replica", "GET", f"/api/v1/replica?since={at}&limit=200")
                        d, mine = dict(d2), at
            if d["rev"] < mine:
                raise Stop(f"{d['name']} went back to an older state")
            if d["at"]:
                here = q(f"SELECT {HISTORY_COLS} FROM history WHERE rev=?", (at,))
                if here and list(here[0]) != list(d["at"]):
                    raise Stop(f"{d['name']} has a different history")
            with dblock:  # what is here is now the start of the primary's history
                if (self.term, self.leader_rev) != (d["term"], d["rev"]) and self.role == "copy":
                    self.term, self.terms, self.leader_rev = d["term"], d["terms"], d["rev"]
                    self.save()
            if not d["rows"]:
                return
            for row in d["rows"]:
                if at >= mine:
                    self.state, self.note = "copying", f"{d['rev'] - row[6] + 1} changes to go"
                self.apply(row)
                at = row[6]
            if since is not None:
                since = at

    def compare(self):
        for attempt in (1, 2, 3):
            d = self.ask("digest", "GET", "/api/v1/replica/digest")
            mine = digest()
            if d["rev"] != mine["rev"]:
                return  # it changed meanwhile; compared again after the next change
            if d["digest"] == mine["digest"]:
                self.checked = self.verified = time.time()
                self.checked_rev = d["rev"]
                return
            if attempt == 1:
                print("copy differs from the primary, replaying its history", flush=True)
                self.pull(0)
            elif attempt == 2:
                self.settle()
        raise Stop("the copy still differs after taking over every file")

    def settle(self):
        """Replaying the history was not enough: go through the primary's manifest file by file and make this one equal."""
        d = self.ask("digest", "GET", "/api/v1/replica/files")
        if d["rev"] != current_rev():
            return
        mine = {(r[0], r[1]): r for r in q(f"SELECT {FILE_COLS} FROM files")}
        theirs = {(r[0], r[1]): tuple(r) for r in d["rows"]}
        wrong = [r for k, r in theirs.items() if mine.get(k) != r]
        extra = [r for k, r in mine.items() if k not in theirs]
        for space, path, sha, size, mtime, deleted, rev, device, updated in wrong:
            if not SPACE_RE.match(space) or norm_path(path) != path or not (deleted or SHA_RE.match(sha)):
                raise Stop("the primary sent a file that does not make sense")
            if not deleted:
                self.fetch(sha, size, place(space, path), True)
        for r in extra:
            if not r[5] and os.path.exists(blob_path(r[2])):  # the primary knows nothing of it: out of the way, not gone
                keep = os.path.join(DATA, "rescued", f"{time.strftime('%Y-%m-%d', time.localtime(r[8]))}-change-{r[6]}", r[0], *r[1].split("/"))
                if not os.path.exists(keep):
                    os.makedirs(os.path.dirname(keep), exist_ok=True)
                    shutil.copyfile(blob_path(r[2]), keep)
                    self.rescued += 1
                    set_meta("rescued", str(self.rescued))
        with dblock:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.executemany("DELETE FROM files WHERE space=? AND path=?", [r[:2] for r in extra])
                db.executemany(f"INSERT OR REPLACE INTO files({FILE_COLS}) VALUES(?,?,?,?,?,?,?,?,?)", wrong)
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        for r in extra:
            library_set(r[0], r[1], "")
        for r in wrong:
            library_set(r[0], r[1], "" if r[5] else r[2])
        print(f"manifest corrected: {len(wrong)} files taken from {self.who()}, {len(extra)} set aside", flush=True)

    # ---- does this server really hold what its manifest says?
    def inspect(self, deep=False):
        """Looks for files that are missing or damaged. A quick look compares sizes, a deep one reads every stored version."""
        for sha, size, space, path in q(f"SELECT sha, MAX(size), space, path FROM {'history' if deep else 'files'} WHERE deleted=0 GROUP BY sha"):
            self.examine(sha, size if not deep else None)
            if deep and self.role == "copy" and not os.path.exists(blob_path(sha)) and sha not in self.lacking and self.base:
                try:
                    self.fetch(sha, size, place(space, path), False)  # an older version
                except (OSError, http.client.HTTPException) as e:
                    print("older version not fetched:", e, flush=True)
        self.looked = time.time()
        if deep:
            self.rehashed = self.looked

    def examine(self, sha, size=None):
        """One stored file. With the right size it is taken for good, without a size it is read."""
        p = blob_path(sha)
        try:
            if os.path.getsize(p) == size or file_sha(p) == sha:
                return
            # Not deleted: it may be the last trace of that version.
            os.makedirs(os.path.join(DATA, "damaged"), exist_ok=True)
            os.replace(p, os.path.join(DATA, "damaged", sha))
            print("damaged file set aside:", sha, flush=True)
        except FileNotFoundError:
            pass
        self.miss(sha)

    def miss(self, sha):
        """A file is not here. If it belongs to the current ones, it is looked for."""
        r = q("SELECT size, space, path FROM files WHERE sha=? AND deleted=0 LIMIT 1", (sha,))
        if not r or sha in self.lacking or os.path.exists(blob_path(sha)):
            return
        self.lacking[sha] = (*r[0], time.time())
        print("missing here, looking for it:", r[0][2], flush=True)
        self.touch()
        self.care.set()

    def regained(self, sha):
        for space, path in q("SELECT space, path FROM files WHERE sha=? AND deleted=0", (sha,)):
            library_set(space, path, sha)
        gone = self.lacking.pop(sha, None)
        old = os.path.join(DATA, "damaged", sha)
        if os.path.exists(old):
            force_remove(old)
        if gone:
            print("complete again:", gone[2], flush=True)
            _stats["t"] = 0
            self.nudge.set()

    def repairing(self):
        """Whether files are being looked for. After an hour nobody seems to have them, and that must not hold up the rest."""
        return any(time.time() - x[3] < 3600 for x in list(self.lacking.values()))

    def repair(self):
        """Gets missing files from whichever server has them, the one in charge first. PCs see the list in the manifest."""
        found = [(n, h) for n, h in self.look().items() if h and h.get("cluster") == self.cluster()]
        found.sort(key=lambda x: (x[1]["role"] != "primary", -x[1]["term"], -x[1]["rev"]))
        for sha, (size, space, path, _) in list(self.lacking.items()):
            if not q("SELECT 1 FROM files WHERE sha=? AND deleted=0", (sha,)):
                self.lacking.pop(sha, None)  # replaced or deleted meanwhile
                continue
            for n, h in found:
                try:
                    if self.fetch(sha, size, place(space, path), False, h["base"], n):
                        self.regained(sha)
                        break
                except (OSError, http.client.HTTPException) as e:
                    print(f"{path} from {n}: {e}", flush=True)

    def tend(self):
        """Runs beside the copying, so that reading everything holds up nothing."""
        delay = 5
        while True:
            try:
                if not self.asleep:
                    if time.time() - self.rehashed > self.REHASH_EVERY:
                        self.inspect(True)
                    elif time.time() - self.looked > self.CHECK_EVERY:
                        self.inspect()
                    if self.lacking and PEERS:
                        self.repair()
            except Exception as e:
                print("checking files:", e, flush=True)
            delay = min(delay * 2, 300) if self.lacking else 5
            if self.care.wait(delay):
                self.care.clear()
                delay = 5

    def greet(self, name, urls):
        """Swaps news with one other server, whichever of its addresses works."""
        body = json.dumps(dict(self_report(), **news())).encode()
        for u in sorted(urls, key=lambda u: u != self.good_url.get(name)):
            try:
                c, r = self.request("POST", "/api/v1/servers/hello", body, 6, u)
                try:
                    raw = r.read()
                finally:
                    c.close()
                if r.status == 421:  # from before 3.2: only the one in charge listens
                    self.heard_from[name], self.good_url[name] = time.time(), u
                    q("UPDATE servers SET seen=? WHERE name=?", (time.time(), name))
                    self.recheck = self.recheck or name == self.who()
                    return
                if r.status != 200:
                    raise OSError(f"{name} answered {r.status}")
                d = json.loads(raw)
                if not isinstance(d, dict) or d.get("name") in (None, "", NAME):
                    raise OSError(f"{u} is not another server")
                if d["name"] != name:  # RELAYGRID_PEERS calls it something else; it knows its own name best
                    global PEERS
                    PEERS = {str(d["name"])[:40] if n == name else n: x for n, x in PEERS.items()}
                    name = str(d["name"])[:40]
            except (OSError, ValueError, http.client.HTTPException):
                continue
            self.good_url[name] = u
            for way, n in (("down", len(body)), ("up", len(raw))):
                count_bytes(name, way, n)
                emit("talk", way=way, device=name, topic="server", size=n, code=200 if way == "up" else 0, news=False)
            return self.take_news(name, d)

    def take_news(self, name, d):
        """What another server says about itself and the machines, asked for or not."""
        now, info = time.time(), clean_report(d)
        self.heard_from[name] = now
        q("INSERT OR REPLACE INTO servers VALUES(?,?,?)", (name, json.dumps(info), now))
        updates.hint(d)
        learn(d)
        # A copy hands on its files as well, so without this the others would go on copying a server that stepped down.
        if self.role == "copy" and (info["role"] == "primary") != (name == self.who()):
            self.recheck = True
        if self.role == "copy" and info["role"] == "primary" and info["term"] >= self.term:
            if self.primary.get("name") in (None, name) or info["term"] > self.primary.get("term", 0):
                info["name"] = name
                if (name, info["urls"]) != (self.primary.get("name"), self.primary.get("urls")):
                    set_meta("primary_info", json.dumps(info))
                self.primary, self.seen = info, now
                self.boss_lock, self.boss_lock_at = d.get("lock") if isinstance(d.get("lock"), dict) and is_age(d["lock"].get("since")) and is_age(
                    d["lock"].get("seen")) else None, now
                self.chosen_at = now - d["chosen_ago"] if is_age(d.get("chosen_ago")) else 0.0
        self.notice()

    def notice(self):
        """Writes down when another server goes away or comes back."""
        now = time.time()
        if self.asleep:
            return  # silence means nothing now
        for name in list(PEERS):
            up = now - self.heard_from.get(name, 0) < SERVER_ONLINE
            if name not in self.up and not up and now - started < SERVER_ONLINE:
                continue  # only just started: give it a moment
            if self.up.get(name, True) != up:
                event("up" if up else "down", name, "answers again" if up else "stopped answering")
            self.up[name] = up

    def greet_all(self, wait=20):
        self.greeted = time.time()
        ts = [threading.Thread(target=self.greet, args=x, daemon=True) for x in PEERS.items()]
        [t.start() for t in ts]
        end = time.time() + wait
        [t.join(max(0, end - time.time())) for t in ts]

    def hello(self):
        while True:
            try:
                if not self.asleep:
                    self.greet_all()
                    self.notice()
                    self.maybe_sleep()
            except Exception as e:
                print("hello:", e, flush=True)
            self.nudge.wait(None if self.asleep else GREET_EVERY)
            self.nudge.clear()

    def copy_once(self):
        if not self.base or self.recheck or time.time() - self.contact > 10:
            self.recheck = False
            found = self.look()
            boss = max(((h["term"], n) for n, h in found.items() if h and h["role"] == "primary" and h["term"] >= self.term), default=None)
            if not boss:
                # a server from before roles existed can only be the primary
                old = next((n for n, h in found.items() if h and h["role"] == "unknown"), None)
                if not old:
                    self.base, self.steady = None, 0.0
                    self.state, self.note = "waiting", f"{self.who()} can't be reached"
                    self.maybe_take_over(found)
                    time.sleep(2)
                    return
                boss = (1, old)
            self.base, self.seen = found[boss[1]]["base"], time.time()
            if self.primary.get("name") != boss[1]:
                self.primary = {"name": boss[1], "urls": [u for u in PEERS[boss[1]] if URL_RE.match(u)], "role": "primary", **{
                    k: 0 for k in ("rev", "blobs", "stored_bytes", "disk_free", "disk_total", "files", "verified", "term")}}
                self.nudge.set()
        before = current_rev()
        with self.turn:
            if self.role != "copy":
                return
            self.pull()
        if time.time() - self.checked > (self.CHECK_EVERY if self.checked_rev == current_rev() else COMPARE_AFTER):
            self.compare()
        if self.state != "in sync" or before != current_rev():
            self.state, self.note = "in sync", ""
            _stats["t"] = 0  # count the stored files again
            self.nudge.set()
        self.steady = self.steady or time.time()
        self.maybe_return()
        if self.role == "copy":
            # the main server on its way back to its place stays awake until it has it
            returning = MAIN and not self.primary.get("main") and self.chosen_at <= started
            if returning:
                self.rise()
            deep, rev = self.asleep, current_rev()
            d = self.ask("wait", "GET", f"/api/v1/wait?since={rev}{'' if returning else f'&asleep={int(deep)}'}&timeout={HOLD if deep else 5 if MAIN else 25}", timeout=HOLD + 60 if deep else 40)
            if self.role == "copy" and isinstance(d, dict) and not returning:
                if d.get("sleep") is not True or d.get("rev") != rev:
                    self.rise()
                elif not self.asleep:
                    self.lie_down()

    def run(self):
        delay = 1
        while True:
            try:
                if self.role == "primary":
                    self.wake.wait(None if self.asleep else 10 if PEERS else 60)
                    self.wake.clear()
                    if PEERS and self.role == "primary" and not self.asleep:
                        self.watch()
                    continue
                self.copy_once()
                delay = 1
            except Stop as e:
                self.rise()
                if self.role == "copy":
                    self.state, self.note = "stopped", str(e)
                    print("STOPPED copying, nothing here was changed:", e, flush=True)
                    self.nudge.set()
                    self.base, self.steady = None, 0.0
                    time.sleep(30)
            except Exception as e:
                if self.asleep and self.role == "copy":
                    self.contact = time.time()  # only now is it known to be away
                    self.rise()
                if self.role == "copy":
                    self.state, self.note = "waiting", str(e)[:200]
                    print("copying paused:", e, flush=True)
                    self.base, self.steady = None, 0.0
                    time.sleep(delay)
                    delay = min(delay * 2, 10)

    def start(self):
        self.first_look()
        threading.Thread(target=self.run, daemon=True).start()
        threading.Thread(target=self.hello, daemon=True).start()
        threading.Thread(target=self.tend, daemon=True).start()


mirror = Mirror()


class Updates:
    """Keeps this server up to date by itself: copies first, the server in charge last, and never while a program is in use."""
    GRACE = min(3600, UPDATE_EVERY * 10)  # how long the server in charge waits for the copies
    STAY = min(60, UPDATE_EVERY * 2)  # a version that ran this long is good

    def __init__(self):
        self.offer, self.checked, self.found, self.wake = "", 0.0, 0.0, threading.Event()

    def hint(self, d):
        """Another server runs or knows a newer version: look now, and not in some hours."""
        news = max(ver(d.get("version")), ver(d.get("offer")))
        if UPDATE and news > max(ver(VERSION), ver(self.offer)) and time.time() - self.checked > min(600, UPDATE_EVERY):
            self.wake.set()

    def get(self, name, limit=5 << 20):
        with urllib.request.urlopen(urllib.request.Request(f"{UPDATE}/{name}", headers={"User-Agent": "RelayGrid"}), timeout=30) as r:
            u = urllib.parse.urlsplit(r.url)
            if u.scheme != "https" and u.hostname != "127.0.0.1":
                raise ValueError("updates only come over https")
            b = r.read(limit + 1)
        if len(b) > limit:
            raise ValueError(name + " is too large")
        return b

    def look(self):
        self.checked = time.time()
        d = json.loads(self.get("server.json", 1 << 16))
        v = str(d.get("version"))
        if ver(v) <= ver(VERSION) or v in update_state()["bad"]:
            self.offer = ""
            return
        if v == self.offer:
            return  # here already, and waiting for its turn
        folder = os.path.join(UPDATES, v)
        os.makedirs(folder, exist_ok=True)
        for name in ("app.py", "dashboard.html"):
            b = self.get(name)
            if hashlib.sha256(b).hexdigest() != d["files"][name]:
                raise ValueError(f"{name} of {v} is damaged")
            with open(os.path.join(folder, name), "wb") as f:
                f.write(b)
        why = self.trial(v, folder)
        if why:
            update_state(bad=[*update_state()["bad"], v][-20:])
            event("update", NAME, f"version {v} was not installed: {why}")
            print(f"version {v} was not installed: {why}", flush=True)
            return
        self.offer, self.found = v, time.time()
        mirror.touch()  # the others have to hear of it
        mirror.nudge.set()

    def trial(self, v, folder):
        """Starts the new version beside this one, on a copy of the database. Returns what is wrong with it."""
        import socket as so
        tmp = os.path.join(DATA, "tmp", "trial-" + uuid.uuid4().hex)
        os.makedirs(tmp)
        try:
            b = sqlite3.connect(os.path.join(tmp, "manifest.db"))
            with dblock:
                db.backup(b)
            b.close()
            shutil.copy(os.path.join(tmp, "manifest.db"), os.path.join(UPDATES, "manifest-before.db"))
            with so.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            e = {k: x for k, x in os.environ.items() if not k.startswith(("RELAYGRID_", "GTA6SYNC_"))}
            e.update(RELAYGRID_DATA=tmp, RELAYGRID_PORT=str(port), RELAYGRID_TOKEN=uuid.uuid4().hex, RELAYGRID_NAME="trial")
            p = subprocess.Popen([sys.executable, "-B", os.path.join(folder, "app.py")], env=e, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for _ in range(60):
                    time.sleep(.5)
                    if p.poll() is not None:
                        return "it doesn't start"
                    try:
                        c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                        c.request("GET", "/api/v1/health")
                        said = json.loads(c.getresponse().read()).get("version")
                        c.close()
                        return "" if said == v else f"it calls itself {said}"
                    except (OSError, ValueError, http.client.HTTPException):
                        pass
                return "it doesn't answer"
            finally:
                p.kill()
                p.wait()
        finally:
            rm_tree(tmp)

    def may_install(self):
        if lock_info()["held"] or moving:
            return False
        if mirror.role == "copy":
            return mirror.state == "in sync"
        behind = [p for p in servers_report() if p["online"] and ver(p["version"]) < ver(self.offer)]
        return not behind or time.time() - self.found > self.GRACE

    def install(self):
        update_state(next=self.offer, tries=0, **{"from": VERSION})
        print(f"updating from {VERSION} to {self.offer}", flush=True)
        with dblock:  # nothing is being written now, and nothing will be
            base = os.environ.pop("RELAYGRID_BOOT", None) or os.path.abspath(__file__)
            sys.stdout.flush()
            if os.name == "nt":
                os._exit(3)  # whatever keeps the server running starts it again
            os.execv(sys.executable, [sys.executable, base])

    def run(self):
        s = update_state()
        if s["next"] == VERSION:
            time.sleep(self.STAY)
            old = [s["good"]] if s["good"] and s["good"] != VERSION else []
            update_state(good=VERSION, next="", tries=0)
            event("update", NAME, f"updated itself from {s['from']} to {VERSION}")
            for d in os.listdir(UPDATES):  # keep this one and the one before
                if ver(d) != (0, 0, 0) and d not in [VERSION, *old]:
                    rm_tree(os.path.join(UPDATES, d))
        else:
            time.sleep(self.STAY)
        while True:
            try:
                if not self.offer or time.time() - self.checked > UPDATE_EVERY:
                    self.look()
                if self.offer and self.may_install():
                    self.install()
            except Exception as e:
                print("looking for updates:", e, flush=True)
            self.wake.wait(min(15, UPDATE_EVERY) if self.offer else UPDATE_EVERY)
            self.wake.clear()

    def start(self):
        if UPDATE:
            os.makedirs(UPDATES, exist_ok=True)
            threading.Thread(target=self.run, daemon=True).start()


updates = Updates()
READ_ONLY = {"error": "this server is a copy and is not in charge"}
NOT_IN_CHARGE = 421


def lock_info_unlocked():
    now = time.time()
    held = bool(lock_state["device"]) and now - lock_state["seen"] < LOCK_TTL
    return {"held": held, "device": lock_state["device"] if held else None, "app": lock_state["app"] if held else None,
            "since": lock_state["since"] if held else 0, "seen": lock_state["seen"] if held else 0, "ttl": LOCK_TTL}


def lock_info():
    if mirror.role == "copy":  # what the server in charge said last
        b, ago = mirror.boss_lock, time.time() - mirror.boss_lock_at
        held = bool(b) and b["seen"] + ago < LOCK_TTL
        return {"held": held, "device": str(b.get("device"))[:64] if held else None, "app": str(b.get("app") or "")[:60] or None if held else None,
                "since": mirror.boss_lock_at - b["since"] if held else 0, "seen": mirror.boss_lock_at - b["seen"] if held else 0, "ttl": LOCK_TTL}
    with dblock:
        return lock_info_unlocked()


def overview():
    if mirror.asleep and time.time() - mirror.greeted > min(10, GREET_EVERY):  # somebody looks: ask around once, without waking anyone
        look_at_held()
        mirror.greet_all(3)
    now = time.time()
    devices = [dict(name=r[0], version=r[1], status=r[2], seen=r[3], addr=r[4], online=now - r[3] < 120)
               for r in q("SELECT name, version, status, seen, addr FROM devices ORDER BY name")]
    rows = q("SELECT space, path, size, rev, device, updated FROM files WHERE deleted=0")
    agg = {}
    for space, path, size, rev, dev, upd in rows:
        la, fo = classify(space, path)
        key = (la["id"] if la else "_", fo["id"] if fo else space)
        a = agg.setdefault(key, {"files": 0, "size": 0, "updated": 0, "device": None})
        a["files"] += 1
        a["size"] += size
        if upd > a["updated"]:
            a["updated"], a["device"] = upd, dev
    launchers = []
    for la in groups():
        folders = []
        for fo in list(la["folders"]):
            a = agg.get((la["id"], fo["id"]), {"files": 0, "size": 0, "updated": 0, "device": None})
            folders.append(dict(id=fo["id"], name=fo["name"], short=fo.get("short"), icon=fo.get("icon", "folder"), space=fo["space"], **a))
        versions = q("SELECT COUNT(*) FROM history WHERE space IN (%s)" % ",".join("?" * len(la["spaces"])), tuple(la["spaces"]))[0][0]
        launchers.append(dict(id=la["id"], name=la["name"], description=la.get("description", ""), folders=folders,
                              spaces={k: v for k, v in la["spaces"].items()}, versions=versions))
    # activity: changes per hour for the last 48 hours, per machine
    start = (int(now) // 3600 - 47) * 3600
    act = {}
    for dev, hour, n in q("SELECT device, CAST(updated/3600 AS INTEGER), COUNT(*) FROM history WHERE updated>=? GROUP BY 1, 2", (start,)):
        act.setdefault(dev, [0] * 48)
        i = hour - start // 3600
        if 0 <= i < 48:
            act[dev][i] += n
    recent = []
    for space, path, size, deleted, rev, dev, upd, sha in q(
        "SELECT space, path, size, deleted, rev, device, updated, sha FROM history ORDER BY rev DESC LIMIT 60"
    ):
        la, fo = classify(space, path)
        recent.append(dict(space=space, path=path, size=size, deleted=bool(deleted), rev=rev, device=dev, updated=upd, sha=sha,
                           launcher=la["name"] if la else space, folder=fo["name"] if fo else "", folder_id=fo["id"] if fo else ""))
    return {"version": VERSION, "rev": current_rev(), "now": now, "uptime": now - started, "lock": lock_info(),
            "devices": devices, "launchers": launchers, "activity": {"start": start, "hours": 48, "series": act},
            "recent": recent, "storage": storage_stats(), "traffic": traffic_report(), "host": host_report(), "servers": servers_report(),
            "events": [dict(t=r[0], kind=r[1], server=r[2], text=r[3]) for r in q("SELECT t, kind, server, text FROM events ORDER BY id DESC LIMIT 40")],
            "update": {"on": bool(UPDATE), "checked": updates.checked, "offer": updates.offer},
            "sleep": {"asleep": mirror.asleep, "since": mirror.asleep_since, "after": SLEEP_AFTER, "falling": mirror.falling is not None, "down": list(mirror.down)},
            "server": dict(name=NAME, role=mirror.role, urls=URLS, term=mirror.term, main=MAIN, took_over=mirror.took_over, rescued=mirror.rescued,
                           manifest=manifest_print(), lacking=len(mirror.lacking),
                           **(dict(state=mirror.state, note=mirror.note, verified=mirror.verified) if mirror.role == "copy" else {}))}


def browse(launcher_id, folder_id):
    la = next((x for x in groups() if x["id"] == launcher_id), None)
    if not la:
        return None
    out = []
    spaces = tuple(la["spaces"])
    rows = q("SELECT space, path, sha, size, mtime, rev, device, updated FROM files WHERE deleted=0 AND space IN (%s)"
             % ",".join("?" * len(spaces)), spaces)
    counts = {(r[0], r[1]): r[2] for r in q("SELECT space, path, COUNT(*) FROM history WHERE space IN (%s) GROUP BY 1, 2"
                                            % ",".join("?" * len(spaces)), spaces)}
    for space, path, sha, size, mtime, rev, dev, upd in rows:
        _, fo = classify(space, path)
        if folder_id and (not fo or fo["id"] != folder_id):
            continue
        out.append(dict(space=space, path=path, sha=sha, size=size, mtime=mtime, rev=rev, device=dev, updated=upd,
                        versions=counts.get((space, path), 1)))
    out.sort(key=lambda x: x["path"].lower())
    return out


# ---------------------------------------------------------------- http
def is_token(x):
    return hmac.compare_digest(str(x).encode("utf-8", "replace"), TOKEN.encode())


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):  # the usual one looks up this computer's name, which can take half a minute on a Mac
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "RelayGrid/" + VERSION
    news = False  # whether a waiting machine is being told about a change

    def log_message(self, fmt, *args):
        if not self.path.startswith(("/api/v1/health", "/api/v1/wait", "/api/v1/overview", "/api/v1/replica", "/api/v1/servers/hello")):
            print("%s %s" % (self.address_string(), fmt % args), flush=True)

    def send(self, code, body=b"", ctype="application/json", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in headers.items() if isinstance(headers, dict) else headers or ():
            self.send_header(k, v)
        self.talk("down", sum(map(len, self._headers_buffer)) + (len(body) if self.command != "HEAD" else 0), code)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def machine(self):
        """The machine behind this request, or None for a browser (only the sync app sends the bearer header)."""
        if not is_token(self.headers.get("Authorization", "").removeprefix("Bearer ")):
            return None
        if self.headers.get("X-Sync-Server"):
            return re.sub(r"[^\w .-]", "", self.headers["X-Sync-Server"], flags=re.A).strip()[:40] or None
        return device_at.get(self.client_address[0])

    def talk(self, way, size, code=0):
        """Reports a small message between a machine and the server. File contents are Transfer's job."""
        try:
            dev = self.machine()
            if not dev:
                return
            path = urllib.parse.urlsplit(self.path).path
            topic = "check" if "/blobs/" in path and self.command == "HEAD" else TOPICS.get(path.rsplit("/", 1)[-1])
            if topic:
                count_bytes(dev, way, size)
                emit("talk", way=way, device=dev, topic=topic, size=size, code=code, news=self.news)
        except Exception as e:
            print("live feed:", e, flush=True)

    def live(self):
        with feed_cond:
            if feed_state["viewers"] >= MAX_VIEWERS:
                full = True
            else:
                full = False
                feed_state["viewers"] += 1
                last, now_moving = feed_state["seq"], list(moving.values())
        if full:
            return self.send(503, {"error": "too many live viewers"})
        self.close_connection = True
        try:
            self.connection.settimeout(20)  # a viewer that stops reading is dropped
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(("retry: 2000\ndata: " + json.dumps({"kind": "hello", "moving": now_moving}) + "\n\n").encode())
            while True:
                with feed_cond:
                    if feed_state["seq"] == last:
                        feed_cond.wait(10)
                    news = []
                    for e in reversed(feed):
                        if e["seq"] <= last:
                            break
                        news.append(e)
                    news.reverse()
                    last = feed_state["seq"]
                self.wfile.write("".join("data: " + json.dumps(e) + "\n\n" for e in news).encode() or b": still here\n\n")
        except OSError:
            pass  # the viewer left
        finally:
            with feed_cond:
                feed_state["viewers"] -= 1

    def send_file(self, p, name=None, ctype="application/octet-stream", sha=None):
        size = os.path.getsize(p)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        if name:
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(name))
        if self.command == "HEAD":
            self.talk("down", sum(map(len, self._headers_buffer)), 200)
        self.end_headers()
        if self.command == "GET":
            dev = self.machine() if sha else None
            tr = Transfer("down", dev, sha, size) if dev else None
            ok = False
            try:
                with open(p, "rb") as f:
                    while b := f.read(1 << 20):
                        self.wfile.write(b)
                        if tr:
                            tr.moved(len(b))
                ok = True
            finally:
                if tr:
                    tr.end(ok)

    def authed(self, qs):
        if is_token(self.headers.get("Authorization", "").removeprefix("Bearer ")):
            return True
        c = SimpleCookie(self.headers.get("Cookie", ""))
        if any(k in c and is_token(c[k].value) for k in ("relaygrid", "gta6sync")):  # the second is from before 3.0
            return True
        return is_token(qs.get("token", [""])[0])

    def secure(self):  # behind a reverse proxy with HTTPS the cookie never travels over plain HTTP
        return "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""

    def body_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 <= n <= 1 << 20:
            self.close_connection = True  # not read
            raise ValueError("body too large")
        return json.loads(self.rfile.read(n) or b"{}")

    def route(self):
        u = urllib.parse.urlsplit(self.path)
        self.news = False
        self.talk("up", len(self.raw_requestline) + len(str(self.headers)) + int(self.headers.get("Content-Length") or 0)
                  if (self.headers.get("Content-Length") or "0").isdigit() else 0)
        t = self.headers.get("X-Sync-Term", "")
        if t.isdigit() and len(t) < 12 and is_token(self.headers.get("Authorization", "").removeprefix("Bearer ")):
            mirror.heard = max(mirror.heard, int(t))
            if mirror.role == "primary" and int(t) > mirror.term:
                mirror.step_down("a PC has already used a server that took over")
        return u.path, urllib.parse.parse_qs(u.query)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path, qs = self.route()
        if path == "/api/v1/health":
            return self.send(200, mirror.health())
        if path in ("/", "/index.html", "/login"):
            # The dashboard shows its own login form when the API answers 401.
            hdr = {}
            if "token" in qs and is_token(qs["token"][0]):
                hdr = {"Set-Cookie": f"relaygrid={TOKEN}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict" + self.secure(),
                       "Location": "/"}
                return self.send(302, "", "text/plain", hdr)
            with open(os.path.join(HERE, "dashboard.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if not self.authed(qs):
            return self.send(401, {"error": "unauthorized"})

        m = re.match(r"^/api/v1/spaces/([^/]+)/manifest$", path)
        if m and mirror.role != "primary":
            return self.send(NOT_IN_CHARGE, READ_ONLY)  # PCs sync only with the server in charge
        if m:
            since = int(qs.get("since", ["0"])[0])
            rows = q("SELECT path, sha, size, mtime, deleted, rev, device FROM files WHERE space=? AND rev>?", (m.group(1), since))
            files = [dict(path=r[0], sha=r[1], size=r[2], mtime=r[3], deleted=bool(r[4]), rev=r[5], device=r[6]) for r in rows]
            return self.send(200, {"rev": current_rev(), "files": files, "term": mirror.term, "terms": mirror.terms, "cluster": mirror.cluster(),
                                   "need": list(mirror.lacking)})

        m = re.match(r"^/api/v1/blobs/([0-9a-f]{64})$", path)
        if m:
            p = blob_path(m.group(1))
            if "check" in qs:  # somebody got it damaged
                mirror.examine(m.group(1))
            if not os.path.exists(p):
                mirror.miss(m.group(1))
                return self.send(404, {"error": "no such blob"})
            name = qs.get("name", [None])[0]
            return self.send_file(p, os.path.basename(name) if name else None, sha=m.group(1))

        if path == "/api/v1/replica":
            return self.send(200, replica(int(qs.get("since", ["0"])[0]), max(1, min(int(qs.get("limit", ["200"])[0]), 1000))))
        if path == "/api/v1/replica/digest":
            return self.send(200, digest())
        if path == "/api/v1/replica/files":
            with dblock:
                rows = db.execute(f"SELECT {FILE_COLS} FROM files").fetchall()
                rev = db.execute("SELECT v FROM meta WHERE k='rev'").fetchone()
            return self.send(200, {"rev": int(rev[0]) if rev else 0, "rows": rows})

        if path == "/api/v1/live":
            return self.live()
        if path == "/api/v1/wait":
            if mirror.role != "primary" and self.machine() and not self.headers.get("X-Sync-Server"):
                time.sleep(5)  # older sync apps ask again at once
                return self.send(NOT_IN_CHARGE, READ_ONLY)
            since = int(qs.get("since", ["0"])[0])
            # asleep=0 or 1: who asks can sleep, and does or doesn't. The answer comes when the grid changes to the other.
            state = {"0": False, "1": True}.get(qs.get("asleep", [""])[0])
            server = bool(self.headers.get("X-Sync-Server"))
            name = (self.machine() if server else qs.get("device", [""])[0][:64]) or ""
            if name and state is not None:
                mirror.waits[name] = time.time()
            deep = state is True and mirror.sleeps(name)
            end = time.time() + min(float(qs.get("timeout", ["25"])[0]), HOLD if deep else 55)
            if deep:
                keep_alive(self.connection)
                with held_lock:
                    held[id(self)] = (server, name, self.connection)
            try:
                with changed:
                    while current_rev() <= since and time.time() < end and state in (None, mirror.sleeps(name)):
                        changed.wait(max(0.1, end - time.time()))
            finally:
                if deep:
                    with held_lock:
                        held.pop(id(self), None)
            self.news = current_rev() > since
            return self.send(200, {"rev": current_rev(), "lock": lock_info(), "need": len(mirror.lacking), "sleep": mirror.sleeps(name) if state is not None else mirror.asleep})

        if path == "/api/v1/lock":
            return self.send(200, lock_info())
        if path == "/api/v1/overview":
            return self.send(200, overview())
        if path == "/api/v1/layout":
            return self.send(200, {"groups": [{k: v if k != "folders" else [{a: b for a, b in f.items() if a != "_re"} for f in v] for k, v in g.items() if k[0] != "_"} for g in groups()]})
        if path == "/api/v1/browse":
            r = browse(qs.get("launcher", [""])[0], qs.get("folder", [""])[0])
            return self.send(404, {"error": "no such launcher"}) if r is None else self.send(200, r)

        m = re.match(r"^/api/v1/spaces/([^/]+)/history$", path)
        if m:
            rows = q("SELECT sha, size, mtime, deleted, rev, device, updated FROM history WHERE space=? AND path=? ORDER BY rev DESC",
                     (m.group(1), qs.get("path", [""])[0]))
            return self.send(200, [dict(sha=r[0], size=r[1], mtime=r[2], deleted=bool(r[3]), rev=r[4], device=r[5],
                                        updated=r[6], available=bool(r[0]) and os.path.exists(blob_path(r[0]))) for r in rows])

        if path == "/api/v1/export.zip":
            return self.export_zip(qs.get("launcher", [""])[0], qs.get("folder", [""])[0], qs.get("space", [""])[0])
        return self.send(404, {"error": "not found"})

    def do_PUT(self):
        path, qs = self.route()
        if not self.authed(qs):
            return self.send(401, {"error": "unauthorized"})
        if mirror.role != "primary":
            self.close_connection = True  # the upload is not read
            return self.send(NOT_IN_CHARGE, READ_ONLY)
        m = re.match(r"^/api/v1/blobs/([0-9a-f]{64})$", path)
        mirror.touch()
        if not m:
            return self.send(404, {"error": "not found"})
        sha = m.group(1)
        n = int(self.headers.get("Content-Length", "-1"))
        if n < 0:
            return self.send(411, {"error": "Content-Length required"})
        dest = blob_path(sha)
        tmp = os.path.join(DATA, "tmp", uuid.uuid4().hex)
        h = hashlib.sha256()
        left = n
        dev = self.machine()
        tr = Transfer("up", dev, sha, n) if dev else None
        ok = False
        try:
            with open(tmp, "wb") as f:
                while left > 0:
                    b = self.rfile.read(min(left, 1 << 20))
                    if not b:
                        break
                    h.update(b)
                    f.write(b)
                    left -= len(b)
                    if tr:
                        tr.moved(len(b))
                f.flush()
                os.fsync(f.fileno())
            ok = left == 0 and h.hexdigest() == sha
        finally:
            if tr:
                tr.end(ok)
        if not ok:
            os.remove(tmp)
            return self.send(400, {"error": "hash mismatch or short upload"})
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        os.chmod(tmp, 0o444)
        os.replace(tmp, dest)
        if sha in mirror.lacking:
            mirror.regained(sha)
        return self.send(200, {"ok": True})

    def do_POST(self):
        try:
            self.post()
        except NotInCharge:  # stepped down while this was on its way
            self.send(NOT_IN_CHARGE, READ_ONLY)

    def post(self):
        path, qs = self.route()
        if path == "/api/v1/login":
            try:
                body = self.body_json()
            except ValueError:
                body = {}
            if isinstance(body, dict) and is_token(body.get("token")):
                return self.send(200, {"ok": True}, headers={
                    "Set-Cookie": f"relaygrid={TOKEN}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict" + self.secure()})
            time.sleep(1)
            return self.send(401, {"error": "wrong token"})
        if path == "/api/v1/logout":
            return self.send(200, {"ok": True}, headers=[("Set-Cookie", k + "=; Path=/; Max-Age=0") for k in ("relaygrid", "gta6sync")])
        if not self.authed(qs):
            self.close_connection = True  # the body is not read
            return self.send(401, {"error": "unauthorized"})
        try:
            body = self.body_json()
        except ValueError:
            return self.send(400, {"error": "bad json"})
        if not isinstance(body, dict):
            return self.send(400, {"error": "bad json"})
        if path == "/api/v1/servers/promote":  # someone pressed "Put in charge"
            try:
                mirror.take_charge(bool(body.get("force")))
            except Exception as e:
                return self.send(409, {"error": str(e)[:200]})
            return self.send(200, {"ok": True, "term": mirror.term})
        if path == "/api/v1/servers/stepdown":
            if not self.headers.get("X-Sync-Server") or mirror.role != "primary":
                return self.send(NOT_IN_CHARGE, READ_ONLY)
            lock = lock_share()
            mirror.step_down(f"{self.machine()} is taking over")
            return self.send(200, {"ok": True, "rev": current_rev(), "term": mirror.term, "lock": lock})
        if path == "/api/v1/servers/hello":  # every server listens, in charge or not
            name = self.machine()
            if not name or not self.headers.get("X-Sync-Server"):
                return self.send(400, {"error": "which server is this?"})
            if name != NAME:
                mirror.take_news(name, body)
            return self.send(200, dict(self_report(), **news()))
        if mirror.role != "primary":
            if path == "/api/v1/devices/heartbeat" and body.get("device"):
                mirror.witness = time.time()  # this PC could not reach the primary either
                mirror.hang_up()
            return self.send(NOT_IN_CHARGE, READ_ONLY)

        m = re.match(r"^/api/v1/spaces/([^/]+)/(commit|restore)$", path)
        if m:
            space, op = m.group(1), m.group(2)
            if not SPACE_RE.match(space):
                return self.send(400, {"error": "bad space"})
            try:
                p = norm_path(body["path"])
            except (KeyError, ValueError):
                return self.send(400, {"error": "bad path"})
            if op == "restore":
                # Make an old version the current one again; the machines pick it up like any change.
                sha = body.get("sha", "")
                old = q("SELECT size, mtime FROM history WHERE space=? AND path=? AND sha=? ORDER BY rev DESC LIMIT 1", (space, p, sha))
                if not old or not os.path.exists(blob_path(sha)):
                    return self.send(404, {"error": "that version is no longer stored"})
                cur = q("SELECT sha, deleted FROM files WHERE space=? AND path=?", (space, p))
                base = "" if not cur or cur[0][1] else cur[0][0]
                ok, row = commit(space, p, sha, old[0][0], int(time.time() * 1000), False, base, "Dashboard (restore)")
                return self.send(200 if ok else 409, {"ok": ok, "rev": row[4] if ok and row else None})
            deleted = bool(body.get("deleted"))
            sha = body.get("sha", "")
            if not deleted and (not SHA_RE.match(sha or "") or not os.path.exists(blob_path(sha))):
                return self.send(400, {"error": "upload the blob first"})
            ok, row = commit(space, p, sha, int(body.get("size", 0)), int(body.get("mtime", 0)), deleted,
                             body.get("base", ""), str(body.get("device", "?"))[:64])
            if not ok:
                cur = None if row is None else dict(sha=row[0], size=row[1], mtime=row[2], deleted=bool(row[3]), rev=row[4], device=row[5])
                return self.send(409, {"error": "conflict", "current": cur})
            return self.send(200, {"ok": True, "rev": row[4] if row else current_rev()})

        if path == "/api/v1/lock":
            dev = str(body.get("device", ""))[:64]
            action = body.get("action", "acquire")
            now = time.time()
            if action != "release":
                mirror.touch()
            with dblock:
                held = lock_state["device"] and now - lock_state["seen"] < LOCK_TTL
                if action == "release":
                    if lock_state["device"] == dev:
                        lock_state.update(device=None, app=None, since=0.0, seen=0.0)
                    res = (200, lock_info_unlocked())
                elif not held or lock_state["device"] == dev or body.get("force"):
                    if lock_state["device"] != dev or not held:
                        lock_state["since"] = now
                    lock_state.update(device=dev, app=str(body.get("app") or "")[:60] or None, seen=now)
                    res = (200, lock_info_unlocked())
                else:
                    res = (423, lock_info_unlocked())
            with changed:
                changed.notify_all()
            emit("lock", held=res[1]["held"], device=res[1]["device"], app=res[1]["app"])
            return self.send(*res)

        if path == "/api/v1/sleep":  # "Sleep now" in an app
            why = mirror.sleep_now(str(body.get("device") or "Somebody")[:64])
            return self.send(409, {"error": why}) if why else self.send(200, {"ok": True, "asleep": mirror.asleep})
        if path == "/api/v1/devices/heartbeat":
            name = str(body.get("device", "?"))[:64]
            q("INSERT OR REPLACE INTO devices VALUES(?,?,?,?,?)",
              (name, str(body.get("version", ""))[:32], str(body.get("status", ""))[:500], time.time(), self.client_address[0]))
            device_at[self.client_address[0]] = name
            return self.send(200, {"ok": True, "rev": current_rev(), "servers": mirror.all_urls()})
        return self.send(404, {"error": "not found"})

    def export_zip(self, launcher_id, folder_id, space):
        if space:
            rows = [(space, p, s) for p, s in q("SELECT path, sha FROM files WHERE space=? AND deleted=0", (space,))]
            label = space
        else:
            files = browse(launcher_id, folder_id)
            if files is None:
                return self.send(404, {"error": "no such launcher"})
            rows = [(f["space"], f["path"], f["sha"]) for f in files]
            label = launcher_id + ("-" + folder_id if folder_id else "")
        tmp = os.path.join(DATA, "tmp", "export-" + uuid.uuid4().hex)
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
                for sp, p, sha in rows:
                    bp = blob_path(sha)
                    if os.path.exists(bp):
                        z.write(bp, (sp + "/" + p) if not space else p)
            return self.send_file(tmp, f"relaygrid-{label}-{time.strftime('%Y%m%d-%H%M%S')}.zip", "application/zip")
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


if __name__ == "__main__":
    library_rebuild()
    threading.Thread(target=housekeeping, daemon=True).start()
    mirror.start()
    srv = Server(("0.0.0.0", PORT), Handler)
    updates.start()
    srv.daemon_threads = True
    print(f"RelayGrid server {VERSION} on :{PORT}, data in {DATA}", flush=True)
    srv.serve_forever(3600)  # how often it looks whether to stop, which it never does; requests are answered at once
