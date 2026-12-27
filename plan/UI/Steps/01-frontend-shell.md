# KOVATI OS — Component Spec 01
## Frontend Shell
*React 18 + Vite · CSS custom properties · JetBrains Mono*

## Status as of 2026-12-25 (main 9d704f42)

Compared with `ui/src/` (router in `ui/src/App.jsx`, `ui/src/components/Shell.jsx`, `ui/src/components/Sidebar.jsx`, `ui/src/components/Topbar.jsx`, `ui/src/context/`, `ui/src/hooks/`) and `ui/vite.config.js`. Markers in the text: **[Built]**, **[Changed]**, **[Not built]**, **[Unclear]**. The plan text below is left as written.

| Section | Built | Changed | Not built | Unclear |
|---|---|---|---|---|
| 1. Purpose | 7 | 0 | 0 | 0 |
| 2. Technology Stack | 7 | 1 | 0 | 0 |
| 3. File Structure | 0 | 1 | 0 | 0 |
| 4. Routing | 1 | 1 | 0 | 0 |
| 5. Global State | 1 | 0 | 0 | 0 |
| 6. Polling Hooks | 3 | 0 | 0 | 0 |
| 7. Shell Layout | 2 | 3 | 0 | 0 |
| 8. Topbar | 4 | 0 | 0 | 0 |
| 9. Reusable Component API | 6 | 0 | 0 | 0 |
| 10. CSS Tokens | 2 | 0 | 0 | 0 |
| 11. Vite Config | 0 | 2 | 0 | 0 |
| 12. Responsiveness | 0 | 2 | 0 | 0 |
| 13. Appliance Mode | 3 | 1 | 1 | 0 |
| 14. Build & Deploy | 1 | 0 | 0 | 0 |
| **Total** | 37 | 11 | 1 | 0 |

Not built: the lock icon on the Settings nav item in appliance mode (no issue).

---

## 1. Purpose

The shell is the persistent structural frame within which all panels render. It owns:

- The full-height two-column layout (sidebar + main area) **[Built]** `ui/src/components/Shell.jsx`
- Client-side routing between the eight panels **[Built]** `ui/src/App.jsx`; 12 pages plus Help and Setup, not eight
- The top bar (breadcrumb, global status tags, clock) **[Built]** `ui/src/components/Topbar.jsx`
- The sidebar (logo, nav items with active state, alert badges, hardware summary) **[Built]** `ui/src/components/Sidebar.jsx`
- Global CSS tokens **[Built]** `ui/src/tokens.css`
- Polling lifecycle management (start/stop polling on mount/unmount) **[Built]** `ui/src/hooks/usePoll.js`
- Global state context (active profile, service counts, alert count) **[Built]** `ui/src/context/AppContext.jsx`

Nothing in the shell is page-specific. All page content is rendered as a child inside the main column.

---

## 2. Technology Stack

| Concern | Choice | Notes |
|---------|--------|-------|
| Framework | React 18 | Functional components, hooks throughout **[Built]** |
| Build tool | Vite 5 | Dev server proxies `/api` to `:8800` **[Built]** |
| Routing | React Router v7 | Hash routing (`/#/dashboard`) — no server config required **[Built]** |
| Styling | Plain CSS custom properties | No CSS-in-JS, no Tailwind. One global `tokens.css`, component `.css` files co-located **[Built]** |
| Font | JetBrains Mono (Google Fonts) | Loaded in `index.html` `<link>`, not via JS **[Changed]** bundled with the UI in `ui/src/fonts.css`, no Google Fonts (#288) |
| Icons | Unicode / CSS — no icon library | Keeps the bundle lean; specific glyphs per component **[Built]** |
| State | React Context + `useReducer` | `AppContext` for cross-panel state; local state for panel-internal **[Built]** `ui/src/context/appReducer.js` |
| Build output | `loadout-manager/static/` → served by FastAPI | `build.outDir` in `ui/vite.config.js` **[Built]** |

---

## 3. File Structure

```
ui/src/
├── main.jsx              # ReactDOM.createRoot, Router, AppProvider
├── App.jsx               # Route definitions, Shell wrapper
├── tokens.css            # All CSS custom properties (single source of truth)
├── shell.css             # Sidebar, topbar, layout styles
├── context/
│   └── AppContext.jsx    # Global state: activeProfile, services, alerts, gpuStatus
├── hooks/
│   ├── useGpuStatus.js   # Polls GET /status every 3s (1s during switch)
│   ├── useServices.js    # Polls GET /api/services every 10s
│   ├── useAlerts.js      # Polls GET /api/alerts every 30s
│   └── useTraining.js    # SSE connection to /api/services/{name}/logs/stream
├── components/
│   ├── Shell.jsx         # Layout: sidebar + main column
│   ├── Sidebar.jsx       # Logo, NavItem list, hardware summary footer
│   ├── Topbar.jsx        # Breadcrumb, status tags, clock
│   ├── NavItem.jsx       # Single nav row with active state + optional badge
│   ├── Tag.jsx           # Reusable colored chip (cyan/green/amber/red/purple/gray)
│   ├── Btn.jsx           # Reusable button (cyan/gray/red/amber variants)
│   ├── Toggle.jsx        # On/off toggle switch
│   ├── Panel.jsx         # Surface card with optional header
│   ├── VBar.jsx          # Horizontal fill bar (VRAM, utilization)
│   └── DotStatus.jsx     # Colored status dot (green/amber/red/gray)
└── pages/
    ├── Dashboard.jsx
    ├── Loadout.jsx
    ├── Tools.jsx
    ├── Training.jsx
    ├── Resources.jsx
    ├── Expose.jsx
    ├── Monitor.jsx
    ├── Settings.jsx
    └── Setup.jsx          # First-boot wizard (separate route)
```

**[Changed]** the layout is as planned, but there are many more files: 20 hooks, `ui/src/utils/` (API clients such as `ui/src/utils/loadoutAPI.js`), `ui/src/components/help/` and `ui/src/components/setup/`, and the pages Voice, Admin, Operations and Help. `AppProvider` wraps `App` in `ui/src/main.jsx`; the router is in `ui/src/App.jsx`.

---

## 4. Routing

```jsx
// App.jsx
import { HashRouter, Routes, Route, Navigate } from 'react-router-dom';

<HashRouter>
  <AppProvider>
    <Shell>
      <Routes>
        <Route path="/" element={<Navigate to="/dashboard" replace />} />
        <Route path="/dashboard"  element={<Dashboard />} />
        <Route path="/loadout"    element={<Loadout />} />
        <Route path="/tools"      element={<Tools />} />
        <Route path="/training"   element={<Training />} />
        <Route path="/resources"  element={<Resources />} />
        <Route path="/expose"     element={<Expose />} />
        <Route path="/monitor"    element={<Monitor />} />
        <Route path="/settings"   element={<Settings />} />
        <Route path="/setup"      element={<Setup />} />  {/* first-boot, outside Shell */}
      </Routes>
    </Shell>
  </AppProvider>
</HashRouter>
```

**[Changed]** `ui/src/App.jsx` also has `/voice`, `/admin/:tab?`, `/operations`, `/help/:section?` and `/monitor/:tab?`; every page but the Dashboard is lazy-loaded (#287), and a `FirstRunGate` sends a host that has not finished setup to `/setup`.

The `/setup` route renders outside `<Shell>` — it is a full-page flow with its own layout. **[Built]** `ui/src/pages/Setup.jsx`

---

## 5. Global State (AppContext)

```jsx
// context/AppContext.jsx
const initialState = {
  activeProfile: null,       // string | null
  switching: false,          // bool — drives 1s polling mode
  lastSwitched: null,        // epoch float
  runningServices: [],       // string[]
  gpus: [],                  // GPU status array from /status
  services: {},              // { [name]: { status, port, gpus, uptime, cpu, mem } }
  alertCount: 0,             // int — drives Monitor badge
  systemMode: 'workstation', // 'workstation' | 'appliance'
};

// Actions
// SET_GPU_STATUS    — payload: { activeProfile, switching, gpus, runningServices }
// SET_SERVICES      — payload: { [name]: serviceObject }
// SET_ALERT_COUNT   — payload: number
// SET_SYSTEM_MODE   — payload: 'workstation' | 'appliance'
```

**[Built]** `ui/src/context/appReducer.js`, with more fields than planned (switch phase, errors, pending service actions, alerts list).

Context is consumed via `useApp()` hook. Polling hooks dispatch to this reducer.

---

## 6. Polling Hooks

### `useGpuStatus.js` **[Built]** `ui/src/hooks/useGpuStatus.js` (3 s, 1 s while switching)

```js
// Adaptive polling: 1s when switching, 3s otherwise
useEffect(() => {
  const interval = switching ? 1000 : 3000;
  const id = setInterval(async () => {
    const data = await fetch('/status').then(r => r.json());
    dispatch({ type: 'SET_GPU_STATUS', payload: data });
  }, interval);
  return () => clearInterval(id);
}, [switching]);
```

### `useServices.js` **[Built]** `ui/src/hooks/useServices.js` (10 s)

```js
// 10s polling, aggregates Docker /containers/json via backend proxy
useEffect(() => {
  const id = setInterval(async () => {
    const data = await fetch('/api/services').then(r => r.json());
    dispatch({ type: 'SET_SERVICES', payload: data });
  }, 10000);
  return () => clearInterval(id);
}, []);
```

### `useTraining.js` **[Built]** `ui/src/hooks/useTraining.js` (SSE with reconnect)

```js
// SSE stream — only active when Training panel is mounted and a job is running
const connect = (serviceName) => {
  const es = new EventSource(`/api/services/${serviceName}/logs/stream`);
  es.onmessage = (e) => setLines(prev => [...prev.slice(-199), e.data]);
  return () => es.close();
};
```

---

## 7. Shell Layout

```
┌─────────────────────────────────────────────────────────────────┐
│  SIDEBAR (180px fixed)      │  MAIN COLUMN (flex: 1)           │
│  ┌───────────────────────┐  │  ┌─────────────────────────────┐ │
│  │ LOGO BLOCK            │  │  │ TOPBAR (44px fixed)         │ │
│  │ KOVATI OS · v1.0.0    │  │  │ breadcrumb · tags · clock   │ │
│  ├───────────────────────┤  │  ├─────────────────────────────┤ │
│  │ NAV ITEMS             │  │  │ PAGE CONTENT                │ │
│  │ ● Dashboard           │  │  │ (overflow-y: auto)          │ │
│  │   Loadout             │  │  │                             │ │
│  │   Tools               │  │  │                             │ │
│  │   Training            │  │  │                             │ │
│  │   Resources           │  │  │                             │ │
│  │   Expose              │  │  │                             │ │
│  │   Monitor [2]         │  │  │                             │ │
│  │   Settings            │  │  │                             │ │
│  ├───────────────────────┤  │  │                             │ │
│  │ STATUS FOOTER         │  │  │                             │ │
│  │ ● 4× A5500 · 96 GB    │  │  │                             │ │
│  │   uptime 14d 06h 42m  │  │  └─────────────────────────────┘ │
│  └───────────────────────┘  │                                   │
└─────────────────────────────────────────────────────────────────┘
```

**[Changed]** layout as drawn; the sidebar now lists Dashboard, Loadout, Tools, Training, Resources, Expose, Voice, Monitor, Operations, Admin, Settings, and Help below them (`ui/src/components/Sidebar.jsx`).

### Sidebar Sections

**Logo block** (border-bottom): **[Changed]** sub-label is the version from `GET /api/version` and the GPU count telemetry reports, not a fixed string
- Square logomark (26px, background `--cyan`, text `--bg`, font-weight 600)
- Product name: `KOVATI OS` (11px, font-weight 500)
- Sub-label: `v1.0.0-beta · 4× A5500` (9px, `--text3`)

**Nav section headers** (non-clickable, 9px all-caps `--text3`, `letter-spacing: 1px`): **[Changed]** PLATFORM also holds Voice, Operations and Admin
- "CONTROL" above Dashboard, Loadout, Tools
- "WORKLOADS" above Training, Resources
- "PLATFORM" above Expose, Monitor, Settings

**Nav items:**
- 11px, `--text2` default
- Hover: background `rgba(0,217,255,0.05)`, color `--text`
- Active: `border-left: 2px solid --cyan`, background `--cyan-dim`, color `--cyan`
- Alert badge (Monitor): red pill, count from `alertCount` in context **[Built]** `ui/src/components/NavItem.jsx`

**Status footer** (border-top): **[Built]** GPU summary and uptime; the dot is backend reachability from `/status` (green/red), not a pulse (#287)
- Animated pulse dot (6px circle, background `--green`, CSS `@keyframes pulse`)
- GPU summary line
- Uptime line (9px, `--text3`)

---

## 8. Topbar

Fixed 44px height, `border-bottom`, `background: --surface`.

Left side:
```
KOVATI OS › [current page name]
```
Page name in `--cyan`. Breadcrumb label is always one level deep (no nesting).

Right side (flex row, gap 12px):
- **Active loadout tag** — `tag-cyan` component, text is `activeProfile` from context **[Built]** `ui/src/components/Topbar.jsx`
- **Running count tag** — `tag-green`, e.g. "23 running" **[Built]**
- **Idle count tag** — `tag-amber`, e.g. "3 idle" **[Built]**; a red error count tag was added (#288)
- **Live clock** — `10px`, `--text3`, `HH:MM:SS` 24h format, updates every second via `setInterval` **[Built]**

---

## 9. Reusable Component API

### `<Tag variant="cyan|green|amber|red|purple|gray">` **[Built]** `ui/src/components/Tag.jsx`
```jsx
<Tag variant="cyan">inference-pair-a</Tag>
// renders: background --cyan-dim, color --cyan, border 1px solid rgba(0,217,255,.25)
// 10px font, font-weight 500, letter-spacing .2px, padding 2px 7px, border-radius 3px
```

### `<Btn variant="cyan|gray|red|amber" size="sm|md">` **[Built]** `ui/src/components/Btn.jsx`
```jsx
<Btn variant="cyan" onClick={handleActivate}>Activate</Btn>
// md: padding 5px 12px, 10px font
// sm: padding 2px 8px, 9px font
```

### `<Toggle checked={bool} onChange={fn} disabled={bool}>` **[Built]** `ui/src/components/Toggle.jsx`
```jsx
<Toggle checked={service.running} onChange={() => toggleService(name)} />
// 28×14px track, 10px thumb, cyan when checked
```

### `<Panel title="GPU Status" subtitle="3s refresh">` **[Built]** `ui/src/components/Panel.jsx`
```jsx
<Panel title="GPU Status" subtitle="NVLink: A(0↔3)">
  {children}
</Panel>
// panel-header: border-bottom, 10px title, 9px subtitle --text3
// panel-body: padding 12px 14px
```

### `<VBar pct={89} variant="cyan|amber|green">` **[Built]** `ui/src/components/VBar.jsx`
```jsx
<VBar pct={89} variant="cyan" />
// 6px height track, border-radius 3px, fill width = pct%
```

### `<DotStatus status="green|amber|red|gray">` **[Built]** `ui/src/components/DotStatus.jsx`
```jsx
<DotStatus status="green" />
// 7px circle, inline-block, margin-right 4px
```

---

## 10. CSS Tokens (`tokens.css`)

```css
:root {
  /* backgrounds */
  --bg:        #0a0e27;
  --surface:   #1a1f3a;
  --surface2:  #232844;
  --surface3:  #2a3050;

  /* borders */
  --border:    #2e3560;
  --border2:   #3d4580;

  /* accents */
  --cyan:      #00d9ff;
  --cyan-dim:  rgba(0,217,255,0.12);
  --amber:     #ffb347;
  --amber-dim: rgba(255,179,71,0.12);
  --purple:    #c084fc;
  --purple-dim:rgba(192,132,252,0.12);
  --green:     #4ade80;
  --green-dim: rgba(74,222,128,0.12);
  --red:       #f87171;
  --red-dim:   rgba(248,113,113,0.12);

  /* text */
  --text:      #e0e0e0;
  --text2:     #9aa0c0;
  --text3:     #6b7298;

  /* layout */
  --radius:    6px;
  --mono:      'JetBrains Mono', 'IBM Plex Mono', monospace;
}
```

**[Built]** `ui/src/tokens.css`, with font-size tokens added.

All components consume these tokens. No hardcoded hex values in component CSS. **[Built]** no hex colours in `ui/src/components/*.css`

---

## 11. Vite Config

```js
// vite.config.js
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': 'http://localhost:8800',
      '/status': 'http://localhost:8800',
      '/loadouts': 'http://localhost:8800',
      '/activate': 'http://localhost:8800',
      '/health': 'http://localhost:8800',
    }
  },
  build: {
    outDir: '../loadout-manager/static',
    emptyOutDir: true,
  }
});
```

**[Changed]** `ui/vite.config.js` also proxies `/stop`, sends the backend's own `Origin` on proxied requests (the backend checks it on writes), uses `base: './'` so the build works under a Caddy subpath, and configures Vitest.

In production, FastAPI mounts the built static directory: **[Changed]** mounted through a `StaticFiles` subclass, `loadout-manager/api/ui_files.py`
```python
from fastapi.staticfiles import StaticFiles
app.mount("/", StaticFiles(directory="static", html=True), name="static")
```

---

## 12. Responsiveness

| Breakpoint | Behavior |
|-----------|----------|
| ≥1920px | Full layout, full density |
| ≥1280px | Sidebar shrinks to 160px, some grid columns collapse **[Changed]** the sidebar is 160px at 1920px and below (`ui/src/shell.css`) |
| ≥768px (iPad) | Sidebar collapses to icon-only (44px), tap to expand overlay **[Changed]** no icon-only rail: at 768px and below the sidebar is a drawer opened from a menu button in the top bar (#516) |
| <768px | Not targeted for v1 |

---

## 13. Appliance Mode

When `systemMode === 'appliance'` (set from `/api/network` response): **[Changed]** set from `system_mode` in `GET /status` (`ui/src/hooks/useGpuStatus.js`), detected from `docker/.env` (#284)
- Settings nav item shows lock icon **[Not built]** no issue
- Settings panel hides Secrets rotate buttons, Network edit, Stack Update button **[Built]** `ui/src/components/SecretsSection.jsx`, `ui/src/components/StackManagementSection.jsx`
- First-boot re-run button is hidden **[Built]** `ui/src/components/PlatformSetupSection.jsx`
- Logo sub-label shows "Managed Appliance" instead of hardware summary **[Built]** `ui/src/components/Sidebar.jsx`

---

## 14. Build & Deploy

```bash
# Development
cd ui && npm install && npm run dev
# → dev server at :5173, proxies API to :8800

# Production build
npm run build
# → outputs to loadout-manager/static/

# FastAPI serves both API and UI from :8800
uvicorn main:app --host 0.0.0.0 --port 8800
```

**[Built]** `npm run dev` / `npm run build` in `ui/package.json`; the image runs that uvicorn command (`loadout-manager/Dockerfile`).
