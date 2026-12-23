<p align="center"><img src="docs/images/banner.svg" alt="RelayGrid" width="100%"></p>

<p align="center">
  <a href="https://github.com/BallisticOK/RelayGrid/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/BallisticOK/RelayGrid/actions/workflows/tests.yml/badge.svg"></a>
  <a href="https://github.com/BallisticOK/RelayGrid/releases/latest"><img alt="Release" src="https://img.shields.io/github/v/release/BallisticOK/RelayGrid?color=ffac47"></a>
  <img alt="Python standard library only" src="https://img.shields.io/badge/dependencies-none-66ddff">
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-c08bff"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="docs/README.md">Documentation</a> ·
  <a href="docs/adapting.md">Use it for your own game or app</a> ·
  <a href="docs/api.md">API</a> ·
  <a href="AGENTS.md">For AI agents</a>
</p>

RelayGrid keeps folders the same on all your computers, through a server you own. Game saves, mods,
documents, photos, project files: if it is a folder, RelayGrid can sync it. It keeps old versions, runs
on several servers that take over from each other, and shows every file moving on a live map.

![The live map: files travelling between machines and servers](docs/images/live.gif)

## What it does

| | |
|---|---|
| **Syncs any folder** | Pick folders on each machine and give them the same name. Changes arrive within seconds. |
| **Keeps old versions** | Restore any stored version from the dashboard. You choose how long they are kept, per folder. |
| **Loses nothing in a clash** | If two machines change the same file, the newer one wins and the other is set aside, not deleted. |
| **Waits for running programs** | Tell it which program uses a folder. Files won't be replaced under a running game or editor. |
| **Survives a dead server** | Extra servers hold a full copy. One takes over in about a minute, and a returning server catches up by itself. |
| **Shows it live** | Real transfers, real sizes, real speeds, and each server's load, memory and disk. Works on a phone. |
| **Has no dependencies** | The server is one Python file and one HTML file. The Windows app builds with the compiler Windows already has. |

<details>
<summary><b>More screenshots</b></summary>

| Overview | Files |
|---|---|
| ![Overview](docs/images/overview.png) | ![Files](docs/images/files.png) |
| **Activity** | **Storage** |
| ![Activity](docs/images/activity.png) | ![Storage](docs/images/storage.png) |

<img src="docs/images/phone.png" alt="The live map on a phone" width="280">

</details>

## How it fits together

```mermaid
flowchart LR
    subgraph Machines
        A["Desktop<br/>Windows app"]
        B["Laptop<br/>Windows app"]
        C["Linux or Mac<br/>Python client"]
    end
    subgraph Servers
        P["Atlas<br/>in charge"]
        N["Nova<br/>full copy"]
    end
    A <--> P
    B <--> P
    C <--> P
    P -- "every change and version" --> N
    N -. "takes over if Atlas is gone" .-> P
    D["Dashboard<br/>PC or phone"] --> P
```

Machines talk only to the server in charge. The other servers copy it continuously, so any of them can step in.

## Try it without installing anything

You need Python 3.11 or newer. This starts two servers and two pretend machines with made-up files:

```sh
git clone https://github.com/BallisticOK/RelayGrid.git
cd RelayGrid
python tools/demo.py
```

Open <http://127.0.0.1:8795/?token=demo>.

## Quick start

### 1. Start a server

On any computer with Docker that is on most of the time:

```sh
mkdir relaygrid && cd relaygrid
curl -O https://raw.githubusercontent.com/BallisticOK/RelayGrid/main/compose.yaml
echo "RELAYGRID_TOKEN=$(openssl rand -hex 32)" > .env
docker compose up -d --build
```

The token is your password. `cat .env` shows it. Open `http://SERVER-ADDRESS:8790` and sign in with it.

> [!IMPORTANT]
> RelayGrid speaks plain HTTP. Use it on your home network or a VPN such as Tailscale, or put an HTTPS
> reverse proxy in front. Don't open port 8790 to the internet. See [Security](docs/security.md).

No Docker? See [Getting started](docs/getting-started.md#without-docker).

### 2. Add your machines

**Windows:** download `RelayGrid.exe` from the [latest release](https://github.com/BallisticOK/RelayGrid/releases/latest)
and open it. Fill in the server address, the token and your folders. It then runs next to the clock and starts with Windows.

**Linux and macOS:**

```sh
curl -O https://raw.githubusercontent.com/BallisticOK/RelayGrid/main/clients/python/relaygrid.py
curl -O https://raw.githubusercontent.com/BallisticOK/RelayGrid/main/clients/python/dashboard.py
python3 relaygrid.py setup --servers http://SERVER-ADDRESS:8790 --token YOUR-TOKEN --space documents=~/Documents/Shared
python3 relaygrid.py run
```

Give a folder the **same name** on every machine (`documents` above). The path can be different on each.

> [!NOTE]
> When a second machine joins, the server's version of a file wins over the one in its folder. Anything replaced is
> copied to `first-sync-backup` first. Files that only the new machine has are sent to the others. Set up the machine with the files you want to keep **first**.

### 3. Watch it work

Open the dashboard, choose **Live**, and save a file.

## Make it yours

| I want to… | Read |
|---|---|
| sync the saves and mods of my game | [Adapting RelayGrid](docs/adapting.md) |
| name and group folders on the dashboard | [Layouts](docs/layouts.md) |
| skip caches, logs or big files | [Configuration](docs/configuration.md#ignore-rules) |
| add a backup server | [Several servers](docs/servers.md) |
| write my own client, or a mod that shows the status in a game | [API](docs/api.md), [Sync protocol](docs/protocol.md) |
| see a complete example | [GTA VI integration](integrations/gta6/README.md): a profile, a launcher and a pause menu page |

## What it is not

- **Not a backup on its own.** Deletions sync too. Old versions help, but keep a separate backup of anything you can't lose.
- **Not encrypted storage.** Whoever controls the server can read the files.
- **Not for many people.** There is one shared token and no user accounts. It is meant for one person or household.
- **Not a merge tool.** It works with whole files. Two edits of the same document are not combined.

## Project layout

```
server/         the server (app.py) and its dashboard (dashboard.html)
clients/        windows/ (C# tray app) and python/ (Linux, macOS, Windows)
integrations/   gta6/: a complete integration to learn from
examples/       layouts, profiles, a second server, a systemd service
docs/           all documentation
tools/demo.py   a practice grid with made-up traffic
tests/          end-to-end tests with real servers and clients
```

## Contributing

Bug reports and pull requests are welcome; start with [CONTRIBUTING.md](CONTRIBUTING.md).
Report security problems [privately](SECURITY.md). Released under the [MIT license](LICENSE).
