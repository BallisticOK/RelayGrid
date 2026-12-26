# Changelog

## Unreleased

- **GTA VI pause menu:** the RelayGrid button stays in the main pause list with VISE 0.9.8 and newer, which otherwise move it into their own page.

## 3.8.2 (2026-12-25)

- **Live map with several groups:** each group has its own row of boxes with its name on it, where the window is wide enough. On phones each group is a block of its own.

## 3.8.1 (2026-12-24)

- **Live map with three or more servers:** name, state, load, memory and disk of each server are one card beside it, and no longer cover each other. In narrow windows and on phones the card takes the place of the picture.
- In small windows, many servers no longer hide the names and pictures of the PCs.
- `tools/demo.py --servers N` runs the practice grid with up to five servers.

## 3.8.0 (2026-12-23)

- **Every server checks its own files against its manifest,** also the one in charge: a quick look every hour and after taking charge, every byte once a day. A missing or damaged file comes back from whichever server has it, and otherwise from a PC that has exactly that version.
- Copies compare their manifest within a minute after a change instead of once an hour, and correct single wrong entries themselves.
- The dashboard shows each server's manifest number: the same number means the same files.
- A damaged file is kept in `damaged/` until a good one is back. A file that arrives damaged makes the sender read its own copy.

## 3.7.0 (2026-12-23)

- **Watch it fall asleep:** the server in charge tells one machine after the other, waits until each really sleeps, and goes last. The live map shows every signal, powers down what sleeps, and lights it up again when something changes. `RELAYGRID_SLEEP_PACE` sets the speed.
- **Fixed:** during a big upload the live map hardly showed the files that go on to the other servers.

## 3.6.0 (2026-12-23)

- **Sleep now:** in the tray menu of any PC, or `relaygrid.py sleep`: servers and apps go to sleep at once, unless a watched program runs or files are still on their way.

## 3.5.1 (2026-12-23)

- **Dashboard:** a page in the background asks the servers nothing, and an open one asks less while they sleep.

## 3.5.0 (2026-12-23)

- **The servers update themselves:** with `RELAYGRID_UPDATE=github` they install new releases, one after the other, and go back if one fails.
- **Sleep:** when every server has everything and nothing changes for 10 minutes (`RELAYGRID_SLEEP_AFTER`), servers and apps stop all their regular work and traffic. The next change wakes them at once.
- **The apps update themselves:** `update` in the settings names a synced copy of the app; a newer one is tried, installed and, on Windows, taken back if it fails. On in the GTA VI profile.
- **Main server:** with `RELAYGRID_MAIN=1` a server that was away fetches what it missed and takes charge again by itself.
- **Every server shows everything:** copies now show all servers and machines, who is using what, and a log of servers going away and coming back.
- **Dashboard on each machine:** the sync app serves the dashboard on `127.0.0.1:8791`, from that machine's point of view. It works with any or all servers down.
- **Reconnecting:** the apps try again after 2 seconds instead of 15, and at once when a server is back.
- **GTA VI pause menu:** the RelayGrid button reads which row the game has selected, so a mouse click no longer opens Settings.
- **Pause while a program runs:** `"pause": true` for a watched program stops all syncing of its folders until it closes. On in the GTA VI profile.
- **Windows:** the tray app runs at a lower priority, and no longer asks the server again and again while a change is being fetched.
- **GTA VI launcher:** a full-screen loading screen that stays until the game shows its first frame.
- **GTA VI launcher:** settings changed in Tequila's own launcher are used at the next start, instead of a copy made once.
- **GTA VI pause menu page:** the look of the dashboard, with every server and its load, memory and disk.
- **Fixed:** the server could take half a minute to start on a Mac.

## 3.0.0 (2026-12-23)

The first public release. Before this it was called GTA6 Sync and only synced one game.

- **New name:** RelayGrid, everywhere. Settings and sync state of the old app are taken over by `--install`.
- **Any folder:** spaces, ignore rules and watched programs are settings now, and can be shared as profiles.
- **Any dashboard:** optional layouts; without one, folders are grouped automatically.
- **Linux and macOS:** a Python client.
- **Windows:** a setup window for the first start.
- **Several servers:** live copies, automatic takeover, and load, memory and disk of each on the live map.
- **Fixed:** ignoring a file that had already synced no longer counts as deleting it.
- **Safer:** constant-time token checks, limits on request size, `Secure` cookies behind HTTPS.

Server variables called `GTA6SYNC_...` still work.
