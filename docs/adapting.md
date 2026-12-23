# Adapting RelayGrid

Nothing in the server or the clients knows about a particular game or program. You describe yours in up to three small files.

| File | Where | What for |
|---|---|---|
| **Profile** | each machine | which folders, what to skip, which programs to watch |
| **Layout** | each server | names and icons on the dashboard (optional) |
| **Launcher** | each machine | sync before and after a program (optional) |

## 1. Find the files

For a game, look in `Documents\My Games`, `Saved Games`, `%APPDATA%`, `%LOCALAPPDATA%` and the game's own folder. The
[PCGamingWiki](https://www.pcgamingwiki.com) lists the places for most games. Then decide:

- **Sync:** saves, settings you want everywhere, mods.
- **Skip:** caches, shader caches, logs, crash dumps, and settings that belong to one computer, such as the resolution.

Use a separate space when folders are in different places, or need different history. One space per game is a good start.

> [!WARNING]
> If the game has its own cloud saves, turn one of the two off. Two sync systems on one folder undo each other's work.

## 2. Write a profile

`my-game.json`:

```json
{
  "spaces": {
    "my-game-saves": { "path": "%USERPROFILE%\\Saved Games\\My Game", "ignore": ["/logs/"] },
    "my-game-mods": { "path": "<GAME>\\mods", "ignore": ["cache/"] }
  },
  "apps": [
    { "name": "My Game", "processes": ["mygame"], "spaces": ["my-game-saves", "my-game-mods"] }
  ]
}
```

To find the process name, open Task Manager > **Details** while the game runs, and leave out `.exe`. Some games start
through a launcher; list both.

```bat
RelayGrid.exe --install --servers http://192.168.1.10:8790 --token TOKEN --profile my-game.json --game "D:\Games\My Game"
```

On Linux and macOS, put the same `spaces` and `apps` in `config.json`.

## 3. Test it safely

1. Copy the save folder somewhere else first.
2. Set up the machine with the good saves. Check **Files** on the dashboard.
3. Set up the second machine and compare.
4. Change something on one, and check it arrives. Start the game on the second machine, change a file on the first, and check
   that it waits until the game closes.

## 4. Optional extras

- **Dashboard:** write a [layout](layouts.md).
- **Launcher:** see [the example script](clients.md#starting-a-game-or-program-with-sync-around-it).
- **Status inside your program:** `GET /api/v1/overview` has everything. A page that only reads can't break a sync.
  The [GTA VI pause menu page](../integrations/gta6/pause-mod/relaygrid-pause.cpp) does this in C++ with nothing but WinHTTP.
- **Another client**, for a console, a phone or a NAS: follow the [sync protocol](protocol.md).

## Not only games

| For | Space | Useful rules |
|---|---|---|
| Documents | a folder in Documents | `~$*` (open Office files) |
| Code | a projects folder | `node_modules/`, `.venv/`, `/build/`. Use Git for real version control; don't sync a `.git` folder that is used on two machines at once. |
| Photos | a camera folder | none; set `retention_days` low, because photos rarely change |
| Dotfiles, app settings | the app's settings folder | whatever is specific to one machine |
| Server configs | `/etc/myapp` | run the client on the server too |

**Not suitable:** live databases, virtual machine disks and other files that are always open. Whole files are sent, so a
large file that changes constantly is sent again every time.

## Share it

Integrations are welcome in [integrations/](../integrations). Include a profile, a layout and a README, and no tokens,
addresses or files that belong to the game.
