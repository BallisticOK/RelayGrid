# Configuration

- [Server settings](#server-settings)
- [Client settings](#client-settings)
- [Ignore rules](#ignore-rules)
- [Watched programs](#watched-programs)
- [Profiles](#profiles)

## Server settings

Environment variables. Only the token is required.

| Variable | Default | Meaning |
|---|---|---|
| `RELAYGRID_TOKEN` | none | The shared secret. The same on every server and machine. |
| `RELAYGRID_NAME` | `Sync server` | Name on the dashboard. Give every server its own. Letters, digits, spaces, `.`, `-`, `_`. |
| `RELAYGRID_DATA` | `/data` | Where files, history and settings are stored. |
| `RELAYGRID_PORT` | `8790` | Port to listen on. |
| `RELAYGRID_RETENTION_DAYS` | `30` | How long old versions are kept, for spaces that the layout doesn't mention. The newest 5 old versions of a file are always kept. |
| `RELAYGRID_LOCK_TTL` | `180` | Seconds after which "in use" ends if the machine stops confirming it. |
| `RELAYGRID_URLS` | none | Addresses where this server can be reached, separated by commas. Machines and browsers learn them. |
| `RELAYGRID_PEERS` | none | The **other** servers: `Nova=http://a:8790\|http://b:8790,Luna=http://c:8790`. `\|` separates several addresses of one server. |
| `RELAYGRID_PRIMARY` | none | Set on a new extra server: start as a copy. Only matters the very first time; after that the role is remembered in the data folder. |
| `RELAYGRID_TAKEOVER` | `60` | Seconds without the server in charge before a copy may take over. |
| `RELAYGRID_MAIN` | off | `1` on the server that should be in charge whenever it can. After an outage it fetches everything it missed, compares its files, and takes charge again by itself. Set it on one server only. |
| `RELAYGRID_RETURN_AFTER` | `20` | Seconds the main server has to be in sync before it takes charge again. Doubles with every return within an hour, up to 15 minutes. |
| `RELAYGRID_SLEEP_AFTER` | `600` | Seconds without any change until the whole grid [sleeps](servers.md#sleep). At most 120 when no machine is on. `0`: never. |
| `RELAYGRID_SLEEP_PACE` | `3` | Seconds for each step while the grid falls asleep, one machine after the other. |
| `RELAYGRID_UPDATE` | | `github`: the server [installs new releases by itself](servers.md#updating). Or the https address of a folder with `server.json`, `app.py` and `dashboard.html`. |
| `RELAYGRID_UPDATE_EVERY` | `21600` | Seconds between two looks for a new release. |
| `RELAYGRID_GREET_EVERY` | `15` | Seconds between two rounds of news among the servers. One that is silent for three rounds is shown as offline. |

The old `GTA6SYNC_...` names from before version 3.0 still work.

### The data folder

| Path | What it is |
|---|---|
| `blobs/` | Every stored file version, named by its SHA-256 |
| `manifest.db` | SQLite: which version each path has now, all history, machines, the server's role |
| `library/` | The current files with normal names, to browse on the server. Read-only hard links; they use no extra space. |
| `rescued/` | Versions only this server had when another one took over and had newer ones |
| `layout.json` | Optional, yours: see [layouts](layouts.md) |

To back up a server, stop it and copy the whole folder.

## Client settings

| Client | File |
|---|---|
| Windows | `%LOCALAPPDATA%\RelayGrid\config.json` (tray icon > **Edit settings**) |
| Linux, macOS | `~/.config/relaygrid/config.json` |

Set `RELAYGRID_HOME` to use another folder, for example to run two separate set-ups. Restart the client after editing.

```json
{
  "device": "Desktop",
  "servers": ["http://192.168.1.10:8790", "http://100.64.0.10:8790"],
  "token": "the server's RELAYGRID_TOKEN",
  "spaces": {
    "saves": {
      "path": "%USERPROFILE%\\Saved Games\\My Game",
      "ignore": ["/logs/", "*.dmp"]
    },
    "documents": { "path": "D:\\Shared", "ignore": [] }
  },
  "apps": [
    { "name": "My Game", "processes": ["mygame", "mygame-launcher"], "spaces": ["saves"] }
  ]
}
```

| Key | Meaning |
|---|---|
| `device` | This machine's name. Must be different on every machine. |
| `servers` | All known server addresses, also several for one server (home network, VPN). The client finds the one in charge. More are added by themselves when servers announce them. |
| `dashboard` | Port of the machine's own dashboard, `8791` when left out; `0` turns it off. If the port is taken, one of the next nine is used. |
| `token` | The shared secret. |
| `spaces` | Name → folder. Names use `a-z`, `0-9` and `-`, at most 41 characters. Paths may contain `%VARIABLES%` (Windows) or `~` and `$VARIABLES` (Linux, macOS). |
| `apps` | Optional: [watched programs](#watched-programs). |
| `update` | Optional: path of a `RelayGrid.exe` (Windows app) or `relaygrid.py` (Python client). When that one is newer, the client replaces itself with it. See [updates](clients.md#updates). |

Next to `config.json`:

| Folder | What it is |
|---|---|
| `conflicts/` | The losing version when two machines changed a file |
| `removed/` | Files that were deleted here because another machine deleted them |
| `first-sync-backup/` | What was in a folder when this machine first joined |
| `state/` | What was last synced. Don't edit it. |

RelayGrid never empties the first three. Delete what you no longer need.

## Ignore rules

Files that match are never sent, fetched or deleted. Upper and lower case don't matter.

| Rule | Matches |
|---|---|
| `cache/` | any folder called `cache`, and everything in it |
| `/build/` | only the `build` folder at the top of the space |
| `*.log` | files or folders ending in `.log`, anywhere |
| `notes.txt` | that name, anywhere |
| `data/*/temp/` | `*` is anything except `/`. A rule with a `/` in the middle starts at the top of the space. |
| `data/**/x.bin` | `**` is anything, including `/` |
| `re:^backup-\d+/` | a regular expression on the whole path |

Always ignored: `*.lock`, `*.tmp`, `desktop.ini`, `Thumbs.db`, `.DS_Store` and RelayGrid's own temporary files.
Links to other folders are never followed.

Rules belong to one machine. **Use the same rules on every machine.** Ignoring a file that is already synced
only lets go of it: it stays where it is, on every machine and on the server.

## Watched programs

Some programs, games above all, read files at the start and write them at the end. Replacing a file in between
can break something or be undone. For each entry in `apps`:

- While one of `processes` is running, incoming changes to its `spaces` **wait until it closes**. Without `spaces`, all of them wait.
- Changes the program itself makes are **still sent at once**, unless the entry has `"pause": true`.
- With `"pause": true`, **nothing** in its `spaces` is read, sent or fetched while it runs. Everything is compared and sent when it
  closes. Use it for games: no disk or network use while playing. Until then, new saves are only on that machine, and only the
  last version of each file gets into the history. "Sync now" in the tray menu still syncs at once.
- The other machines see "in use" on the dashboard, and `--lock` tells scripts about it.

Use process names without `.exe`. There is one "in use" mark for the whole grid, not one per program.

## Profiles

A profile is a file with only `spaces` and `apps`, so you can share a set-up without your token:

```bat
RelayGrid.exe --install --profile my-game.json --game "D:\Games\My Game"
```

`<GAME>` in a path is replaced with the value of `--game`; any capitalised word works the same way. `<PROFILE>` is the
folder the profile is in and `<PARENT>` the one above it. A profile only adds things: it never changes a path or a rule
that is already set. Examples are in [examples/profiles](../examples/profiles).
