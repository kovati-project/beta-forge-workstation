# KOVATI OS — Component Spec 02
## Dashboard
*Landing view · real-time system state at a glance*

## Status as of 2026-12-25 (main 9d704f42)

Compared with `ui/src/pages/Dashboard.jsx`, the components it renders, the polling hooks in `ui/src/hooks/` and the loadout-manager routes they call (`/status`, `/api/metrics/system`, `/api/services`, `/api/activity`). Markers in the text: **[Built]**, **[Changed]**, **[Not built]**, **[Unclear]**. The plan text below is left as written.

| Section | Built | Changed | Not built | Unclear |
|---|---|---|---|---|
| 1. Purpose | 4 | 1 | 0 | 0 |
| 2. Layout | 1 | 0 | 0 | 0 |
| 3. GPU Status Row | 8 | 3 | 0 | 0 |
| 4. Active Loadout Banner | 6 | 2 | 0 | 0 |
| 5. System Metrics Panel | 4 | 1 | 0 | 0 |
| 6. Service Health Grid | 2 | 2 | 0 | 0 |
| 7. Activity Feed | 2 | 2 | 0 | 0 |
| 8. API Dependencies | 5 | 0 | 0 | 0 |
| 9. Empty / Error States | 3 | 0 | 0 | 0 |
| 10. Performance Notes | 3 | 0 | 0 | 0 |
| **Total** | 38 | 11 | 0 | 0 |

Not built as a UI element: nothing. But the activity feed does not get the events the plan lists: the API logs `loadout`, `model`, `service`, `alert` and `alert_notify` events; a normal loadout switch is logged only when services were skipped or the assistant proposed it, and training runs and backups log nothing (no issue). Smaller changes: the feed's tag colours never match an event type, the active loadout banner has no NVLink tag, description or VRAM figure, an idle GPU gets no gray tag, the temperature colours differ, system metrics come from psutil, and the health tiles have their own order.

---

## 1. Purpose

The Dashboard is the default landing view (`/#/dashboard`). An operator opening the UI should immediately understand:

1. The health and load of all four GPUs **[Built]** `ui/src/components/GpuStatusRow.jsx`
2. Which loadout profile is active and for how long **[Built]** `ui/src/components/ActiveLoadoutBanner.jsx`
3. The health status of every service in the stack **[Built]** `ui/src/components/ServiceHealthGrid.jsx`
4. What has happened recently (profile switches, training completions, backup runs) **[Changed]** `ui/src/components/ActivityFeed.jsx` shows `GET /api/activity`, but training and backups log no events, and a switch is logged only when services were skipped or the assistant proposed it (`loadout-manager/main.py`)
5. Key system metrics (CPU, RAM, total VRAM in use, storage) **[Built]** `ui/src/components/SystemMetrics.jsx`

No action is required from the Dashboard — it is read-only except for the "Switch Profile" shortcut button.

---

## 2. Layout

```
┌─────────────────────────────────────────────────────────────┐
│ GPU STATUS ROW (4 cards, equal width, flex)                 │
├─────────────────────────────────────────────────────────────┤
│ ACTIVE LOADOUT BANNER (flex:2) │ SYSTEM METRICS (flex:1)   │
├─────────────────────────────────────────────────────────────┤
│ SERVICE HEALTH GRID (flex:3)   │ ACTIVITY FEED (flex:1)    │
└─────────────────────────────────────────────────────────────┘
```

**[Built]** `ui/src/pages/Dashboard.jsx`

All rows use `display: flex; gap: 12px; flex-wrap: wrap`.

---

## 3. GPU Status Row

Four equal-width cards, one per GPU. Source: `GET /status` every 3s.

### GPU Card Structure

```
┌──────────────────────────────┐
│ [BRIDGE A badge]  top-right  │
│ GPU 0 · bus 0x21     label   │
│ RTX A5500            name    │
│                              │
│ VRAM  ████████░░  21.4/24 GB │
│ Util  █████████░  92%        │
│ Temp              74°C       │
│ Power             198 W      │
│                              │
│ [vllm-pair-a]     tag        │
└──────────────────────────────┘
```

**[Built]** `ui/src/components/GpuCard.jsx` (VRAM is labelled GiB)

**Fields:**
- **NVLink badge** (top-right): `BRIDGE A` or `BRIDGE B` — from `nvlink_bridge` field in `/status` response. 8px, letter-spacing .5px, border `--border2` **[Built]**
- **GPU label**: `GPU {index} · bus {bus_id}` — 10px, `--text3` **[Built]**
- **GPU name**: `RTX A5500` — 11px, font-weight 500, `--text` **[Built]** the `name` of the GPU in `/status` (from NVML) without its `NVIDIA ` prefix, or "Unknown GPU model" when it could not be read
- **VRAM bar**: `VBar` component, pct = `vram_used_gb / vram_total_gb * 100`. Label: `{used} / {total} GB` right-aligned **[Built]**
- **Utilization bar**: `VBar` component, pct = `utilization_pct` **[Built]**
- **Temperature**: No bar. Color: green <60°C, amber 60–75°C, red >75°C **[Changed]** green under 60 °C, plain text from 60 to 75 °C, amber above 75 °C, red above 85 °C (`ui/src/components/GpuCard.jsx`)
- **Power draw**: Watts. Color: always `--text` (no threshold coloring) **[Built]**
- **Active service tag**: `Tag` component. Color: cyan if inference, amber if training, purple if image. Gray/"idle" if `vram_used_gb < 1.0` **[Changed]** no gray "idle" tag; the tag is left out when no service holds the GPU

**Card border state:** **[Built]**
- Default: `border: 1px solid --border`
- GPU claimed by active loadout: `border: 1px solid --cyan`
- GPU temp >75°C: `border: 1px solid --amber` (overrides cyan)
- GPU temp >85°C: `border: 1px solid --red`

**VBar variant rules:** **[Changed]** VRAM bar is cyan, amber above 75 °C, green under 1 GiB used; whether the active loadout claims the GPU is not used
- VRAM bar: cyan if claimed by active profile, green if idle (<5% used), amber if temp >75°C
- Util bar: cyan if >20%, green if ≤20%

---

## 4. Active Loadout Banner

Source: `activeProfile`, `switching`, `lastSwitched`, `runningServices` from AppContext.

```
┌────────────────────────────────────────────────────────┐
│ ACTIVE LOADOUT                                         │
│                                                        │
│  inference-pair-a          [NVLink A · GPU 0+3]       │
│  Tensor-parallel 32B–40B · 48 GB · switched 2h 14m ago│
│                                                        │
│  [vllm-pair-a] [ollama]   ← running service tags      │
│                                                        │
│  [Switch Profile →]  [Stop All]                       │
└────────────────────────────────────────────────────────┘
```

**[Changed]** `ui/src/components/ActiveLoadoutBanner.jsx` shows no NVLink/GPU tag; skipped services and the last switch error are shown under the tags.

**Profile name**: 20px, font-weight 600, `--cyan` **[Built]**

**Sub-line** format: `{description} · {vram} GB claimed · switched {time} ago` **[Changed]** only "switched {time} ago"; no description or VRAM
- Time formatting: `{N}m ago` if <60min, `{N}h {M}m ago` if <24h, `{N}d ago` if ≥24h

**Switching state**: When `switching: true`, replace content with:
```
┌────────────────────────────────────────────────────────┐
│ ⟳  SWITCHING PROFILE                                   │
│ stopping services → draining VRAM → starting services  │
│ [████████░░░░░░░░░░░░] animated progress bar           │
└────────────────────────────────────────────────────────┘
```

**[Built]** the text is the step `/status` reports (`ui/src/utils/switchPhase.js`), with the target loadout name.
Background pulses with `animation: borderPulse 1s ease-in-out infinite` on the panel border. **[Built]** `ui/src/components/ActiveLoadoutBanner.css`

**Running service tags**: One `Tag variant="cyan"` per service in `runningServices` array. **[Built]**

**Buttons:**
- "Switch Profile →" (`Btn variant="cyan"`) → navigates to `/#/loadout` **[Built]** labelled "Switch Loadout →"
- "Stop All" (`Btn variant="red"`) → calls `POST /stop`, shows confirmation dialog first **[Built]**

---

## 5. System Metrics Panel

Source: `GET /api/metrics/system` (Prometheus, 10s poll). **[Changed]** polled every 10 s (`ui/src/hooks/useSystemMetrics.js`), but the route reads the host with psutil, not Prometheus

Four metric cards in a 2×2 grid:

| Metric | Value | Color |
|--------|-------|-------|
| CPU Load | % across all cores | red if >90%, amber if >70%, cyan otherwise **[Built]** `ui/src/components/SystemMetrics.jsx` |
| RAM | Used GB (e.g. "468 GB") | green if <80% used **[Built]** |
| VRAM Used | Total GB across all GPUs | cyan **[Built]** labelled GiB |
| Data Storage | TB used | amber if >80% **[Built]** |

Each card:
```
┌──────────────┐
│     94%      │  ← big-num: 28px, font-weight 600
│   CPU Load   │  ← big-label: 10px, --text3
└──────────────┘
```

---

## 6. Service Health Grid

Source: `services` from AppContext (`GET /api/services` every 10s).

A CSS grid of small service tiles: `grid-template-columns: repeat(auto-fill, minmax(100px, 1fr))`. **[Built]** `ui/src/components/ServiceHealthGrid.jsx` (min 112px)

25+ tiles, one per service in the catalog. Each tile:

```
● vllm-pair-a   ← dot + name (10px bold)
  :8000         ← port (9px --text3)
```

**Dot colors:** green = running/healthy, amber = degraded/starting, red = stopped/error, gray = disabled **[Changed]** a stopped service is gray, not red (`ui/src/utils/statusColor.js`); red is for error, dead and unhealthy, and gray also marks a service opted out with `DISABLED_SERVICES`

**Clicking a tile** navigates to `/#/tools` and scrolls to that service's card. Implement via URL state: `/#/tools?focus=vllm-pair-a`. **[Built]** read in `ui/src/components/ServiceCard.jsx`

**Hover:** background `--surface3`, border `--border2`

**Tile order:** Grouped by category (inference first, then image, training, agentic, etc.) — same order as the Tools panel accordion. **[Changed]** grouped by category, but by the map in `ui/src/components/ServiceHealthGrid.jsx`, not the Tools order; services missing from that map (n8n, InvokeAI and the MCP servers, for example) come last

---

## 7. Activity Feed

Source: `GET /api/activity` — last 10 events, newest first. Polled every 30s. **[Built]** `ui/src/hooks/useActivity.js`, `loadout-manager/api/activity.py` (kept on disk across restarts)

```
┌──────────────────────────────────────────┐
│ ACTIVITY                                 │
│                                          │
│ 14:22  [SWITCH]  → inference-pair-a     │
│ 11:08  [BACKUP]  Completed · 42 GB       │
│ 09:34  [TRAIN]   img-lora done (1000 st) │
│ 08:12  [RESTART] comfyui OOM recovery    │
│ Yest   [TRAIN]   Qwen2.5-7B epoch 3/3   │
│ Yest   [SWITCH]  → training-lora-text   │
│ 2d     [UPDATE]  vllm → 0.9.1           │
└──────────────────────────────────────────┘
```

**Timestamp format:** **[Built]**
- <1h ago: `HH:MM`
- 1–24h ago: `HH:MM` (same day)
- Yesterday: `Yest`
- Older: `{N}d`

**Event type tags:** `Tag` component, 9px **[Changed]** `ui/src/components/ActivityFeed.jsx` colours only these names, and the API never sends them, so every event gets the default tag
- SWITCH → `tag-cyan`
- BACKUP → `tag-green`
- TRAIN → `tag-amber`
- UPDATE → `tag-green`
- RESTART → `tag-gray`
- ERROR → `tag-red`

**Backend event schema:** **[Changed]** `ts`, `type` and `detail` as planned, but `type` is `loadout`, `model`, `service`, `alert` or `alert_notify` (`loadout-manager/api/activity.py`)
```json
{
  "events": [
    {
      "ts": 1748010121.0,
      "type": "SWITCH",
      "detail": "→ inference-pair-a"
    }
  ]
}
```

---

## 8. API Dependencies

| Data | Source | Poll Interval |
|------|--------|---------------|
| GPU cards | `GET /status` | 3s (1s during switch) **[Built]** |
| Active loadout banner | `GET /status` | 3s **[Built]** |
| System metrics | `GET /api/metrics/system` | 10s **[Built]** |
| Service health grid | `GET /api/services` | 10s **[Built]** |
| Activity feed | `GET /api/activity` | 30s **[Built]** |

---

## 9. Empty / Error States

**No profile active:** Loadout banner shows "No active profile — select a loadout to begin" with a large "Go to Loadout" button. **[Built]**

**API unreachable:** All data panels show a `--red` bordered inline error: `⚠ API unreachable — retrying…`. Do not crash the page. **[Built]** metrics and activity show that text; GPU and loadout panels say the last reading is shown (`ui/src/components/Unavailable.jsx`)

**GPU data missing:** Show skeleton bars (CSS animated gray bars) until first successful `/status` poll. **[Built]**

---

## 10. Performance Notes

- Dashboard is the most polling-intensive page. All intervals must be cleared on component unmount to avoid ghost polling from React strict mode double-render. **[Built]** `ui/src/hooks/usePoll.js`
- Service tiles are rendered from `Object.entries(services)` — memoize with `useMemo` keyed on service count + health fingerprint to avoid 25-tile re-renders on every 10s poll. **[Built]** `useMemo` on the services object
- GPU cards should use `React.memo` — they re-render on every 3s poll. **[Built]**
