"""Publishes the version in server/app.py as a GitHub release. Servers with RELAYGRID_UPDATE=github install it by themselves.

    python tools/release.py

Needs the GitHub command line (gh). The commit must be pushed, and its tests must have passed.
"""
import hashlib, json, os, re, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(*a, **k):
    return subprocess.run(a, cwd=ROOT, check=True, capture_output=True, **k).stdout


def main():
    if run("git", "status", "--porcelain").strip():
        return "there are changes that are not committed"
    run("git", "fetch", "-q", "origin", "main")
    head = run("git", "rev-parse", "HEAD").decode().strip()
    if head != run("git", "rev-parse", "origin/main").decode().strip():
        return "push first"
    runs = json.loads(run("gh", "run", "list", "--commit", head, "--json", "conclusion,name"))
    if not runs or any(r["conclusion"] != "success" for r in runs):
        return "the tests of this commit have not passed (yet)"
    # exactly what is committed, whatever git does to line endings here
    files = {n: run("git", "show", "HEAD:server/" + n) for n in ("app.py", "dashboard.html")}
    version = re.search(rb'^VERSION = "(\d+\.\d+\.\d+)"', files["app.py"], re.M)[1].decode()
    log = run("git", "show", "HEAD:CHANGELOG.md").decode()
    notes = re.search(rf"^## {re.escape(version)}\b.*?\n(.*?)(?=^## |\Z)", log, re.M | re.S)
    if not notes:
        return f"CHANGELOG.md has nothing about {version}"
    files["server.json"] = json.dumps({"version": version, "files": {n: hashlib.sha256(b).hexdigest() for n, b in files.items()}}, indent=1).encode()
    with tempfile.TemporaryDirectory() as d:
        paths = []
        for n, b in files.items():
            paths.append(os.path.join(d, n))
            with open(paths[-1], "wb") as f:
                f.write(b)
        exe = os.path.join(ROOT, "clients", "windows", "RelayGrid.exe")
        if "--exe" in sys.argv and os.path.exists(exe):
            paths.append(exe)
        print(run("gh", "release", "create", "v" + version, *paths, "--target", head, "--title", "RelayGrid " + version, "--notes", notes[1].strip()).decode())


if __name__ == "__main__":
    sys.exit(main())
