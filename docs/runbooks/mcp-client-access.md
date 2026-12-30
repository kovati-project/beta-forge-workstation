# MCP server client access

`mcp-filesystem` (3100), `mcp-browser` (3101), `mcp-code-exec` (3102) and
`mcp-fetch` (3103) are **not published on the host** (#138, #164) and every
request needs `Authorization: Bearer <token>`. Each server has its own token
(#215), so a client that only reads files cannot run code.

One call to `mcp-filesystem` can read 1 MB of text, or an image or sound file of 3 MB
(`docker/mcp/filesystem/limited.mjs`). For a larger text file, ask `read_text_file` for a part
with `head` or `tail`. A listing can show 10,000 files and folders and `search_files` can go
through 50,000 (and answer with 1 MB of paths): name a smaller folder for more. `edit_file`
works on 32 KB, the file and the edits together.

## Which token

| Server | Variable in `docker/.env` |
|---|---|
| `mcp-filesystem` | `MCP_FILESYSTEM_TOKEN` |
| `mcp-browser` | `MCP_BROWSER_TOKEN` |
| `mcp-code-exec` | `MCP_CODE_EXEC_TOKEN` |
| `mcp-fetch` | `MCP_FETCH_TOKEN` |

`scripts/init-secrets.sh` generates them on a fresh install. On an older host
`bash scripts/init-secrets.sh --ensure-mcp-token` adds the missing ones without
changing existing values (`update.sh`, `start-all.sh`, `deploy-phase05.sh` and
`deploy-phase08.sh` run it). A server whose variable is unset or empty uses the
shared `MCP_AUTH_TOKEN` instead, and refuses to start if neither holds at least
16 characters.

## The shared token (`MCP_AUTH_TOKEN`)

On a host that was set up before #215, **the shared token still opens all four
servers**, so that clients holding it keep working. The servers are only
separated once that is switched off. `init-secrets.sh` writes
`MCP_ACCEPT_LEGACY_TOKEN=0` on a fresh install; on an upgraded host, migrate:

1. Give each client the token of the server it uses, one per server:
   `grep '^MCP_FETCH_TOKEN=' docker/.env` (this prints the secret). Open WebUI
   needs two things: paste the current `configs/open-webui/mcp-pipe.py` over the
   installed pipe, and in Admin Settings -> External Tools put each server's token
   in its connection.
2. Check who still uses the shared token. Each server logs a line per client
   address the first time it sees it (since the server last started):

   ```bash
   for s in mcp-filesystem mcp-browser mcp-code-exec mcp-fetch; do
       echo "== $s"; docker logs "$s" 2>&1 | grep "shared MCP_AUTH_TOKEN"
   done
   ```

   `mcp-browser` and `mcp-fetch` see every client under the address of `mcp-relay`
   (#68). `docker logs mcp-relay 2>&1 | grep client` lists the real addresses, but
   not which token they sent: check each of those clients.

3. Set `MCP_ACCEPT_LEGACY_TOKEN=0` in `docker/.env` and recreate the servers. Name
   only the ones this host runs (`up -d` also starts a stopped one):

   ```bash
   docker compose -f docker/compose.agentic.yml up -d mcp-filesystem mcp-browser mcp-fetch
   ```

   Only if you run code execution:

   ```bash
   docker compose -f docker/compose.agentic.yml --profile code-exec up -d mcp-code-exec
   ```

   Open WebUI holds the tokens it was created with. If this host runs it, recreate
   it too, so that it has the own token of each server (nothing happens if its
   settings are already current):

   ```bash
   docker compose -f docker/compose.webui.yml up -d --no-deps open-webui
   ```

Setting it back to `1` (or removing the line) and recreating restores the old
behaviour. `true`, `yes`, `on` and an empty value count as `1`; any other value
counts as `0`.

`start-all.sh` does not recreate `mcp-code-exec`. If you upgrade without
`update.sh`, recreate it once with the code execution command above; until then
Loadout Manager reports HTTP 401 for it.

## Rotating

Rotate one server's token from the secrets page (or
`POST /api/secrets/MCP_FETCH_TOKEN/rotate`): that server and Open WebUI are
recreated. Rotating `MCP_AUTH_TOKEN` recreates all four and Open WebUI. Loadout
Manager reads the tokens from `docker/.env` on each probe. External clients must
be updated by hand.

## Clients to re-point

Before #138 the servers were reachable on the host/LAN without auth, so clients
configured by hand outside this repo now get "connection refused". The in-repo
clients (loadout-manager `/api/mcp/servers`, Open WebUI's MCP pipe,
`validate-phase08.sh`) already use container names plus the right token.

- **OpenHands / other containers:** attach the container to the
  `ai-workstation` network and use `http://mcp-<name>:<port>/mcp` with the
  header `Authorization: Bearer <that server's token>`. The server also checks
  the Host header, so use the container name and port, not an IP.
- **Dify:** not possible. Dify sends its MCP tool connections through
  `dify-ssrf-proxy`, which refuses every private address, container names
  included (#305).
- **An IDE or agent on a laptop:** do not publish the ports on the LAN. Add a
  compose override on the workstation that publishes loopback only, then reach
  it through an SSH tunnel:

  ```yaml
  # docker/compose.agentic.override.yml (not committed)
  services:
    mcp-filesystem:
      ports: ["127.0.0.1:3100:3100"]
  ```

  `mcp-browser` and `mcp-fetch` cannot publish a port, because their network is
  internal (#68). Publish theirs on `mcp-relay` instead, and name `mcp-relay` in the
  command below:

  ```yaml
  services:
    mcp-relay:
      ports: ["127.0.0.1:3101:3101", "127.0.0.1:3103:3103"]
  ```

  Compose does not pick this file up by itself; pass both files:

  ```bash
  docker compose -f docker/compose.agentic.yml -f docker/compose.agentic.override.yml up -d --no-deps mcp-filesystem
  ```

  The host scripts and the Loadout Manager use `compose.agentic.yml` alone, so
  whenever they recreate the server (`start-all.sh`, `update.sh`, a token
  rotation) the port is gone: run the command again. git does not ignore the
  file, so take care not to add it. On the laptop, open the tunnel and point the
  client at `http://127.0.0.1:3100/mcp`:

  ```bash
  ssh -N -L 3100:127.0.0.1:3100 <user>@<workstation>
  ```

  Never publish on `0.0.0.0` or on a docker0 address. The Host header check
  still applies, and all four accept `localhost` and `127.0.0.1`, so the client
  needs no extra header. `mcp-browser` accepts them with port 3101 only: keep
  that port number on both ends of its tunnel.
- Treat a client config that holds a token like `docker/.env`.

## What `mcp-fetch` and `mcp-browser` can reach (#272)

The token keeps other clients out, but not the model: a page the model reads
can tell it to fetch or open an internal URL. So both servers only connect to
**public internet addresses**. Private (RFC1918, Docker networks), loopback,
link-local (`169.254.169.254` cloud metadata), CGNAT, multicast and reserved
addresses are refused (for IPv6, everything outside global unicast `2000::/3`,
and 6to4/Teredo), and so is any host name that resolves to one, which
covers every container name (`openhands`, `loadout-manager`, `qdrant`,
`grafana`, `n8n`, ...) and every host on the LAN, the workstation included.

- `mcp-fetch`: `docker/mcp/fetch/egress_guard.py`, loaded into the fetch
  server's venv, checks each TCP connection at connect time, on the address
  it is about to use, so redirect hops and DNS rebinding are covered. A refused
  URL comes back as a fetch error that says it is not a public address (or, when
  only `mcp-egress` can tell, that the name cannot be looked up or is not public).
  `docker/mcp/fetch/fetch_limits.py` limits what one page can take: 5 MB (after
  decompression; 512 KB for `robots.txt`), 30 seconds for the answer and 25 seconds to
  turn HTML into text (enough for 1 to 2 MB of ordinary HTML). A page above that is a fetch error that says so. For a page
  that is too large or too odd to turn into text, `raw=true` returns the HTML.
- `mcp-browser`: Chromium is forced through `docker/mcp/browser/egress-proxy.mjs`
  (loopback port 3104 inside the container; `--proxy-server` and
  `--proxy-bypass` are appended after the compose options). Page loads,
  fetch/XHR, redirects, https and WebSockets all go through it. A refused
  `http://` page shows "Blocked by the mcp-browser egress policy (#272)"; a
  refused `https://` page fails with `ERR_TUNNEL_CONNECTION_FAILED`. The
  container logs each refusal (`mcp-browser egress: refused ...`). A name it cannot
  look up is judged by `mcp-egress` (below), whose refusals say "mcp-egress" and are
  in that container's log.
  `browser_run_code_unsafe` is not offered: it runs code in Playwright's own
  Node process, which does not go through the proxy
  (`docker/mcp/browser/disable-tools.cjs` removes it when the image is built).
  `browser_evaluate` runs in the page and stays. `file://` URLs are refused by
  Playwright MCP itself (no `--allow-unrestricted-file-access`).
  WebRTC's UDP does not go through an HTTP proxy, so it is turned off
  (`docker/mcp/browser/egress-browser.json`, forced on Playwright MCP with
  `--config`; pages that need it, such as video calls, do not work here). For
  the same reason the server refuses to start with another `--config` or
  `PLAYWRIGHT_MCP_CONFIG`: add settings to that file and rebuild.

Consequence: neither server can open pages served on the LAN or by other
containers (a local wiki, Gitea, Grafana). There is no allow-list; use the
service's own client for those.

### The network behind the filters (#68)

The filters run inside the containers they guard, so they do not hold against code
that breaks out of Chromium or the fetch server. The network does:

```
clients --(ai-workstation)--> mcp-relay --(mcp-isolated)--> mcp-browser, mcp-fetch
                                                                  |
internet <--(mcp-outbound)-- mcp-egress <--(mcp-isolated)---------+
```

- `mcp-browser` and `mcp-fetch` are only on `mcp-isolated`, which has no route out:
  not to other containers, the LAN, the internet or the host itself. Outside names
  do not resolve there either.
- `mcp-relay` is on `ai-workstation` under the names `mcp-browser` and `mcp-fetch`,
  so URLs and tokens stay the same. It copies bytes and holds no token. If one of
  the servers is not running, it drops that server's connections. It listens on its
  `ai-workstation` address only, so the servers cannot connect to it.
- `mcp-egress` is the only way out: a proxy that looks up each name itself and
  connects to public addresses only (the code of the browser's filter). It is not on
  `ai-workstation`.

Both are started and updated together with the two servers. If they are missing:
`docker compose -f docker/compose.agentic.yml up -d mcp-browser mcp-fetch`, without
`--no-deps`. `mcp-isolated` uses Docker's isolated gateway mode, which needs
**Docker 28 or newer**. An older one either refuses to create the network or ignores
the setting, and the host then stays reachable from it: `deploy-phase08.sh` stops
there, `start-all.sh` starts the other services without the two, their relay and their
proxy, and `validate-phase13.sh` and `security-hardening-audit.sh` report it. The
host also needs reverse path filtering, which Ubuntu has on
(`sysctl net.ipv4.conf.all.rp_filter` prints 1 or 2).
