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

## The shared token (`MCP_AUTH_TOKEN`)

On a host that was set up before #215, **the shared token still opens all four
servers**, so that clients holding it keep working. The servers are only
separated once that is switched off. `init-secrets.sh` writes
`MCP_ACCEPT_LEGACY_TOKEN=0` on a fresh install; on an upgraded host, migrate:

1. Give each client the token of the server it uses, one per server:
   `grep '^MCP_FETCH_TOKEN=' docker/.env`. Open WebUI needs two things: paste
   the current `configs/open-webui/mcp-pipe.py` over the installed pipe, and in
   Admin Settings -> External Tools put each server's token in its connection.
2. Check who still uses the shared token. Each server logs a line per client
   address the first time it sees it (since the server last started):

   ```bash
   for s in mcp-filesystem mcp-browser mcp-code-exec mcp-fetch; do
       echo "== $s"; docker logs "$s" 2>&1 | grep "shared MCP_AUTH_TOKEN"
   done
   ```

3. Set `MCP_ACCEPT_LEGACY_TOKEN=0` in `docker/.env` and recreate the servers:

   ```bash
   docker compose -f docker/compose.agentic.yml up -d mcp-filesystem mcp-browser mcp-fetch
   # only if you run code execution:
   docker compose -f docker/compose.agentic.yml --profile code-exec up -d mcp-code-exec
   ```

Setting it back to `1` (or removing the line) and recreating restores the old
behaviour. Any other value counts as `0`.

`start-all.sh` does not recreate `mcp-code-exec`. If you upgrade without
`update.sh`, recreate it once with the second command above; until then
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

  Never publish on `0.0.0.0` or on a docker0 address. The Host header check
  still applies: only `mcp-browser` also accepts `localhost`/`127.0.0.1`; for
  the others the client must send `Host: mcp-<name>:<port>`.
- Treat a client config that holds a token like `docker/.env`.
