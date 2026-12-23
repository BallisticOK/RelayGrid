# Changelog

## Unreleased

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
