# Layouts

Without a layout, each space is a group and its top-level folders are shown (up to 10, the rest under
"Other files"). A layout gives them names, icons and an order. It only changes how things are **shown**, never
what is synced or where it is on your machines.

Save it as `layout.json` in the server's data folder and restart the server. With several servers, put the same
file on each. If the file has a mistake, the server says `layout.json ignored` in its log and carries on without it.

```json
{
  "groups": [
    {
      "id": "my-game",
      "name": "My Game",
      "description": "Saves, settings and mods",
      "spaces": { "game": { "label": "Game folder", "retention_days": 90 } },
      "folders": [
        { "id": "saves", "name": "Saves", "icon": "save", "space": "game", "match": "^saves/" },
        { "id": "mods", "name": "Mods", "icon": "puzzle", "space": "game", "match": "^mods/" },
        { "id": "rest", "name": "Everything else", "short": "Other", "icon": "folder", "space": "game", "match": ".*" }
      ]
    }
  ]
}
```

| Key | Meaning |
|---|---|
| `groups[].id` | Short name, unique |
| `groups[].spaces` | The spaces in this group. A space belongs to one group. |
| `spaces.*.retention_days` | How long old versions are kept. The newest 5 always stay. |
| `folders[].space` | Which space the folder takes files from |
| `folders[].match` | Regular expression on the path inside the space, for example `saves/slot1.dat`. **The first folder that matches gets the file**, so put `.*` last. |
| `folders[].short` | Optional shorter name for the live map |
| `folders[].icon` | See below; default `folder` |

**Icons:** `save` `sliders` `gamepad` `database` `puzzle` `wrench` `code` `gear` `sparkle` `sync` `chip` `folder` `file`
`pc` `laptop` `server` `play` `moon` `history` `disk` `clock` `layers` `table` `terminal` `chat` `graph` `pulse`

Ready-made: [home.json](../examples/layouts/home.json) (a game, documents, photos, projects) and
[the GTA VI layout](../integrations/gta6/layout.json). To see one, copy it over `examples/layouts/home.json` and run `python tools/demo.py`.
