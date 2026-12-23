# Architecture

## Design choices

| Choice | Why |
|---|---|
| **Standard library only** | It can be read in an evening, runs anywhere Python does, and has no packages to update. |
| **Content-addressed storage** | A file version is stored once, under its SHA-256. Renames and copies cost nothing, and damage can be detected. |
| **An append-only history** | Every change gets the next revision number. Copying a server means replaying that list. |
| **Whole files** | No block-level sync: simpler, and harder to get wrong. The price is that big files are sent again when they change. |
| **One server in charge** | Changes have one order. No merging between servers. |
| **Clients decide** | The server stores and refuses outdated commits. Which version wins is decided on the machine, where the losing file can be kept. |

## The server, `server/app.py`

One process with a thread per request. From top to bottom:

| Part | What it does |
|---|---|
| Layout | Reads `layout.json`, and makes up groups for spaces that aren't in it (`classify`) |
| Storage | SQLite and blobs. `commit()` is the only way a change gets in: it checks `base`, writes `files` and `history` in one transaction, and wakes everyone in `/wait`. |
| Library | A readable tree of hard links |
| Live feed | `emit()` puts an event in a ring buffer. It never blocks and never raises, so a viewer can't slow down a sync. |
| Cleanup | Deletes old versions, and blobs nothing refers to |
| `Mirror` | Roles, copying, takeover. One background thread. |
| `Handler` | The [API](api.md) |

### Database

| Table | Contents |
|---|---|
| `files` | the current version of each path |
| `history` | every version, with its revision |
| `devices`, `servers` | who was seen, and when |
| `meta` | cluster, role, term and the list of terms |

## Copying and takeover

A copy asks for the history after its own last revision, fetches the blobs it lacks, checks them, and applies the rows in order.
The files and their versions are the **manifest**. The one of the server in charge counts. A copy compares a digest of it within a
minute after a change and at least every hour. If it differs, the copy replays the history, and if that isn't enough it takes over the
manifest file by file.

Every server, also the one in charge, checks that it really holds what its manifest says: presence and size every hour, every byte once
a day. A damaged blob moves to `damaged/`. What is missing comes from another server, the one in charge first. If no server has it, the
hash is in `need` of the manifest, and a machine that still has exactly that version sends it. Checks wait while the grid sleeps.

**Terms** decide who is right. A takeover starts a term higher than any seen before, and the number contains part of a
checksum of the server's name, so two servers can't start the same one. A server in charge that hears of a higher term steps down.
Before it serves anything after a restart, a server first asks the others whether it has been replaced.

When an old server rejoins, both compare their lists of terms to find the last revision they share. Changes after that point exist only on the
old server: they are handed to the new one, or put in `rescued/` if a newer version exists. Then the old server's history is cut back to the shared point, and it copies normally.

## The dashboard, `server/dashboard.html`

One file with no build step and no outside requests. It loads `/overview`, and `/live` tells it what changed. The live map is a canvas for
what moves and HTML for what doesn't. File and machine names come from outside, so everything goes through `esc()`.

## Working on it

`python tools/demo.py` serves the dashboard from the source folder: edit, save, refresh. Tests: see [CONTRIBUTING.md](../CONTRIBUTING.md).
