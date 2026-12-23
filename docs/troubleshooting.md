# Troubleshooting

**Where the logs are.** Windows: tray icon > **Open log**. Python client: its output, or `journalctl --user -u relaygrid`.
Server: `docker logs relaygrid`.

## Messages from a client

| Message | Meaning and what to do |
|---|---|
| `no sync server can be reached` | Open the server's address in a browser on the same machine. Check the network, the VPN and the firewall. |
| `the main sync server can't be reached; … takes over in about a minute` | Normal during a takeover. Wait. |
| `server refused the token (401)` | The token in `config.json` isn't the server's. Watch for spaces, and for a `#` that starts a comment in `.env`. |
| `has lost its files or isn't the server used before` | The server's data folder is new or another one. Your files are safe. See below. |
| `has older files than this PC has already seen` | The server was restored from a backup, or missed a takeover. Start the other servers and wait. |
| `local folder is empty but … files were synced before` | A drive is missing, or the path is wrong. Nothing is deleted on the server. |
| `waiting on some files` | A watched program is running, or files are still being written. |
| `both machines changed …` | The older version is in `conflicts/`. |

## I replaced the server and machines refuse to use it

This protects you from a blank server. If the new server is right:

1. Stop RelayGrid on all machines, and copy your folders somewhere safe.
2. On the machine with the best files, delete the `state` folder next to `config.json`, and start RelayGrid. It fills the server.
3. Then do the same on the other machines. Theirs are replaced by the server's, and what differs is kept in `first-sync-backup`.

## A file doesn't sync

Check in this order: does an [ignore rule](configuration.md#ignore-rules) match? Is the space name **exactly** the same on both machines?
Is a watched program running? Does the log mention the file? Is the name allowed on Windows (`: * ? " < > |` are not)?

## I need an old version back

**Files** on the dashboard > click the file > **Restore**. For a deleted file, see **Activity**, or `conflicts` and `removed` on your machines.

## The server

| Problem | What to do |
|---|---|
| `RELAYGRID_TOKEN is not set` | Put it in `.env`, next to `compose.yaml`. |
| `permission denied` on `/data` | The container's user can't write there. Remove a `user:` line, or give that user the folder. |
| `layout.json ignored` | The log shows the mistake. Often it's a comma, or a single `\` in a `match`; JSON needs `\\`. |
| A copy says "Copying has stopped" | The reason is next to it: the disk is almost full, or the other server's data is older. It keeps what it has. |
| Two servers never connect | Each needs the other in `RELAYGRID_PEERS`, at an address that works **from inside its container**, and the same token. |
| The live map stays still behind a proxy | Turn off buffering: see [Security](security.md#recommended-set-ups). |

## Still stuck?

[Open an issue](https://github.com/BallisticOK/RelayGrid/issues) with the version, the log lines around the problem, and what you expected.
**Remove your token and addresses first.**
