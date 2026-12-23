# Contributing

## Set up

There is nothing to install: Python 3.11+ for the server, the Python client and the tests, and Windows for the tray app.

```sh
python tools/demo.py                       # a grid with made-up traffic
python -m unittest discover -s tests -v    # real servers and clients, about a minute
clients\windows\build.cmd                  # the Windows app
```

## Guidelines

- **Never lose a file.** A change to syncing or takeover needs a test that would lose one without it.
- **Standard library only**, in the server and both clients.
- **Keep both clients alike.** A rule in one belongs in the other, and in [docs/protocol.md](docs/protocol.md).
- **Keep it general.** Anything about one game or program belongs in `integrations/`.
- **Settings and API:** update [configuration.md](docs/configuration.md) or [api.md](docs/api.md) in the same change.
- No tokens, real addresses or personal file names in code, tests or screenshots.

Test names in `tests/test_relaygrid.py` say what must stay true. Read those first.
