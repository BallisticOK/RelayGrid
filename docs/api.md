# API

HTTP with JSON, on the same port as the dashboard. All paths start with `/api/v1`.

**Signing in:** send `Authorization: Bearer TOKEN`. The dashboard's cookie and `?token=TOKEN` work too, but addresses end
up in logs and browser history. Without a valid token the answer is `401`.

**Names from the past:** `launchers` and `launcher` in answers and queries mean *groups* in the [layout](layouts.md).

| Status | Meaning |
|---|---|
| 400 | bad request, a bad path, or a hash that doesn't match |
| 401 | no valid token |
| 409 | conflict: the file has changed since `base` |
| 411 | upload without `Content-Length` |
| 421 | **this server is a copy.** Find the one in charge with `/health`. |
| 423 | in use by another machine |

## Read

These also work on a copy, except where noted.

| Request | Answer |
|---|---|
| `GET /health` | No token needed. `{ok, version, rev, name, role, term, cluster}`; `role` is `primary` (in charge) or `copy`. |
| `GET /overview` | Everything the Overview page shows: `lock`, `launchers`, `devices`, `servers`, `recent`, `activity`, `storage`, `host` |
| `GET /browse?launcher=ID&folder=ID` | Files: `space, path, sha, size, mtime, rev, device, updated, versions`. `folder` is optional. |
| `GET /spaces/SPACE/history?path=PATH` | All versions of a file, newest first. `available` says whether the content is still stored. |
| `GET /blobs/SHA?name=FILE` | The content. `HEAD` only checks that it exists. |
| `GET /export.zip?launcher=ID&folder=ID` | Current files as .zip |
| `GET /layout` | Groups and folders as the server uses them |
| `GET /lock` | `{held, device, app, since, seen, ttl}` |
| `GET /live` | [Live events](#live-events) |

## Sync

Only the server in charge answers these; a copy says `421`. See [the protocol](protocol.md) for how to use them safely.

| Request | What it does |
|---|---|
| `GET /spaces/SPACE/manifest?since=REV` | Files changed after `REV`, also deleted ones, and `need`, the hashes of current files the server has lost: `{rev, term, terms, cluster, need, files: [{path, sha, size, mtime, deleted, rev, device}]}` |
| `PUT /blobs/SHA` | Uploads content. The body must have that SHA-256. |
| `POST /spaces/SPACE/commit` | Makes uploaded content the current version |
| `POST /spaces/SPACE/restore` | `{path, sha}`: makes an old version current again |
| `GET /wait?since=REV&timeout=25` | Answers as soon as there is something newer than `REV`, or after `timeout` seconds (at most 55) |
| `POST /sleep` | `{device}`. The whole grid [sleeps](servers.md#sleep) at once. 409 with `error` when it can't now. |
| `POST /devices/heartbeat` | `{device, version, status}`, about once a minute. The answer lists all server addresses. A copy answers 421, but counts it as a [witness](servers.md#when-the-server-in-charge-goes-away). |
| `POST /lock` | `{device, app, action: "acquire" or "release", force}`. Repeat `acquire` before `ttl` seconds are over. |

`commit` takes:

```json
{ "path": "saves/slot1.dat", "sha": "9f86d0…", "size": 4096, "mtime": 1766500000000,
  "base": "sha this change is based on, or empty for a new file", "device": "Desktop", "deleted": false }
```

`mtime` is in milliseconds since 1970, in UTC. To delete, send `"deleted": true` and an empty `sha`. A space is created by its first commit.

## Servers

| Request | What it does |
|---|---|
| `POST /servers/promote` | Puts this server in charge |
| `POST /servers/hello` (also answered by a copy), `POST /servers/stepdown`, `GET /replica`, `GET /replica/digest`, `GET /replica/files` | Used between servers. Not stable; don't build on them. |

## Live events

`GET /live` is a [server-sent events](https://developer.mozilla.org/docs/Web/API/Server-sent_events) stream, for at most 12 viewers.
Every event has `kind`, `seq` and `t`.

| `kind` | When | Fields |
|---|---|---|
| `hello` | first | `moving`: transfers under way |
| `start`, `progress`, `end` | a file is moving | `id, way, device, sha, size, done`, and `ok` at the end. `way` is `up` (to the server) or `down`. |
| `change` | a commit | `device, sha, size, deleted, rev, launcher, folder, space, path` |
| `talk` | a small message | `way, device, topic, size, code` |
| `lock` | in use, or no longer | `held, device, app` |

## Examples

```sh
H="Authorization: Bearer $TOKEN"; S=http://192.168.1.10:8790/api/v1

curl -s -H "$H" $S/overview | jq '.devices[] | {name, online, status}'      # who is online
curl -sN -H "$H" $S/live                                                     # watch it move

# upload a file
F=notes.txt; SHA=$(sha256sum $F | cut -d' ' -f1)
curl -s -H "$H" -T $F $S/blobs/$SHA
curl -s -H "$H" -H 'Content-Type: application/json' $S/spaces/documents/commit \
  -d "{\"path\":\"$F\",\"sha\":\"$SHA\",\"size\":$(stat -c %s $F),\"mtime\":$(date +%s000),\"base\":\"\",\"device\":\"script\"}"
```

```python
import json, urllib.request
r = urllib.request.Request("http://192.168.1.10:8790/api/v1/lock", headers={"Authorization": "Bearer " + TOKEN})
lock = json.load(urllib.request.urlopen(r))
print(f"{lock['app']} is running on {lock['device']}" if lock["held"] else "free")
```
