# Example: GTA VI

A complete integration, and the reason RelayGrid exists. It keeps saves, settings, mods and the Tequila launcher the same on
two PCs. Use it as it is, or as a pattern for another game.

| File | What it is | Needed? |
|---|---|---|
| [gta6.profile.json](gta6.profile.json) | folders, ignore rules, and the game's processes | yes |
| [layout.json](layout.json) | names and icons on the dashboard | optional, on the server |
| [launcher/](launcher) | starts the game with a sync before and after, and a warning if another PC is playing | optional |
| [pause-mod/](pause-mod) | a **RelayGrid** button in the pause menu, with a full-screen status page | optional |

## Install

```bat
RelayGrid.exe --install --servers http://192.168.1.10:8790 --token TOKEN --profile gta6.profile.json --tequila "D:\Games\Grand Theft Auto VI\Compatibility\Tequila"
```

Copy the save folder in `%APPDATA%\app.tequila.launcher` somewhere safe before the first sync.

## Launcher

Build it with the compiler that is part of Windows, and put it next to `tequila.exe`:

```bat
%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe -target:winexe -out:GTA6-Direct.exe -r:System.Windows.Forms.dll -r:System.Drawing.dll GTA6Direct.cs
```

It reads the engine's settings from `GTA6-Direct.env`: one `NAME=value` per line, and `ARGS=` for the engine's arguments.
`%TEQUILA%`, `%GAMEROOT%` and environment variables are filled in. `GTA6-Direct.local.env` overrides it on one PC, and isn't synced.

## Pause menu page

`relaygrid-pause.asi` is a plugin for [VISE](https://github.com/letilav0/VISE). It only reads from the server, and takes the address and token from
RelayGrid's own settings. It needs Visual Studio Build Tools and the VISE source, version 0.9.5:

```bat
pause-mod\build.cmd C:\src\VISE C:\out
```

Then copy the `.asi` to `Tequila\plugins`. It hooks the game's menu code, so it only turns itself on for **game build 1.0.2.1**.

This is unofficial, and not connected to Rockstar Games or Take-Two. For single player only.
