# AGENTS.md

Instructions for AI coding agents. People: start with [README.md](README.md). `llms.txt` is an index of all documents.

If `private/README.md` exists, read it too: it describes the owner's own installation. It is git-ignored; never commit or publish anything from it.

## What this is

RelayGrid syncs folders between machines through self-hosted servers. Three programs, no dependencies:

| Path | What | Language |
|---|---|---|
| `server/app.py` | server: storage, API, copying, takeover | Python 3.11+, standard library |
| `server/dashboard.html` | dashboard, single file, no build | HTML, CSS, JavaScript |
| `clients/windows/RelayGrid.cs` | tray app | C# 5 (.NET Framework `csc`) |
| `clients/python/relaygrid.py` | command-line client | Python 3.11+, standard library |

## Commands

```sh
python -m unittest discover -s tests -v                                   # all tests, about a minute
python tests/test_relaygrid.py Grid.test_takeover_with_three_servers      # one test
python tools/demo.py --port 8795                                          # demo grid; token "demo"
clients\windows\build.cmd                                                 # builds RelayGrid.exe
```

`tools/demo.py` runs until stopped: start it in the background. It never touches real data.

## Vocabulary

- **space**: a synced folder, by short id. **device**: a machine. **blob**: file content, by SHA-256.
- **rev**: position in the history. **term**: number of a server's period in charge. **cluster**: id of one shared history.
- **primary** / **copy**: the server in charge / the ones that follow. Say "in charge" in anything users read.
- `launcher` in the API and in code means a *group* of the layout. It is an old name, kept for compatibility. Don't rename it.

## Rules

1. **Never lose a file.** Read `docs/protocol.md`, "Rules that prevent loss", before touching sync code. Add a test for each change there.
2. `commit()` in the server is the only way changes get in. Don't write to `files` or `history` elsewhere, except in `Mirror`.
3. `emit()` must never block or raise.
4. Keep the two clients equal in behaviour: ignore rules, conflict rules, terms.
5. No new dependencies. No outside requests from the dashboard.
6. In the dashboard, put every name from outside through `esc()`.
7. C# must compile with the old compiler: no `$""`, no `?.`, no expression bodies, no `out var`.
8. Nothing about one game in `server/` or `clients/`. Use `integrations/`.
9. Never write a real token, address or personal path to the repository.
10. Tests must not start or stop an installed RelayGrid. Set `RELAYGRID_HOME`, and `RELAYGRID_NO_START=1` with `--install`.

## Common tasks

**Set RelayGrid up for a user's game or app.** Follow `docs/adapting.md`. Find the folders, ask the user which machine has the
good files, write a profile, and have them copy the folder before the first sync. That machine must be set up first.

**Add a server setting.** `env("NAME", default)` at the top of `server/app.py`, then the table in `docs/configuration.md`.

**Add an endpoint.** `Handler.do_GET` or `Handler.post`, below the `authed` check. Changes must be refused on a copy (`NOT_IN_CHARGE`). Then `docs/api.md`.

**Change the dashboard.** Run the demo, and check 1600x900 and 412x780. The Live page must fit without scrolling.

**Find out what a running server is doing.** `GET /api/v1/health` needs no token. `GET /api/v1/overview` has the rest.
