# MCP server client access

`mcp-filesystem` (3100), `mcp-browser` (3101), `mcp-code-exec` (3102) and
`mcp-fetch` (3103) are **not published on the host** (#138, #164) and every
request needs `Authorization: Bearer <token>`. Each server has its own token
(#215), so a client that only reads files cannot run code.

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

## Open WebUI

Open WebUI (pinned to `v0.13.5`) is an MCP client itself, over streamable HTTP. It
is on the `ai-workstation` network, so it reaches the servers by container name:
nothing has to be published or opened.

These steps come from the `v0.13.5` source and have not been clicked through on a
running workstation. What was tried, outside Docker: the MCP library that release
pins (`mcp` 2.3.0), against the four servers at the versions pinned here with their
token check, connected, listed the tools and was refused with a wrong token.

Sign in as an Open WebUI admin, open **Admin Settings > Integrations**, and next to
**External Tool Servers** select **+** (Add Connection). Add one connection for
each server you want to use:

| Name and Connection ID | URL | Key: value from `docker/.env` |
|---|---|---|
| `filesystem` | `http://mcp-filesystem:3100/mcp` | `MCP_FILESYSTEM_TOKEN` |
| `fetch` | `http://mcp-fetch:3103/mcp` | `MCP_FETCH_TOKEN` |
| `browser` | `http://mcp-browser:3101/mcp` | `MCP_BROWSER_TOKEN` |
| `code-exec` (only if it runs) | `http://mcp-code-exec:3102/mcp` | `MCP_CODE_EXEC_TOKEN` |

- **Type:** select the word `OpenAPI` so that it changes to `MCP Streamable HTTP`.
- **URL:** as in the table. The servers check the Host header, so an IP address or
  another name is refused.
- **Auth:** `Bearer`, with that server's own token, not `MCP_AUTH_TOKEN`.

Use the check button next to the URL, then **Save**. In a chat, select **+** below
the message box, then **Tools**, and switch on what this chat needs. The model has
to support tool calling; the chat servers in `compose.inference.yml` are started
with it on. Open WebUI opens a new session for every reply, so a page that
`browser` opened in one reply is not open in the next.

Before you use it:

- **Who can use a connection.** A new one has no access rules, and then only admins
  can use it. The access button on the connection grants it to others. Everyone
  granted acts with the same token: through `filesystem` they read all of
  `/data/documents`, `/data/datasets`, `/data/outputs` and `/data/notebooks`, not
  only their own files, and through `code-exec` they run code.
- **Web pages and documents can steer the model.** What a tool returns goes to the
  model, and a page or a file can contain instructions. With `filesystem` switched
  on together with anything that reaches the web, such a page can get the model to
  read your files and send them out in a URL. That means `fetch` and `browser`,
  which refuse private addresses but not public ones, and also Open WebUI's own
  **Web Search**, which this stack offers in every chat. Do not combine them unless
  you accept that.
- **`filesystem` alone is not free of this risk.** A file with such instructions can
  make the model put an image address with your data in it into its answer, and the
  chat page loads images from other sites. Use it with files you trust.
- **The token is stored in Open WebUI's database**, so it is in the backups of that
  volume too. After rotating a token, edit its connection. The `open-webui`
  container is not given the MCP tokens of `docker/.env`.

### Remove the old MCP pipe

The repository used to ship an MCP pipe (`mcp-pipe.py`), to be pasted into Open
WebUI as a Function. It handed each request back and never called a tool, and it is
gone. A pipe you installed is a copy in Open WebUI's database, which no update
touches. Remove it by hand (not tried on a running workstation): as an admin, open
**Admin Panel > Functions**, find it (under the name you gave it; its code starts
with `MCP Tool Bridge`), open its `...` menu and select **Delete**.

## The shared token (`MCP_AUTH_TOKEN`)

On a host that was set up before #215, **the shared token still opens all four
servers**, so that clients holding it keep working. The servers are only
separated once that is switched off. `init-secrets.sh` writes
`MCP_ACCEPT_LEGACY_TOKEN=0` on a fresh install; on an upgraded host, migrate:

1. Give each client the token of the server it uses, one per server:
   `grep '^MCP_FETCH_TOKEN=' docker/.env` (this prints the secret). In Open WebUI,
   put each server's token in its connection ([Open WebUI](#open-webui)).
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

Setting it back to `1` (or removing the line) and recreating restores the old
behaviour. `true`, `yes`, `on` and an empty value count as `1`; any other value
counts as `0`.

`start-all.sh` does not recreate `mcp-code-exec`. If you upgrade without
`update.sh`, recreate it once with the code execution command above; until then
Loadout Manager reports HTTP 401 for it.

## Rotating

Rotate one server's token from the secrets page (or
`POST /api/secrets/MCP_FETCH_TOKEN/rotate`): that server is recreated. Rotating
`MCP_AUTH_TOKEN` recreates all four. Loadout Manager reads the tokens from
`docker/.env` on each probe. Every other client must be updated by hand, a
connection in Open WebUI included.

## Clients to re-point

Before #138 the servers were reachable on the host/LAN without auth, so clients
configured by hand outside this repo now get "connection refused". The in-repo
clients (loadout-manager `/api/mcp/servers`, `validate-phase08.sh`) already use
container names plus the right token.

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
  URL comes back as a fetch error (for most URLs, as the robots.txt fetch
  failing "due to a connection issue").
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
