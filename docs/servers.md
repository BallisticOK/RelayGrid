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

**The returning server becomes a copy.** It doesn't take its place back by itself, so a server that keeps crashing can't cause
repeated switches.

### What happens to the very last changes?

A change made in the moments before a crash may not have reached a copy. Two things cover that:

- **Machines** remember which versions they had. They never let an older version replace a newer one after a takeover, and send theirs again.
- **The returning server** hands over changes only it had. If there is already a newer version, the old one goes to `rescued/` in its data folder.

## Changing which server is in charge

Open the dashboard of the copy, then **Overview > Put this server in charge**. The current one hands over its last changes
and becomes a copy. Nothing is interrupted.

## Updating

Update one server at a time. A restart shorter than `RELAYGRID_TAKEOVER` causes no takeover.

```sh
docker compose build --pull --no-cache && docker compose up -d
```

## Limits

- Two servers cut off from each other, each with its own machines, could both be in charge for a while. As soon as they or a
  machine meet, the one with the older term steps down, and its changes are handed over as described above.
- A copy stops before the disk is full, with 2 GB left, and says so on the dashboard.
- If the server in charge comes back with empty or older data, copies stop copying it and keep what they have.
