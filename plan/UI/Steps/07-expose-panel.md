# KOVATI OS — Component Spec 07
## Expose Panel
*OpenAI-compatible endpoints · MCP servers · API key management · external access*

## Status as of 2026-12-25 (main 9d704f42)

Compared with `ui/src/` (router in `ui/src/App.jsx`, `ui/src/pages/Expose.jsx`, its four section components, `ui/src/utils/exposeAPI.js`) and the loadout-manager routes in `loadout-manager/api/`. All four sections were built. Since the security work the model servers and MCP servers are not published on the LAN (#138, #164, #213), so the connection details differ, API key scopes are admin or read-only (#269), and External Access is a read-only view of Caddy's routes (#171). Markers in the text: **[Built]**, **[Changed]**, **[Not built]**, **[Unclear]**. The plan text below is left as written.

| Section | Built | Changed | Not built | Unclear |
|---|---|---|---|---|
| 2. Layout | 1 | 0 | 0 | 0 |
| 3. OpenAI-compatible endpoints | 4 | 2 | 0 | 0 |
| 4. MCP servers | 3 | 2 | 0 | 0 |
| 5. API keys | 4 | 1 | 0 | 0 |
| 6. External access | 1 | 1 | 3 | 0 |
| 7. API dependencies | 6 | 0 | 1 | 0 |
| 8. Security notes | 1 | 2 | 0 | 0 |
| **Total** | 20 | 8 | 4 | 0 |

Not built:
- Turning a Caddy route on or off from the UI (`PATCH /api/network/routes/{service}`), the warning when an inference route is exposed without a key, and the appliance-mode read-only state. Routes are changed by editing the Caddyfile (#171 made the section read-only). No issue.

---

> **Design spec, not the current API** (checked 2026-12-25):
> Caddy routes are read-only; `PATCH /api/network/routes/{service}`
> was not built.
> See [Routes as built](10-backend-api.md#routes-as-built).

## 1. Purpose

The Expose panel manages all outward-facing surface area of the platform: which inference endpoints are reachable, how Claude Desktop / Claude Code connect to the MCP servers, which services are reverse-proxied beyond localhost, and which API tokens are active.

This is the panel an operator uses after setting up a new client (a new laptop, a new Claude Desktop install, a remote developer) — they copy connection strings and tokens from here.

---

## 2. Layout

```
┌─────────────────────────────────────────────────────────┐
│ OpenAI-Compatible Endpoints                             │
├─────────────────────────────────────────────────────────┤
│ MCP Servers                                             │
├─────────────────────────────────────────────────────────┤
│ API Keys                                                │
├─────────────────────────────────────────────────────────┤
│ External Access (Caddy routing)                         │
└─────────────────────────────────────────────────────────┘
```

All four sections always visible (no tabs). Each is a `Panel` component. **[Built]** `ui/src/pages/Expose.jsx`

---

## 3. OpenAI-Compatible Endpoints

Source: `GET /api/services` (status) + static port map. **[Built]** the app's shared services poll (#287) and a fixed list, `ui/src/components/OpenAIEndpointsSection.jsx`

```
┌──────────────────────────────────────────────────────────────┐
│ OpenAI-Compatible Endpoints                                  │
│                                                              │
│ Service       │ Base URL                   │ Status │ Copy   │
├──────────────────────────────────────────────────────────────┤
│ vllm-pair-a   │ http://host:8000/v1         │ ●run   │ [📋]  │
│ ollama        │ http://host:11434/v1        │ ●run   │ [📋]  │
│ vllm-pair-b   │ http://host:8001/v1         │ ○stop  │ [📋]  │
│ vllm-4gpu     │ http://host:8002/v1         │ ○stop  │ [📋]  │
│ whisper-stt   │ http://host:9099/v1/audio   │ ●run   │ [📋]  │
│ piper-tts     │ http://host:5000/v1/audio/speech │ ●run │ [📋]│
└──────────────────────────────────────────────────────────────┘
```

**[Changed]** no Ollama (replaced by vLLM, PR #115); the list has every vLLM server (`vllm-4gpu`, `vllm-embed`, the pairs and the huihui servers) and `whisper-stt`; `piper-tts` is not listed.

**`{host}`** is resolved at render time from `window.location.hostname`. The displayed URL is always the LAN IP or hostname the operator used to reach the UI (correct for LAN access), not `localhost`. **[Changed]** the vLLM ports are bound to loopback (#213), so the table shows `http://localhost:<port>` for use on the workstation, and LAN clients get one base URL, `https://ai.local/v1` through Caddy, with an API key.

**Status indicator:** `DotStatus` + `Tag variant` (green "running", gray "stopped"). **[Built]**

**Copy button:** Copies the full base URL to clipboard. On success: button text changes to "✓ copied" for 2 seconds, then reverts. Uses `navigator.clipboard.writeText()`. **[Built]** through `ui/src/utils/clipboard.js`, which falls back over plain HTTP and says when it could not copy

**No start/stop controls here** — that is the Tools panel's responsibility. **[Built]**

---

## 4. MCP Servers

Source: `GET /api/services` for status + static MCP config.

```
┌──────────────────────────────────────────────────────────────┐
│ MCP Servers   MCP spec 2025-03 · streamable_http             │
│                                                              │
│ ● mcp-filesystem  :3100                                      │
│   {"type":"streamable_http","url":"http://host:3100/mcp"}   │
│   Role: Read/write /data/ directory tree                     │
│   [Copy Connection String] [Test Connection] [●/○ toggle]   │
│                                                              │
│ ● mcp-browser     :3101                                      │
│   {"type":"streamable_http","url":"http://host:3101/mcp"}   │
│   Role: Playwright headless browsing                         │
│   [Copy Connection String] [Test Connection] [●/○ toggle]   │
│                                                              │
│ ● mcp-code-exec   :3102                                      │
│   {"type":"streamable_http","url":"http://host:3102/mcp"}   │
│   Role: Sandboxed Python/shell execution                     │
│   [Copy Connection String] [Test Connection] [●/○ toggle]   │
│                                                              │
│ ● mcp-fetch       :3103                                      │
│   {"type":"streamable_http","url":"http://host:3103/mcp"}   │
│   Role: HTTP fetch and web scraping                          │
│   [Copy Connection String] [Test Connection] [●/○ toggle]   │
└──────────────────────────────────────────────────────────────┘
```

### MCP Server Card Structure

Per server, laid out as a stacked group (not a table row — too much info): **[Built]** `ui/src/components/MCPServersSection.jsx` (status from `GET /api/services`, the four servers and their roles fixed in the component)

```
[dot] mcp-filesystem    :3100
{"type":"streamable_http","url":"http://10.0.0.5:3100/mcp"}
Role: Read/write /data/ directory tree
[Copy] [Test] [toggle]
```

**Connection string display:**
- `font-family: --mono`, 10px, `--text3`, truncated with ellipsis if too long
- Full string visible on hover (tooltip)
- Copy button copies the full JSON object: `{"type":"streamable_http","url":"http://{host}:{port}/mcp"}` **[Changed]** the MCP servers are not published on the host (#138, #164): the URL uses the container name (`http://mcp-filesystem:3100/mcp`) and the entry has an `Authorization: Bearer` header naming the server's token variable in `docker/.env`, never the token; its type is `http`, as Claude Code's `.mcp.json` names it

**Test Connection button:**
- `POST /api/mcp/{name}/test`
- Sends a ping/capabilities request to the MCP server
- Shows inline result: `✓ connected — 4 tools available` or `✗ error: connection refused`
- Result persists for 10 seconds, then fades **[Changed]** the UI calls `POST /api/mcp/test?name=` (the planned `POST /api/mcp/{name}/test` also exists); success shows the API's message, "<server>: N tools" (`loadout-manager/api/mcp.py`), with "up on port N" only as a fallback; the result is cleared after 10 s

**Toggle (enable/disable):**
- Calls `POST /api/services/{name}/start` or `/stop`
- Same behavior as Tools panel toggle **[Built]** stopping asks first (#270); an opted-out server cannot be started

### Claude Desktop Config Export

Button at bottom of MCP section: **"Export claude_desktop_config.json"**

Generates and downloads a `claude_desktop_config.json` file with all enabled MCP servers:
```json
{
  "mcpServers": {
    "kovati-filesystem": {
      "type": "streamable_http",
      "url": "http://10.0.0.5:3100/mcp"
    },
    "kovati-browser": {
      "type": "streamable_http",
      "url": "http://10.0.0.5:3101/mcp"
    }
  }
}
```

Only includes enabled (running) MCP servers. Filename: `kovati-mcp-config-{date}.json`. **[Built]** entries carry the container-name URL and token placeholder described above. **[Changed]** they are for Claude Code's `.mcp.json` (type `http`, button **"Export config for Claude Code (.mcp.json)"**): Claude Desktop cannot use them, its config file only starts programs on the same computer

---

## 5. API Keys

Named bearer tokens for external API access when Authentik forward-auth is in use.

Source: `GET /api/keys` — returns names, scopes, metadata (never values after creation). **[Built]** `ui/src/components/APIKeysSection.jsx`, `loadout-manager/api/keys.py`

```
┌──────────────────────────────────────────────────────────────┐
│ API Keys                                [+ Create New Key]   │
│                                                              │
│ Name           │ Scope         │ Created  │ Last Used │ Act  │
├──────────────────────────────────────────────────────────────┤
│ laptop-kasemo  │ vllm-pair-a   │ Jan 10   │ 2h ago    │[Rev] │
│ n8n-internal   │ all-inference │ Dec 15   │ 4d ago    │[Rev] │
│ ci-pipeline    │ ollama        │ Nov 30   │ Never     │[Rev] │
└──────────────────────────────────────────────────────────────┘
```

**[Built]** the table has these columns.

**"+ Create New Key" button:** Opens a modal:
```
Key name: [____________]
Scope:    [All Inference ▾] / [vllm-pair-a] / [ollama] / [custom...]
          
[Generate Key]
```

**[Changed]** the scope is "admin" or "read-only" access to this API (`ui/src/utils/keyScopes.js`, #269); model servers take no keys. The UI creates the key with `POST /api/keys/generate`.

On generate: `POST /api/keys` → modal shows the generated token **once**:
```
⚠ Copy this token now — it will not be shown again.
sk-kovati-xxxxxxxxxxxxxxxxxxxx
[Copy Token] [Close]
```

**[Built]**

**Revoke button:** `DELETE /api/keys/{name}` — confirmation dialog first. **[Built]** While sign-in is on the API refuses (409) the last admin key, except to an Authentik admin.

---

## 6. External Access (Caddy Routing)

Source: `GET /api/network` — returns current Caddy reverse proxy routes. **[Built]** the Caddy status line, `ui/src/components/ExternalAccessSection.jsx`

```
┌──────────────────────────────────────────────────────────────┐
│ External Access                                              │
│ Caddy reverse proxy: ● running                               │
│                                                              │
│ Service       │ External Path          │ Exposed │ Toggle    │
├──────────────────────────────────────────────────────────────┤
│ open-webui    │ https://host/webui/    │ ●yes     │ [●/○]    │
│ n8n           │ https://host/n8n/      │ ●yes     │ [●/○]    │
│ vllm-pair-a   │ https://host/v1/       │ ○no      │ [●/○]    │
│ grafana       │ https://host/grafana/  │ ○no      │ [●/○]    │
└──────────────────────────────────────────────────────────────┘
│ ⚠ Exposing inference endpoints externally requires API key auth│
└──────────────────────────────────────────────────────────────┘
```

**[Changed]** a read-only table of the routes Caddy is configured with (Host, Path, Target, Sign-in); to change one, edit the Caddyfile (#171).

**Toggle action:** `PATCH /api/network/routes/{service}` with `{exposed: true/false}` — triggers Caddy config update + reload. Does not restart the service itself. **[Not built]** no route, no toggle; no issue

**Warning banner:** If vllm or ollama is toggled to exposed without an API key on that scope: show amber warning inline. **[Not built]**

**Appliance Mode restriction:** In appliance mode, this section is read-only. Toggles show `disabled`. "Managed by administrator" tooltip. **[Not built]** (the section is read-only in every mode)

---

## 7. API Dependencies

| Data | Endpoint | Method | Notes |
|------|----------|--------|-------|
| Service status | `GET /api/services` | GET | For endpoint status dots **[Built]** |
| API keys list | `GET /api/keys` | GET | Names + metadata only **[Built]** |
| Create key | `POST /api/keys` | POST | Returns token once **[Built]** (the UI uses `POST /api/keys/generate`) |
| Revoke key | `DELETE /api/keys/{name}` | DELETE | **[Built]** |
| MCP test | `POST /api/mcp/{name}/test` | POST | Fires test request **[Built]** (the UI uses `POST /api/mcp/test?name=`) |
| Caddy routes | `GET /api/network` | GET | Route listing **[Built]** `loadout-manager/api/network.py` |
| Update route | `PATCH /api/network/routes/{service}` | PATCH | Toggle exposure **[Not built]** |

---

## 8. Security Notes

- Bearer tokens stored in FastAPI in-memory store (v1) or SQLite (v2). Not in `docker/.env`. **[Changed]** stored as hashes in a JSON file, `/data/loadout-manager/api_keys.json` (`API_KEYS_FILE`)
- Forward-auth via Authentik applies per-service. The "Exposed" toggle in Caddy and the forward-auth policy in Authentik are separate; both must be configured for secure external access.
- The UI never shows secret values (token values, passwords) after initial creation. **[Built]**
- Connection strings include the LAN IP. If accessed via WireGuard, the operator may need to substitute the WireGuard tunnel IP — a note to this effect appears in the MCP section when `window.location.hostname` resolves to a WireGuard IP range. **[Changed]** connection strings use container names, not the LAN IP, so there is no WireGuard note
