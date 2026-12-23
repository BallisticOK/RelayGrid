# Clients

Both clients follow the same rules and share one settings format. Use either on any machine.

| | Windows app | Python client |
|---|---|---|
| Runs on | Windows 10 and 11 | Linux, Windows, macOS (not tested); Python 3.11+ |
| Looks like | an icon next to the clock | a command |
| Notices local changes | at once | within about 3 seconds |
| Notices changes elsewhere | at once | at once |

## Windows app

Open `RelayGrid.exe` once for the setup window. It copies itself to `%LOCALAPPDATA%\RelayGrid\bin` and starts at logon.

Right-click the icon for **Sync now**, **Sleep now** (all machines and servers go [quiet](servers.md#sleep) until something changes), **Open dashboard**, **Edit settings**, **Open log** and **Open conflicts folder**.

### Commands

```bat
RelayGrid.exe --install --servers http://192.168.1.10:8790 --token TOKEN --device Desktop --space saves="D:\Saves"
RelayGrid.exe --install --profile my-game.json     add a profile to the existing settings
RelayGrid.exe --once                               one full sync
RelayGrid.exe --lock acquire --app "My Game"       mark the grid as in use here
RelayGrid.exe --lock release
RelayGrid.exe --sleep                              let the whole grid sleep; 4 when it can't now
RelayGrid.exe --uninstall                          stop, and don't start with Windows; files stay
```

`--install` can be repeated to update the app or change settings.

| Exit code | Meaning |
|---|---|
| 0 | done |
| 1 | error, see `relaygrid.log` |
| 2 | no server can be reached |
| 3 | `--lock acquire`: another machine is using it; its name is on the output |

It is a windowed program, so from a command prompt use `start /wait` to wait for it.

### Build it yourself

Run `clients\windows\build.cmd`. It uses the C# compiler that is part of Windows, so there is nothing to install.

## Updates

Set `update` in `config.json`, or in a profile, to the path of a `RelayGrid.exe` inside a synced folder. Put a newer version there
on one machine, and every machine updates itself once the file has arrived. It waits while a watched program runs, and tries the
new version first. If the new Windows app doesn't stay up, the old one comes back by itself. Your settings are kept.

Anyone who can change that file can run programs on your machines, so only use a folder that you alone write to.
The Python client does the same with a `relaygrid.py`, and takes the `dashboard.py` beside it along.

## Python client

```sh
python3 relaygrid.py setup --servers URL --token TOKEN --device Server --space photos=/srv/photos
python3 relaygrid.py setup --space notes=~/notes      # add another folder later
python3 relaygrid.py run                              # keep syncing
python3 relaygrid.py sync                             # once
python3 relaygrid.py status
python3 relaygrid.py dashboard                        # link to the dashboard on this machine
python3 relaygrid.py lock acquire --app "My Game"
```

The exit codes are the same. To start it at logon on Linux, use [relaygrid.service](../examples/relaygrid.service).

File permissions, owners and symbolic links are not synced. An existing file keeps its permissions when it is replaced.
macOS and Linux file names that Windows doesn't allow (such as `a:b`) can't be synced.

## Starting a game or program with sync around it

A launcher script gives the best protection, because it syncs before the program starts:

```bat
@echo off
set RG="%LOCALAPPDATA%\RelayGrid\bin\RelayGrid.exe"
start /wait "" %RG% --once
start /wait "" %RG% --lock acquire --app "My Game"
if errorlevel 3 echo Another machine is playing. & pause & exit /b
start /wait "" "D:\Games\My Game\mygame.exe"
start /wait "" %RG% --once
start /wait "" %RG% --lock release
```

[GTA6Direct.cs](../integrations/gta6/launcher/GTA6Direct.cs) is a finished launcher with messages for each case.
