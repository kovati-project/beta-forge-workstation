# KOVATI OS — Component Spec 08
## Monitor Panel
*GPU telemetry · system metrics · LLM traces · log viewer · alerts*

## Status as of 2026-12-25 (main 9d704f42)

Compared with `ui/src/` (router in `ui/src/App.jsx`, `ui/src/pages/Monitor.jsx`, its components and `ui/src/utils/monitorAPI.js`) and the loadout-manager routes in `loadout-manager/api/`. Markers in the text: **[Built]**, **[Changed]**, **[Not built]**, **[Unclear]**. The plan text below is left as written.

The biggest change: Monitor is not one long page but four tabs (Overview, Alerts, Logs, Traces) at `/#/monitor/<tab>`, and GPU and host history come from Prometheus with a time-range selector (#198).

| Section | Built | Changed | Not built | Unclear |
|---|---|---|---|---|
| 2. Layout | 0 | 1 | 0 | 0 |
| 3. Active Alerts Banner | 0 | 1 | 0 | 0 |
| 4. GPU Telemetry | 0 | 5 | 0 | 0 |
| 5. System Metrics | 1 | 1 | 1 | 0 |
| 6. LLM Traces | 3 | 3 | 3 | 0 |
| 7. Container Health | 2 | 0 | 0 | 0 |
| 8. Log Viewer | 6 | 1 | 0 | 0 |
| 9. Alert History | 2 | 1 | 0 | 0 |
| 10. API Dependencies | 4 | 4 | 0 | 0 |
| **Total** | 18 | 17 | 4 | 0 |

Not built:
- Disk I/O and network throughput bars (section 5): no issue.
- Traces "Load More" paging, and the date range and tag filters (section 6): no issue.

---

> **Design spec, not the current API** (checked 2026-12-25):
> GPU history is `/api/metrics/gpu/history` and the trace filters are
> `name`, `start_date` and `min_latency`.
> See [Routes as built](10-backend-api.md#routes-as-built).

## 1. Purpose

The Monitor panel is the operator's observability hub. It aggregates data from four separate sources (pynvml, Prometheus, Langfuse, Docker) into a unified interface. The alert badge on the sidebar nav item is driven by live Prometheus alerts — the Monitor panel is where the operator goes to diagnose and resolve them.

---

## 2. Layout

```
┌─────────────────────────────────────────────────────────┐
│ [Active Alerts banner — shown if alertCount > 0]        │
├─────────────────────────────────────────────────────────┤
│ GPU TELEMETRY                                           │
│ 4-panel VRAM charts + utilization/temp gauges           │
├─────────────────────────────────────────────────────────┤
│ SYSTEM METRICS                                          │
│ CPU heatmap · RAM · Disk I/O · Network                  │
├─────────────────────────────────────────────────────────┤
│ LLM TRACES                  │ CONTAINER HEALTH          │
│ (Langfuse)                  │ (cAdvisor/Prometheus)     │
├─────────────────────────────────────────────────────────┤
│ LOG VIEWER                                              │
│ Container selector · filter · log stream               │
├─────────────────────────────────────────────────────────┤
│ ALERT HISTORY                                           │
└─────────────────────────────────────────────────────────┘
```
**[Changed]** Split into tabs: Overview (alert summary, Hotspots, Resource history, Monitors tiles with container health), Alerts (active, history, alert channels), Logs and Traces, each a route `/#/monitor/<tab>` (#198). `ui/src/pages/Monitor.jsx`

---

## 3. Active Alerts Banner

Shown when `alertCount > 0`. Positioned above all other content, full-width.

```
┌─────────────────────────────────────────────────────────┐
│ ⚠  2 active alerts                                      │
│    GPU0 temp 74°C (warn threshold 70°C)                 │
│    ComfyUI container restarted 3× in 1h                 │
│                                                         │
│    [View Alert History ↓]                               │
└─────────────────────────────────────────────────────────┘
```
**[Changed]** One line on the Overview tab with the count, the alert names and a "View alerts" link to the Alerts tab (`ui/src/components/AlertSummary.jsx`); the full list is on the Alerts tab (`ui/src/components/ActiveAlertsList.jsx`). The Alerts tab link also carries the count badge.

Background: `rgba(255,179,71,0.08)`, border: `rgba(255,179,71,0.3)`, text: `--amber`.

One line per active alert, truncated to 80 chars. "View Alert History" scrolls to the alert history section.

---

## 4. GPU Telemetry

Source: `GET /api/metrics/gpu` — returns 30 minutes of history at 3s resolution. **[Changed]** `GET /api/metrics/gpu` is the live reading only; history is `GET /api/metrics/gpu/history?range=` from Prometheus (#198).

### Chart Layout

```
┌─────────────────┐  ┌─────────────────┐  ┌─────────────────┐  ┌─────────────────┐
│ GPU 0 VRAM      │  │ GPU 3 VRAM      │  │ GPU 1 VRAM      │  │ GPU 2 VRAM      │
│ (cyan active)   │  │ (cyan active)   │  │ (green idle)    │  │ (green idle)    │
│  sparkline      │  │  sparkline      │  │  sparkline      │  │  sparkline      │
└─────────────────┘  └─────────────────┘  └─────────────────┘  └─────────────────┘
```
**[Changed]** One graph per metric (GPU utilization, VRAM used, temperature, power draw), each with every GPU, plus CPU, RAM and storage graphs for the host, under one shared range selector (`ui/src/components/ResourceHistory.jsx`). Active-pair-first ordering was not built.

GPU pairs ordered: active pair first (GPU 0+3 if inference-pair-a), then idle pair. This keeps the interesting data prominent.

### Chart Implementation

Rendered on `<canvas>` elements (no library). Per chart: **[Changed]** drawn as SVG by `ui/src/components/HistoryChart.jsx` (still no chart library).

- **X-axis:** 0 → 30 minutes, no labels (time is implicit)
- **Y-axis:** 0 → 24 GB (fixed, not autoscaled — allows comparison between GPUs)
- **Line:** 1.5px stroke, color matches GPU state (cyan/green/amber)
- **Fill:** Gradient from stroke color at 20% opacity to transparent (below the line)
- **Last value label:** Displayed as text in top-right of chart area: `21.4 GB`
- **Chart size:** 100% width of container, `80px` height

```js
// Chart render function
function renderGpuChart(canvas, data, color, maxGb = 24) {
  const ctx = canvas.getContext('2d');
  const w = canvas.width, h = canvas.height;
  ctx.clearRect(0, 0, w, h);

  const pts = data.map((v, i) => [
    (i / (data.length - 1)) * w,
    h - (v / maxGb) * h
  ]);

  // Fill
  const grad = ctx.createLinearGradient(0, 0, 0, h);
  grad.addColorStop(0, color.replace(')', ', 0.2)').replace('rgb', 'rgba'));
  grad.addColorStop(1, 'transparent');
  ctx.beginPath();
  ctx.moveTo(pts[0][0], h);
  pts.forEach(([x, y]) => ctx.lineTo(x, y));
  ctx.lineTo(pts[pts.length-1][0], h);
  ctx.fillStyle = grad;
  ctx.fill();

  // Line
  ctx.beginPath();
  pts.forEach(([x, y], i) => i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y));
  ctx.strokeStyle = color;
  ctx.lineWidth = 1.5;
  ctx.stroke();
}
```

Charts update every 3s when new `/status` data arrives (append new point, drop oldest). **[Changed]** The history graphs fetch their range again every minute; the live tiles poll `/api/metrics/gpu` every 5 s (`ui/src/hooks/useMonitorLive.js`).

### GPU Gauges (below charts) **[Changed]** Replaced by the Hotspots panel (per-GPU temperature and other readings against their limits, `ui/src/components/Hotspots.jsx`) and the Monitors tiles (per-GPU utilization and VRAM, host CPU and RAM, `ui/src/components/MonitorTiles.jsx`)

Six horizontal gauge bars, two rows × three:

| Gauge | Source | Color |
|-------|--------|-------|
| GPU0 Utilization | `/status` | cyan |
| GPU3 Utilization | `/status` | cyan |
| GPU0 Temperature | `/status` | amber if >60°C, red if >75°C |
| GPU3 Temperature | `/status` | amber/red |
| CPU Load | Prometheus | red if >90%, amber if >70% |
| RAM Used | Prometheus | green |

Each gauge: label (10px `--text3`) + 4px track + fill + numeric value (9px, colored).

---

## 5. System Metrics

Source: `GET /api/metrics/system` (Prometheus HTTP API, 10s refresh). **[Changed]** The route reads the host with psutil, not Prometheus (`loadout-manager/api/metrics.py`); the page polls it every 15 s.

### CPU Heatmap **[Built]** per-core grid with `CPU n: pct%` tooltips in `ui/src/components/Hotspots.jsx` (cores from `cpu_cores`)

32 cores × 2 threads = 64 per-CPU-thread utilization values from Prometheus `node_cpu_seconds_total`.

Displayed as a 64-cell grid (8 cols × 8 rows), each cell colored by utilization:

| Utilization | Color |
|-------------|-------|
| 0–20% | `--surface3` |
| 20–50% | `rgba(0,217,255,0.2)` |
| 50–80% | `--amber` at 60% opacity |
| 80–100% | `--red` |

Tooltip on hover: `CPU {n}: {pct}%`

### System Metric Bars

```
RAM       [████████████████████████░░░░░] 468 / 512 GB  91%
Disk I/O  [██░░░░░░░░░░░░░░░░░░░░░░░░░░] 420 MB/s read  48 MB/s write
Network   [████░░░░░░░░░░░░░░░░░░░░░░░░] 2.4 Gbps rx   180 Mbps tx
```

All use `VBar` component. Disk I/O and network show both read/write or rx/tx as two sub-bars. **[Not built]** No disk I/O or network throughput anywhere; RAM and storage use are in the Monitors tiles and the host history graphs. No issue.

Prometheus queries:
- RAM: `node_memory_MemTotal_bytes - node_memory_MemAvailable_bytes`
- Disk I/O: `rate(node_disk_read_bytes_total{device="sda"}[1m])` and write equivalent
- Network: `rate(node_network_receive_bytes_total{device="eth0"}[1m])` and transmit

---

## 6. LLM Traces

Source: `GET /api/traces` (Langfuse API proxied, paginated).

```
┌──────────────────────────────────────────────────────────────────┐
│ LLM Traces                   Langfuse :3002       [Filter ▾]    │
│                                                                  │
│ Time     │ Model         │ P.tok │ C.tok │ Latency │ Score       │
├──────────────────────────────────────────────────────────────────┤
│ 14:28:04 │ qwen2.5-32b   │ 1,842 │   512 │  1.24s  │ —          │
│ 14:27:51 │ qwen2.5-32b   │ 3,210 │ 1,024 │  2.18s  │ —          │
│ 14:27:20 │ qwen2.5-7b    │   892 │   256 │  0.41s  │ —          │
│ 14:26:44 │ qwen2.5-32b   │12,048 │ 2,048 │  4.92s ⚠│ —          │
└──────────────────────────────────────────────────────────────────┘
│ [Load More]                                 Showing 4 of 248    │
└──────────────────────────────────────────────────────────────────┘
```
**[Built]** Traces tab, `ui/src/components/LLMTracesSection.jsx`: time, name, prompt and completion tokens, latency, number of scores. **[Changed]** Langfuse's list of traces has no model, score value or token counts: the name takes the model's place, and the token columns show a dash.

**[Not built]** "Load More": the list shows one page and "Showing N traces". No issue.

**Latency coloring:** green <2s, amber 2–5s, red >5s. ⚠ glyph added for red rows. **[Built]** (under 2 s is cyan, not green)

**Row click → expand:**
```
┌──────────────────────────────────────────────────────────────────┐
│ ▾ 14:26:44 · qwen2.5-32b · 4.92s                                │
│                                                                  │
│ Prompt (redacted):   [Reveal]                                   │
│ ██████████████████ (1st 20 chars shown, rest blocked)           │
│                                                                  │
│ Completion (redacted): [Reveal]                                 │
│ ██████████████████                                              │
│                                                                  │
│ Metadata: session_id=abc123 · tags=n8n-workflow                 │
└──────────────────────────────────────────────────────────────────┘
```

Prompt/completion redacted by default (privacy-sensitive). "Reveal" button shows full content. "Redact" button re-hides. **[Built]** row expands with prompt, completion and metadata; one Reveal/Redact button covers both

**Filter panel (dropdown):**
- Model: select from list of models seen in traces **[Changed]** a filter by exact trace name (a Langfuse trace has no model)
- Date range: start/end date pickers **[Not built]** no issue (the route takes `start_date`)
- Latency threshold: slider (only show traces above N seconds) **[Changed]** a number input, not a slider
- Tag: text input **[Not built]** no issue

Filters sent as query params to `GET /api/traces?model=&date_from=&latency_min=`. **[Changed]** The route reads `name` (exact match), `start_date` and `min_latency`, and answers 400 to `model` and `status`. The UI sent `latency_min` until #641 fixed it to `min_latency`.

---

## 7. Container Health

Source: cAdvisor via Prometheus, `GET /api/metrics/containers`. **[Built]** `ui/src/components/ContainerHealthSection.jsx`, under the Monitors tiles on the Overview tab; a value the API could not read shows a dash

```
┌─────────────────────────────────────────────────────┐
│ Container Health                                    │
│                                                     │
│ Service       │ Restarts │ Mem (MB) │ CPU% │ OOM    │
│ vllm-pair-a   │ 0        │ 2,100    │ 12   │ no     │
│ comfyui       │ 3        │ 1,840    │  8   │ yes ⚠  │
│ n8n           │ 0        │  420     │  2   │ no     │
└─────────────────────────────────────────────────────┘
```

**Restart count ≥3:** Row background `--red-dim`, amber warning. "OOM yes" row: `--red` text. **[Built]**

---

## 8. Log Viewer

Full interactive log tail for any running container. **[Built]** Logs tab, `ui/src/components/LogViewerSection.jsx` (also has a Download button that saves the service's log)

```
┌──────────────────────────────────────────────────────────────┐
│ LOG VIEWER                                                   │
│ [vllm-pair-a ▾]  [filter / grep: ____________] [ALL ▾]      │
│                                                              │
│ ┌ ─────────────────────────────────────────────────────── ┐ │
│   14:28:33 [INFO]  POST /v1/chat/completions 200 · 1.24s   │ │
│   14:27:51 [INFO]  POST /v1/chat/completions 200 · 2.18s   │ │
│   14:26:12 [WARN]  kv cache util 94%                        │ │
│   14:24:00 [INFO]  loaded Qwen2.5-32B-Instruct             │ │
│ └ ─────────────────────────────────────────────────────── ┘ │
│                                                              │
│ [▲ Scroll Lock]  Showing last 200 lines  [↓ Jump to Bottom] │
└──────────────────────────────────────────────────────────────┘
```

**Service selector:** Dropdown of all running containers from `GET /api/services`. Changing selection closes existing SSE and opens new one. **[Built]**

**Log level filter:** ALL / INFO / WARN / ERROR. Applied client-side (filter rendered lines by detected level prefix `[INFO]`, `[WARN]`, `[ERROR]`). **[Built]**

**Grep filter:** Client-side text filter. Applied in real-time on `oninput`. Matching text highlighted in `--cyan`. **[Built]** also takes `/regex/`; the highlight is amber, not cyan (`ui/src/components/LogViewerSection.css`)

**Scroll lock:** Auto-scroll to bottom when new lines arrive, unless user has scrolled up. "Scroll Lock" button at top-right toggles auto-scroll. Clicking "↓ Jump to Bottom" re-enables auto-scroll. **[Changed]** an Auto-scroll checkbox, turned off when you scroll up; no Jump to Bottom button

**Log line display:**
- `10px`, `--mono`, `line-height: 1.8`
- Timestamp: `--text3`
- `[INFO]`: `--cyan`
- `[WARN]`: `--amber`
- `[ERROR]`: `--red`
- Message: `--text`
- Background: `#070b1c`

**Initial load:** `GET /api/services/{name}/logs?n=200` on mount. **[Built]**\
**Streaming:** `EventSource /api/services/{name}/logs/stream` appends new lines. **[Built]** (with `?tail=`; lines already shown are not repeated after a reconnect)

---

## 9. Alert History

Source: Prometheus alertmanager API (proxied) or `GET /api/alerts/history`. **[Built]** Alerts tab, `ui/src/components/AlertHistorySection.jsx`, with a Description column added

```
┌──────────────────────────────────────────────────────────────────┐
│ Alert History — Last 7 days                                      │
│                                                                  │
│ Name                │ Severity │ Fired            │ Duration     │
├──────────────────────────────────────────────────────────────────┤
│ GPU0TempHigh        │ ⚠ warn   │ 2026-06-05 14:22 │ ongoing      │
│ ComfyUIRestartLoop  │ ⚠ warn   │ 2026-06-05 08:12 │ ongoing      │
│ DiskUsageHigh       │ ⚠ warn   │ 2026-06-03 11:00 │ 2h 14m       │
│ GPU3TempCritical    │ ✖ crit   │ 2026-06-01 16:45 │ 8m           │
└──────────────────────────────────────────────────────────────────┘
```

**Severity tags:** `Tag variant="amber"` for warn, `Tag variant="red"` for critical. **[Built]**

**Ongoing duration:** "ongoing" in `--red` text for still-firing alerts. **[Changed]** a still-firing alert shows the time since it fired, not "ongoing"

---

## 10. API Dependencies

| Data | Endpoint | Frequency |
|------|----------|-----------|
| GPU history | `GET /api/metrics/gpu` | On mount + 3s append **[Changed]** `GET /api/metrics/gpu/history`, every minute; live `GET /api/metrics/gpu` every 5 s |
| System metrics | `GET /api/metrics/system` | 10s **[Changed]** 15 s |
| Container health | `GET /api/metrics/containers` | 10s **[Changed]** 15 s |
| LLM traces | `GET /api/traces` | On mount + Load More **[Changed]** on mount and on filter change; no Load More |
| Log initial | `GET /api/services/{name}/logs?n=200` | On service select **[Built]** |
| Log stream | SSE `/api/services/{name}/logs/stream` | Continuous **[Built]** |
| Active alerts | `GET /api/alerts` | 30s (shared with sidebar badge) **[Built]** `ui/src/hooks/useAlerts.js` |
| Alert history | `GET /api/alerts/history` | On mount **[Built]** |
