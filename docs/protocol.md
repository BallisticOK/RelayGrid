# Sync protocol

What a client has to do so that no file is ever lost. [relaygrid.py](../clients/python/relaygrid.py) is the shortest complete
example. The requests are described in the [API](api.md).

## The three versions

For every file, compare three SHA-256 values:

| | |
|---|---|
| **base** | what this machine last synced; the client stores it |
| **local** | the file on disk now (none if it's gone) |
| **server** | the server's current version (none if deleted) |

| local | server | Do |
|---|---|---|
| same as server | | Nothing. Store it as the base. |
| = base | ≠ base | **Take** the server's version |
| ≠ base | = base | **Send** the local version |
| ≠ base | ≠ base | **Conflict:** the newer `mtime` wins. Keep the other one in `conflicts/` first. |

A missing file that has a base was deleted. A missing file without a base is new on the other side.

## One pass

1. `GET /health` on all known servers. Use the one with role `primary` and the highest `term`.
2. `GET /spaces/SPACE/manifest`.
   `need` in it lists hashes of current files the server has lost. If this machine has a file with exactly that hash at that path, `PUT` the blob again; no commit is needed.
3. Scan the folder. Skip files changed in the last 3 seconds; they may still be being written.
4. For each path in local, base or server, apply the table.
   - **Take:** download to a temporary file in the same folder, check the hash (if it is wrong, `HEAD /blobs/SHA?check=1` makes the server read its own copy), set the `mtime`, and rename it over the old one.
   - **Send:** `HEAD /blobs/SHA`; if missing, `PUT` it. Hash the file again; if it changed meanwhile, leave it for the next pass. Then `commit` with the server's current hash as `base`.
   - **409:** another machine was faster. Leave it for the next pass.
5. Store the base of every file, with the `cluster`, `term` and `rev` of the manifest.

Then wait with `GET /wait` and for local changes, and do a full pass every few minutes anyway.

## Rules that prevent loss

A client that skips one of these can destroy files.

1. **First sync:** no stored state, and the server has files → for every path the server knows, its version wins (also a deletion), and a differing local file is kept in a backup folder. Send files the server has never had.
2. **Empty folder:** nothing local but many files in the base usually means an unplugged drive → don't delete anything on the server.
3. **Other cluster:** `cluster` isn't the stored one → the server was wiped or replaced. Stop, and touch nothing.
4. **Older server:** `term`, or `rev` in the same term, is lower than the stored one → stop, and touch nothing.
5. **New term:** see below.
6. **Newly ignored file:** remove it from the stored state. Don't treat it as deleted.
7. **Never overwrite or delete** a local file that was changed since the base without keeping a copy.
8. **Paths from the server** are untrusted: refuse `..`, absolute paths and backslashes.

## Terms

Each time another server takes charge, the `term` goes up. `terms` in the manifest is the list of `[term, first rev]` in this
server's history. After a takeover, the new server may lack the last changes of the old one. It does when the stored `rev` is higher
than the revision at which the term after the stored one began.

In that case, when a local file equals its base but the server has something else, ask `GET /spaces/SPACE/history` whether the server ever had
the base version. **If not, treat the local file as changed**, so that it's sent instead of being replaced by an older one.
Keep the old stored `term` and `rev` until a pass finishes with nothing left waiting.

Send the highest term you have seen as `X-Sync-Term`. A server with a lower term that thinks it is in charge then steps down.

When no server is in charge, send a heartbeat to each copy. That is what lets one take over. Try again within a few seconds at first,
then at least every 15, and at once when `/health` shows a server in charge.
