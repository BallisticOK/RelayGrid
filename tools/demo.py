#!/usr/bin/env python3
"""A practice grid: two servers, two pretend machines, made-up files and constant traffic.

    python tools/demo.py        then open  http://127.0.0.1:8795/?token=demo

Nothing real is touched; everything is in a temporary folder that is removed at the end. The dashboard is
read from server/dashboard.html at every refresh, so this is also the way to work on it.

    --quiet   no traffic          --no-layout   how it looks without a layout.json
    --empty   no files at all     --port N      the servers use N, N+1 and so on
    --servers N   2 to 5 servers instead of two
"""
import argparse, hashlib, http.client, json, os, random, shutil, subprocess, sys, tempfile, threading, time

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
for f in ("quiet", "empty", "no-layout"):
    p.add_argument("--" + f, action="store_true")
p.add_argument("--port", type=int, default=8795)
p.add_argument("--servers", type=int, default=2, choices=range(2, 6))
p.add_argument("--second", help=argparse.SUPPRESS)  # used by this script itself: the folder of a further server
p.add_argument("--number", type=int, default=1, help=argparse.SUPPRESS)  # and which one it is
a = p.parse_args()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN, NAMES = "demo", ("Atlas", "Nova", "Luna", "Vega", "Orion")[:a.servers]
me = a.number if a.second else 0
tmp = tempfile.TemporaryDirectory(prefix="relaygrid-demo-", ignore_cleanup_errors=True)
data = a.second or tmp.name
if not a.no_layout:
    shutil.copy(os.path.join(ROOT, "examples", "layouts", "home.json"), os.path.join(data, "layout.json"))
os.environ.update(RELAYGRID_DATA=data, RELAYGRID_TOKEN=TOKEN, RELAYGRID_PORT=str(a.port + me), RELAYGRID_NAME=NAMES[me],
                  RELAYGRID_URLS=f"http://127.0.0.1:{a.port + me}", RELAYGRID_PEERS=",".join(f"{n}=http://127.0.0.1:{a.port + i}" for i, n in enumerate(NAMES) if i != me),
                  RELAYGRID_PRIMARY=f"http://127.0.0.1:{a.port}" if me else "")
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.dont_write_bytecode = True
import app  # noqa: E402

app.host_report = lambda: {"load": (1.9 if me else 1.1) + random.random() * .6, "cpus": 8 if me else 4, "mem_total": (24 if me else 8) << 30,
                           "mem_free": int((11 if me else 3.4) * (1 << 30) * random.uniform(.98, 1.02))}
app.Handler.log_message = lambda *x: None
app.library_rebuild()
app.mirror.start()
srv = app.Server(("127.0.0.1", app.PORT), app.Handler)
srv.daemon_threads, srv.handle_error = True, lambda *x: None
if me:
    threading.Thread(target=lambda: (sys.stdin.read(), os._exit(0)), daemon=True).start()  # ends with the first one
    srv.serve_forever()
threading.Thread(target=srv.serve_forever, daemon=True).start()
with tempfile.TemporaryDirectory(prefix="relaygrid-demo-", ignore_cleanup_errors=True) as other:
    others = []
    for i in range(1, a.servers):
        folder = os.path.join(other, str(i))
        os.mkdir(folder)
        others.append(subprocess.Popen([sys.executable, __file__, "--second", folder, "--number", str(i), "--servers", str(a.servers), "--port", str(a.port)]
                                       + ["--no-layout"] * a.no_layout, stdin=subprocess.PIPE))
    # Each machine has its own loopback address, because the server tells machines apart by address.
    IP = {"Desktop": "127.0.0.1" if sys.platform == "darwin" else "127.0.0.2", "Laptop": "127.0.0.1" if sys.platform == "darwin" else "127.0.0.3"}
    current, blob = {}, {}

    def req(dev, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", a.port, timeout=60, source_address=(IP[dev], 0))
        c.request(method, path, json.dumps(body) if isinstance(body, dict) else body, {"Authorization": "Bearer " + TOKEN})
        r = c.getresponse()
        d = r.read()
        c.close()
        return r.status, d

    def commit(dev, space, path, sha="", size=0):
        req(dev, "POST", f"/api/v1/spaces/{space}/commit", dict(path=path, sha=sha, size=size, mtime=int(time.time() * 1000),
                                                                base=current.get((space, path), ""), device=dev, deleted=not sha))
        current[space, path] = sha

    def up(dev, space, path, size):
        d = os.urandom(int(size))
        sha = hashlib.sha256(d).hexdigest()
        req(dev, "HEAD", "/api/v1/blobs/" + sha)
        req(dev, "PUT", "/api/v1/blobs/" + sha, d)
        commit(dev, space, path, sha, len(d))
        return sha

    FILES = [("game", x) for x in ("settings/video.ini", "settings/keys.ini", "mods/better-sky/sky.pak", "mods/minimap/map.lua", "mods/radio/songs.json", "screens/city.png", "launcher.json")] + \
            [("documents", x) for x in ("Budget 2026.xlsx", "Letters/landlord.docx", "Recipes/ramen.md", "notes.md")] + \
            [("photos", x) for x in ("2025/Beach/IMG_0412.jpg", "2025/Beach/IMG_0413.jpg", "2026/Snow/IMG_1190.jpg")] + \
            [("projects", x) for x in ("website/index.html", "website/style.css", "robot/main.py", "robot/wiring.svg")]

    def beat(dev):
        req(dev, "POST", "/api/v1/devices/heartbeat", dict(device=dev, version=app.VERSION, status="in sync · " + time.strftime("%H:%M:%S")))

    def fill():
        random.seed(4)
        [beat(d) for d in IP]
        for i, (s, f) in enumerate(FILES):
            up(list(IP)[i % 2], s, f, 10 ** random.uniform(2.6, 6))
        for i in range(60):
            s, f = random.choice([("game", "mods/pack{}/part{}.pak"), ("photos", "2024/Trip {}/IMG_{}.jpg"), ("documents", "Archive {}/file {}.pdf"), ("projects", "robot/lib{}/mod{}.py")])
            up(random.choice(list(IP)), s, f.format(i % 7, i), random.randint(300, 200000))
        for v in range(1, 6):
            up("Desktop", "game", f"saves/slot1/save{v}.dat", random.randint(9000, 60000))

    def talk(dev):  # what a real client says all the time
        while True:
            try:
                req(dev, "GET", f"/api/v1/wait?since={app.current_rev()}&timeout=12")
                [req(dev, "GET", f"/api/v1/spaces/{s}/manifest?since=0") for s in ("game", "documents")]
                beat(dev)
                time.sleep(random.uniform(1, 4))
            except OSError:
                time.sleep(1)

    def work():
        n = 5
        while True:
            time.sleep(random.uniform(1, 3.5))
            dev = random.choice(list(IP))
            away = next(x for x in IP if x != dev)
            try:
                k = random.random()
                if k < .4:  # the game saves
                    n += 1
                    got = [up(dev, "game", f"saves/slot1/save{n}.dat", random.randint(9000, 60000))]
                    commit(dev, "game", f"saves/slot1/save{n - 5}.dat")
                elif k < .9:
                    got = [up(dev, *random.choice(FILES), 10 ** random.uniform(2.6, 6.2))]
                else:
                    got = [up(dev, "photos", f"2026/Party/IMG_{2000 + i}.jpg", random.randint(9000, 90000)) for i in range(15)]
                [req(away, "GET", "/api/v1/blobs/" + s) for s in got]
            except OSError:
                time.sleep(1)

    def use():  # now and then somebody plays for half a minute
        while True:
            time.sleep(40)
            dev, end = random.choice(list(IP)), time.time() + 30
            while time.time() < end:
                req(dev, "POST", "/api/v1/lock", dict(device=dev, app="My Game"))
                time.sleep(5)
            req(dev, "POST", "/api/v1/lock", dict(device=dev, action="release"))

    try:
        if not a.empty:
            fill()
            app._stats["t"] = 0  # count again
            if not a.quiet:
                for f, x in [(work, ()), (use, ())] + [(talk, (d,)) for d in IP]:
                    threading.Thread(target=f, args=x, daemon=True).start()
        print(f"Demo ready: http://127.0.0.1:{a.port}/?token={TOKEN}   (Ctrl+C stops it)", flush=True)
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        [x.terminate() for x in others]
