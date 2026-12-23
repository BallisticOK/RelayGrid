# Dashboard

Open `http://SERVER-ADDRESS:8790`. The browser stays signed in for a year. On a phone, use **Add to Home screen**.

## Live

Everything that moves, as it happens.

- **Machines** are on the left, the server you are looking at is in the middle, other servers are on the right.
- **Two lanes** connect each pair: one to the server, one from it.
- **A labelled train** is a file, with its real name. Bigger files make longer trains. A small arrow is a message, such as "Wait for changes".
- **The boxes** are your folders. One lights up when a file arrives and turns red when one is deleted.
- **Load, RAM and Disk** are under every server. A server that can't measure them (Windows, macOS) shows none.

Small transfers take milliseconds, so they are drawn slower than they were. Sizes and the speed graph are real.

| Button | What it does |
|---|---|
| **Flow** | makes the moving data the main thing |
| **½×** | half speed |
| **Servers +** | names, and dashboards of other grids side by side |
| **Replay** | shows the latest changes again, marked "Replay" |
| **Hide messages** | files only |

## Overview

Whether everything is in sync, machines, servers, changes in the last 48 hours, data moved in the last hour.
On a copy there is **Put this server in charge**: see [several servers](servers.md#changing-which-server-is-in-charge).

## Files

Browse, search (Ctrl+K), sort, and download a folder as .zip. Click a file for its versions: download any of them, or
**Restore** one. A restored file is a new change that syncs to every machine; the version it replaces stays in the list.

## Activity and Storage

Recent changes with the machine that made them, and which folders use the space.

## The dashboard on your own machine

The sync app serves the same dashboard itself, at `http://127.0.0.1:8791`. On Windows choose **Open dashboard** in the tray menu;
elsewhere `relaygrid.py dashboard` prints the link. It shows the grid as that machine sees it:

- which servers it can reach, and how fast they answer,
- a log of servers that went away, came back or took charge,
- the last known state when no server answers at all. It fills in again by itself.

It listens only on the machine itself and needs a key, which the link contains. The sync token never reaches the browser.
Nothing can be uploaded through it; restoring a version and putting a server in charge work as usual.
