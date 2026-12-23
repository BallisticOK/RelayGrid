# Several servers

One server is **in charge** and takes every change. The others are **copies**: they hold all files and all history, and
follow within moments. If the one in charge goes away, a copy takes over.

## Add a server

1. On the new computer, use [second-server.compose.yaml](../examples/second-server.compose.yaml) with the **same token**. Set:
   - `RELAYGRID_NAME`: a name of its own
   - `RELAYGRID_PRIMARY`: the address of the server in charge, so that it starts as a copy
   - `RELAYGRID_PEERS`: every **other** server
   - `RELAYGRID_URLS`: where this one can be reached
2. On **every** existing server, add the new one to `RELAYGRID_PEERS`, set `RELAYGRID_URLS`, and restart it.
3. Watch the dashboard: the new server says "Copying files", then "Full copy, up to date".

Machines learn the new address by themselves. If you use a layout, copy `layout.json` too.

```
Atlas   RELAYGRID_PEERS=Nova=http://192.168.1.11:8790,Luna=http://100.64.0.12:8790
Nova    RELAYGRID_PEERS=Atlas=http://192.168.1.10:8790,Luna=http://100.64.0.12:8790
Luna    RELAYGRID_PEERS=Atlas=http://100.64.0.10:8790,Nova=http://100.64.0.11:8790
```

Every server must be able to reach every other one.

## When the server in charge goes away

A copy takes over when **both** are true:

- it hasn't reached the server in charge for `RELAYGRID_TAKEOVER` seconds (60), and
- a machine tells it that it can't reach that server either.

The second rule stops a copy with a broken network cable from taking over while everything else works. It also means
that nothing happens while all your machines are off, which does no harm: nothing is changing then.

```mermaid
sequenceDiagram
    participant M as Machine
    participant A as Atlas (in charge)
    participant N as Nova (copy)
    A--xM: stops answering
    M->>N: I can't reach Atlas either
    Note over N: 60 s without Atlas and a witness:<br/>starts term 2, is in charge
    M->>N: syncs with Nova
    A->>N: I'm back. Who is in charge?
    N->>A: I am, term 2
    Note over A: becomes a copy and catches up
```

**The returning server becomes a copy.** Unless it is the main server, it stays one.

### The main server takes its place back

Set `RELAYGRID_MAIN=1` on the server you want in charge. When it returns it is a copy at first, like any other. It then

1. fetches every change it missed,
2. compares all its files with the server in charge,
3. stays in sync for `RELAYGRID_RETURN_AFTER` seconds, and
4. asks the other one to stop taking changes, fetches the very last ones, and takes charge.

If any step fails it stays a copy and tries again later. Each return within an hour doubles the wait, so a server that keeps
crashing can't cause switch after switch. If you put another server in charge on the dashboard while the main server is
running, that choice stands until the main server restarts.

### What every server knows

All servers tell each other about themselves and about the machines they heard from. So the dashboard of each of them, also of a
copy, shows every server and machine, who is using what, and when servers went away and came back.

### What happens to the very last changes?

A change made in the moments before a crash may not have reached a copy. Two things cover that:

- **Machines** remember which versions they had. They never let an older version replace a newer one after a takeover, and send theirs again.
- **The returning server** hands over changes only it had. If there is already a newer version, the old one goes to `rescued/` in its data folder.

## Changing which server is in charge

Open the dashboard of the copy, then **Overview > Put this server in charge**. The current one hands over its last changes
and becomes a copy. Nothing is interrupted.

## Updating

### By itself

With `RELAYGRID_UPDATE=github` a server looks for a new release every six hours, and as soon as another server has one. It checks the
SHA-256 of each file, starts the new version on a copy of the database, and only then changes over, which takes seconds. Copies go
first, the server in charge last, and nobody updates while a watched program runs. A version that fails twice is dropped for the last
good one. Downloaded versions and a copy of the database from just before are in `data/update`.

Only published releases count, not every commit. The container has to restart by itself (`restart: unless-stopped`).

To publish one: raise `VERSION` in `server/app.py`, push, wait for the tests, then `python tools/release.py`.

### By hand

Update one server at a time. A restart shorter than `RELAYGRID_TAKEOVER` causes no takeover.

```sh
docker compose build --pull --no-cache && docker compose up -d
```

## Limits

- Two servers cut off from each other, each with its own machines, could both be in charge for a while. As soon as they or a
  machine meet, the one with the older term steps down, and its changes are handed over as described above.
- A copy stops before the disk is full, with 2 GB left, and says so on the dashboard.
- If the server in charge comes back with empty or older data, copies stop copying it and keep what they have.

## Sleep

The server in charge sends the whole grid to sleep when nothing has changed for `RELAYGRID_SLEEP_AFTER` seconds, every server is
online with a complete copy, no machine has something left to sync, and no watched program runs.

It does so one by one: it signals a copy or machine, waits until that one is back on its silent connection, and goes on with the next. It
sleeps last. A change on the way stops this, and everyone stays awake. The live map shows each step.

Asleep, nothing runs on a timer: no news between servers, no health checks by the apps, no heartbeats. Each machine and each copy
holds one silent connection to the server in charge. The system sends an empty packet over it every 10 minutes, to notice when the
other end is gone. Once an hour each app compares its folders, in case Windows missed a change.

**Sleep now** in an app does the same at once, also while a server is offline. It is refused while a watched program runs, files are being
moved, or a machine or copy is not in sync.

A changed file, a watched program that starts, a lost connection or a switch of servers wakes everyone at once. Opening a dashboard
asks the servers how they are without waking them. A server that goes away is noticed by its broken connection; one that loses
power can take about 12 minutes, or until the next change. While a server is offline or a copy is behind, the grid stays awake.
