# Getting started

You need one computer that is on most of the time for the server (a NAS, an old PC, a Raspberry Pi, a VPS),
and the machines you want to keep in step.

Three words come up everywhere:

| Word | Meaning |
|---|---|
| **Server** | Stores the files and their history, and shows the dashboard. |
| **Machine** | A computer that syncs, running a RelayGrid client. |
| **Space** | One synced folder, with a short name such as `saves`. The same name on two machines means the same folder. |

## 1. The server

### With Docker

```sh
mkdir relaygrid && cd relaygrid
curl -O https://raw.githubusercontent.com/BallisticOK/RelayGrid/main/compose.yaml
echo "RELAYGRID_TOKEN=$(openssl rand -hex 32)" > .env
docker compose up -d --build
```

Files and history are in `./data`. Change `RELAYGRID_NAME` in `compose.yaml` to what you call this server.

### With Dockge or Portainer

1. Create a stack called `relaygrid` and paste in [compose.yaml](../compose.yaml).
2. In the `.env` box, write `RELAYGRID_TOKEN=` followed by a long random text.
3. Deploy. The first time takes a minute, because the image is built from GitHub.

### Without Docker

The server only needs Python 3.11 or newer.

```sh
git clone https://github.com/BallisticOK/RelayGrid.git && cd RelayGrid
export RELAYGRID_TOKEN=$(openssl rand -hex 32) RELAYGRID_DATA=$HOME/relaygrid-data RELAYGRID_NAME=Atlas
echo "$RELAYGRID_TOKEN"
python3 server/app.py
```

### Check it

Open `http://SERVER-ADDRESS:8790` and sign in with the token. It says "Waiting for a machine".

## 2. The first machine

Start with the machine that has the files you want to keep.

**Windows.** Open `RelayGrid.exe` from the [latest release](https://github.com/BallisticOK/RelayGrid/releases/latest).
Windows may warn about an unknown publisher, because the app isn't signed; you can also
[build it yourself](clients.md#build-it-yourself) in a few seconds. In the setup window, enter the server address
and token, then use **Add folder** for each folder. The app checks the connection before it saves.

**Linux and macOS.**

```sh
curl -O https://raw.githubusercontent.com/BallisticOK/RelayGrid/main/clients/python/relaygrid.py
curl -O https://raw.githubusercontent.com/BallisticOK/RelayGrid/main/clients/python/dashboard.py
python3 relaygrid.py setup --servers http://SERVER-ADDRESS:8790 --token YOUR-TOKEN --space documents=~/Documents/Shared
python3 relaygrid.py run
```

On the dashboard, **Overview** now shows the machine and its files.

## 3. The next machines

Do the same, with the **same space names**. The folder can be somewhere else.

The first time a machine joins, the server's files win. Files in its folder that differ are first copied to
`first-sync-backup` in RelayGrid's settings folder. Files that only this machine has are sent to the others.

## 4. Next steps

- Leave out caches and logs: [ignore rules](configuration.md#ignore-rules).
- Protect a game or program that keeps its files open: [watched programs](configuration.md#watched-programs).
- Give folders nice names and icons: [layouts](layouts.md).
- Add a second server: [several servers](servers.md).
