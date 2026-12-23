# Security

## What protects your files

- **One token** opens everything: reading, writing, deleting, changing which server is in charge. Make it long and random.
- Every file is checked against its SHA-256 on arrival, on the server and on each machine.
- Paths are checked, so a file can't be written outside its folder.
- The dashboard loads nothing from other sites, and its cookie is `HttpOnly` and `SameSite=Strict`.

## What doesn't

- **No encryption on the way.** RelayGrid speaks plain HTTP, so anyone who can listen to the network can read the token.
- **No encryption at rest.** Files are stored as they are.
- **No user accounts, and no limit on login attempts** beyond a one-second delay. This is why the token must be long.
- **Machines trust each other.** A machine with the token can change or delete any file. Old versions are your way back.
- **`RELAYGRID_UPDATE` trusts the publisher.** Whoever can publish a release there can run programs in your server's container. It is off by default.
- **`update` runs what it finds.** With this setting on, whoever can write to that synced file can run programs on your machines.

## Recommended set-ups

**Home network only.** Fine as it is, if you trust the network.

**Away from home: a VPN.** With Tailscale or WireGuard, traffic is encrypted and the port isn't public. On a server that is
on the internet, publish the port on the VPN address **only**:

```yaml
    ports:
      - 100.64.0.10:8790:8790
```

Docker's published ports bypass firewalls such as `ufw`, so `8790:8790` on a public server is open to the world.

**HTTPS reverse proxy.** The live view needs buffering turned off, and uploads need a high size limit. For nginx:

```nginx
location / {
    proxy_pass http://127.0.0.1:8790;
    proxy_http_version 1.1;
    proxy_set_header X-Forwarded-Proto $scheme;   # marks the cookie as Secure
    proxy_buffering off;
    proxy_request_buffering off;
    proxy_read_timeout 7h;    # a sleeping machine waits on one silent connection
    client_max_body_size 0;
}
```

Behind a proxy all machines seem to have the same address, so the live map can name the wrong one.

## Changing the token

Put the new one in `.env` on every server and restart them, then in `config.json` on every machine. Browsers ask for it again.
