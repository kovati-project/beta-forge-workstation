# KOVATI OS — Component Spec 04
## Tools Panel
*Service catalog · accordion groups · per-service card with controls*

## Status as of 2026-12-25 (main 9d704f42)

Compared with `ui/src/pages/Tools.jsx`, `ui/src/components/ServiceGroup.jsx`, `ui/src/components/ServiceCard.jsx`, `ui/src/utils/serviceRegistry.js` and the routes in `loadout-manager/api/services.py`. Markers in the text: **[Built]**, **[Changed]**, **[Not built]**, **[Unclear]**. The plan text below is left as written. Not in this plan but built since: a Restart button (`POST /api/operations/restart-service`), live log streaming and log export on the card.

| Section | Built | Changed | Not built | Unclear |
|---|---|---|---|---|
| 1. Purpose | 4 | 1 | 0 | 0 |
| 2. Layout | 1 | 1 | 0 | 0 |
| 3. Accordion Groups | 7 | 4 | 0 | 0 |
| 4. Service Card (Collapsed) | 7 | 2 | 0 | 0 |
| 5. Loadout Dependency Warning | 0 | 2 | 0 | 0 |
| 6. Service Card (Expanded) | 3 | 1 | 4 | 0 |
| 7. Toggle Behavior | 2 | 1 | 0 | 0 |
| 8. Focus Behavior | 1 | 1 | 0 | 0 |
| 9. Service Data Schema | 0 | 1 | 0 | 0 |
| 10. API Dependencies | 3 | 2 | 0 | 0 |
| 11. Performance | 3 | 0 | 0 | 0 |
| **Total** | 31 | 16 | 4 | 0 |

Not built: per-container CPU and memory on the expanded card (#20, closed without a fix), log level colours, and the "View full logs" link to Monitor (no issue). Changed from the plan: there is no "managed by loadout" lock; `GET /api/services` sends `managed_by_loadout` and the card shows "Part of loadout <name>" while the switch keeps working (#705, PR #716).

---

## 1. Purpose

The Tools panel is the operator's complete inventory of every container in the stack. It provides:

- Status visibility for all 30+ services **[Built]** `ui/src/pages/Tools.jsx`
- Start/stop control for individual services (within loadout constraints) **[Built]** `ui/src/utils/serviceActions.js`; a Restart button was added too
- Quick-launch to each service's native UI **[Built]**
- Expandable detail view (image, uptime, resource usage, log tail) **[Built]** `ui/src/components/ServiceCard.jsx` (no resource usage, see section 6)
- Loadout dependency warnings (prevents accidental disruption) **[Changed]** see section 5

---

## 2. Layout

```
┌─────────────────────────────────────────────────────────┐
│ PANEL HEADER: "Service Catalog" · "9 groups · 30 svcs" │
├─────────────────────────────────────────────────────────┤
│ [▸ Text Inference]    ← accordion header (clickable)    │
│   vllm-pair-a  ●running  :8000  [GPU0+3]  [Open↗][▲]  │
│   ollama       ●running  :11434 [GPU0]    [Open↗][▲]  │
│   vllm-pair-b  ○stopped  :8001  [GPU1+2]  [Open↗][▲]  │
│   vllm-4gpu    ○stopped  :8002  [GPU0-3]  [Open↗][▲]  │
│                                                         │
│ [▸ Image Studio]                                        │
│   comfyui      ⚠degraded :8188  [GPU0]    [Open↗][▲]  │
│   ...                                                   │
└─────────────────────────────────────────────────────────┘
```

**[Built]** `ui/src/pages/Tools.jsx`, `ui/src/components/ServiceGroup.jsx`

URL parameter: `/#/tools?focus={service_name}` scrolls and highlights the named service card on mount (used by Dashboard service grid clicks). **[Changed]** scrolls to the card and expands it; no highlight

---

## 3. Accordion Groups

Nine groups, all expanded by default. Clicking a group header collapses/expands. **[Changed]** ten groups (Dify has its own) plus "Other" for any service not listed, in `ui/src/utils/serviceRegistry.js`; all expanded by default

| # | Group Name | Services |
|---|-----------|---------|
| 1 | Text Inference | Ollama, vLLM Pair A, vLLM Pair B, vLLM 4-GPU **[Changed]** no Ollama; vLLM embed and the huihui models added |
| 2 | Image Studio | ComfyUI, InvokeAI, Real-ESRGAN, Rembg **[Changed]** no Real-ESRGAN |
| 3 | Training | Kohya_ss, Axolotl, Unsloth, Label Studio, JupyterLab **[Built]** |
| 4 | Agentic & Workflow | n8n, Dify, OpenHands, MCP Filesystem, MCP Browser, MCP Code-Exec, MCP Fetch **[Changed]** Dify's nine containers are their own group (#515) |
| 5 | Voice I/O | Faster-Whisper STT, Piper TTS **[Built]**, plus `piper-openai` |
| 6 | Chat UI | Open WebUI, SearXNG **[Built]** |
| 7 | Storage & Vector | MinIO, Qdrant, PostgreSQL, Langfuse **[Built]** |
| 8 | Observability | Prometheus, Grafana, DCGM Exporter, Node Exporter, cAdvisor **[Built]**, plus Alertmanager |
| 9 | Auth & Security | Authentik **[Built]**, with its worker and database |

**Accordion header:** **[Built]**
- 10px, `--text2`, font-weight 500, all-caps, letter-spacing .5px
- Arrow glyph: `▸` collapsed, `▾` expanded
- Background `--surface`, border `1px solid --border`, border-radius 4px
- Hover: background `--surface2`

---

## 4. Service Card (Collapsed)

One row per service. `display: flex; align-items: center; gap: 10px;`

```
[dot] [name        ] [port ] [gpuTags] [loadout?] [Open↗] [toggle] [▸]
```

| Element | Details |
|---------|---------|
| Status dot | `DotStatus` component — green/amber/red/gray **[Built]** |
| Service name | 11px, font-weight 500, `--text`, flex:1, min-width 0, truncate **[Built]** |
| Port badge | `:8000` — 9px, `--text3`, background `--surface3`, padding 1px 6px **[Built]** |
| GPU tags | `Tag variant="cyan"` per GPU, e.g. `GPU0`, `GPU3` — only for GPU-consuming services **[Built]** |
| Status tag | `Tag` — green "running", amber "starting/degraded", red "error/stopped", gray "disabled" **[Changed]** a stopped service is gray, not red (`ui/src/utils/statusColor.js`); the tag also has a status detail and SYSTEM, BATCH, LOGS ONLY and OPTED OUT badges |
| Open button | `Btn variant="gray" size="sm"` → `window.open(serviceUrl, '_blank')` **[Built]** |
| Toggle | `Toggle` component — start/stop container **[Built]** |
| Expand chevron | `▸` / `▾` — toggles detail view **[Built]** |

**Service URLs** (hardcoded map, not from API): **[Changed]** still a hardcoded map (`SERVICE_URLS` in `ui/src/utils/serviceRegistry.js`), but most entries are Caddy paths under `https://ai.local/`, not host and port
```js
const SERVICE_URLS = {
  'vllm-pair-a':  'http://{host}:8000',
  'ollama':       'http://{host}:11434',
  'comfyui':      'http://{host}:8188',
  'invokeai':     'http://{host}:9090',
  'n8n':          'http://{host}:5678',
  'grafana':      'http://{host}:3001',
  'open-webui':   'http://{host}:3000',
  'jupyterlab':   'http://{host}:8888',
  'langfuse':     'http://{host}:3002',
  'prometheus':   'http://{host}:9091',
  'minio-console':'http://{host}:9001',
  'authentik':    'http://{host}:9080',
  // ... etc
};
// {host} resolved from window.location.hostname at runtime
```

---

## 5. Loadout Dependency Warning

When a service is part of the currently active loadout profile, its toggle is **disabled** and shows a tooltip: **[Changed]** the toggle is not disabled and there is no tint: the card shows a muted line, "Part of loadout <name>", tied to the switch with `aria-describedby` (`ui/src/components/ServiceCard.jsx`). The backend refuses to start a GPU service outside the active loadout (`_gpu_gate` in `loadout-manager/api/services.py`). #705, PR #716

```
Managed by loadout [inference-pair-a]
Switch profile to change
```

The toggle renders with `disabled` attribute and `cursor: not-allowed`. The row background gets a subtle `--cyan-dim` tint to indicate it's under profile control.

Determination: A service is "managed" if its name appears in `runningServices` from `/status` AND is listed in the active profile's `services` array from `/loadouts`. **[Changed]** `GET /api/services` sends `managed_by_loadout`: the active loadout's name when its profile `services` include the service, null with no active loadout, during a switch, or when the loadouts cannot be read (`_active_loadout_members` in `loadout-manager/api/services.py`)

---

## 6. Service Card (Expanded)

Clicking the `▸` chevron expands an additional detail section below the main row, within the same card.

```
┌──────────────────────────────────────────────────────────┐
│ [● vllm-pair-a  :8000  GPU0+3  running  [Open↗] [▲] ■  │
├──────────────────────────────────────────────────────────┤
│  Image:   vllm/vllm-openai:v0.9.1                       │
│  Uptime:  2h 14m                                         │
│  CPU:     12.4%    Memory: 2.1 GB                        │
│                                                          │
│  Recent logs:                                            │
│  14:28:33 [INFO]  POST /v1/chat/completions 200 · 1.24s  │
│  14:27:51 [INFO]  POST /v1/chat/completions 200 · 2.18s  │
│  14:26:12 [WARN]  kv cache util 94%                      │
└──────────────────────────────────────────────────────────┘
```

**[Built]** `ServiceCardExpanded` in `ui/src/components/ServiceCard.jsx`

**Expanded fields:**
- **Image**: full Docker image tag from `GET /api/services/{name}` **[Built]** read from the `GET /api/services` list
- **Uptime**: formatted duration since container start **[Built]**
- **CPU %**: from cAdvisor via Prometheus **[Not built]** the API sends no CPU figure and the card has no CPU row (#20, closed without a fix)
- **Memory**: container memory usage in GB **[Not built]** not sent by the API (#20)
- **Log tail**: last 3 lines from `GET /api/services/{name}/logs?n=3` **[Changed]** the last 100 lines, then a live SSE stream (`/logs/stream?tail=100`), with an Export button

**Log display:** **[Not built]** lines are plain monospace on `--bg-deep`; no level colours (no issue)
- `font-family: --mono`, 10px
- Timestamp: `--text3`
- `[INFO]`: `--cyan`
- `[WARN]`: `--amber`
- `[ERROR]`: `--red`
- Background: `#070b1c` (darker than `--bg`)
- Max 3 lines. "View full logs →" link navigates to Monitor panel, pre-selecting this service. **[Not built]** no link to Monitor; no issue

---

## 7. Toggle Behavior

**When toggling ON** (starting a stopped service): **[Built]** pending status in `ui/src/context/appReducer.js`; a failure is shown at the top of the page, not under the card
1. Optimistic UI: toggle moves to ON, status tag changes to amber "starting"
2. `POST /api/services/{name}/start`
3. Poll `GET /api/services` — when service appears as running, update to green
4. If start fails: revert toggle, show inline error below the card

**When toggling OFF** (stopping a running service): **[Built]** a confirmation is asked before every stop
1. Show confirmation if service has active connections or is GPU-consuming:
   - `"Stop {name}? This will interrupt active requests."`
2. `POST /api/services/{name}/stop`
3. Optimistic: toggle moves to OFF, status tag → gray "stopping"
4. Poll for confirmation

**When managed by loadout** (toggle disabled): **[Changed]** never shown, see section 5
- No action on click
- Tooltip explains why
- Cursor: `not-allowed`

---

## 8. Focus Behavior (from Dashboard)

When navigating from Dashboard tile click (`/#/tools?focus=comfyui`):

```js
useEffect(() => {
  const focus = new URLSearchParams(location.search).get('focus');
  if (focus) {
    // Small delay for render
    setTimeout(() => {
      const el = document.getElementById(`svc-${focus}`);
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' });
        el.style.outline = `2px solid var(--cyan)`;
        setTimeout(() => el.style.outline = '', 2000);
      }
    }, 100);
  }
}, []);
```

**[Changed]** `ui/src/components/ServiceCard.jsx` reads `focus` with `useSearchParams` and scrolls the card into view; there is no outline flash.

The focused service card also auto-expands its detail section. **[Built]**

---

## 9. Service Data Schema

```json
{
  "services": {
    "vllm-pair-a": {
      "status": "running",
      "port": 8000,
      "gpus": [0, 3],
      "image": "vllm/vllm-openai:v0.9.1",
      "uptime_seconds": 8040,
      "cpu_pct": 12.4,
      "mem_gb": 2.1,
      "managed_by_loadout": "inference-pair-a",
      "compose_file": "compose.inference.yml"
    }
  }
}
```

**[Changed]** `GET /api/services` (`loadout-manager/api/services.py`) has no `cpu_pct` or `mem_gb`; it adds `status_detail`, `log_only_reason`, `disabled_reason`, `container`, `gpu`, `database` and, since #705, `managed_by_loadout` (null unless the active loadout includes the service). `loadout-manager/tests/test_ui_service_fields.py` checks that the UI reads no field the API does not send.

---

## 10. API Dependencies

| Data | Endpoint | Frequency |
|------|----------|-----------|
| Service statuses | `GET /api/services` | 10s **[Built]** |
| Service detail | `GET /api/services/{name}` | On expand **[Changed]** the route exists; the card uses the list instead |
| Log tail | `GET /api/services/{name}/logs?n=3` | On expand **[Changed]** `n=100`, then `/logs/stream` |
| Start | `POST /api/services/{name}/start` | On toggle **[Built]** |
| Stop | `POST /api/services/{name}/stop` | On toggle **[Built]** |

---

## 11. Performance

- All accordion groups render lazily — detail rows for collapsed groups are not in the DOM **[Built]**
- Service cards use `React.memo` to prevent re-renders when their individual service data has not changed **[Built]**
- Log tail is fetched on expand, not on load — do not batch-fetch all 30 service log tails on mount **[Built]**
