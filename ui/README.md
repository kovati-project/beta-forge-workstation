# Kovati UI

React 18 + Vite, served by the FastAPI `loadout-manager` (`../loadout-manager/static` is the build output).

```
npm ci
npm run dev          # http://localhost:5173, proxies the API to :8800
npm run build        # -> ../loadout-manager/static
npm run lint
npm test             # test:node + test:ui
npm run test:coverage  # test:ui with coverage of src/
```

## Tests

| Command | What | Needs |
|---|---|---|
| `npm run test:node` | `tests/*.test.mjs`: pure helpers (`node --test`) | Node |
| `npm run test:ui` | `tests/ui/*.test.jsx`: pages and interactions (Vitest, Testing Library, jsdom) | Node, no browser |
| `npm run test:coverage` | `test:ui` with coverage of all of `src/`; fails below the floor in `vite.config.js`. Report in `coverage/`. What `test:node` covers is not counted | Node, no browser |
| `npm run screenshots` | PNG of every page, 1440 and 900 px wide, `WIDTHS=` for others (opt-in, not in CI) | an installed Chrome/Chromium |

CI (`.github/workflows/tests.yml`) divides `test:coverage` over three jobs (`ui-tests`). The job `ui` puts their results together, checks the coverage floor, and runs lint, `test:node` and the build. All of `test:ui` takes several minutes; give it a file name to run only that file.

### The mock API (`tools/mock-api`)

A fake loadout-manager shared by the tests and the screenshots. `data.js` holds the response bodies, each copied from the backend route it stands for (`loadout-manager/api/*.py`, `main.py`); `index.js` routes requests to them:

```js
const api = createMockApi({ mode: 'normal', overrides: { 'GET /api/alerts': () => [] } });
globalThis.fetch = api.fetch;          // api.calls, api.callsTo(path), api.unmocked
```

Modes: `normal`; `unavailable` (the answers the real API gives when Prometheus, Docker or Authentik are unreachable: 503 `{"detail": {"message": ...}}` where the API answers 503 since #289, else empty lists and the `available: false` fields of larger answers); `network` (connection refused), `401`, `500` (every request fails). A request to a path the backend does not serve gets the backend's 404 and is listed in `api.unmocked`.

Refusals: like the API, the mock answers an unknown service, loadout, model, bucket or collection with a 404, and gives the 4xx of the real handlers with their status and message (a GPU service outside its loadout, an opted-out or log-only service, a built-in loadout written, a second switch, an out-of-range `limit` ...). They are in `tools/mock-api/refusals.js`. A test that needs a request to succeed sets the state the API would need, with these `createMockApi` options (`renderPage(route, { mock: {...} })`):

| Option | Default | What it is |
|---|---|---|
| `activeProfile` | `'inference-4gpu'` | The active loadout: GET /status, GET /loadouts, `managed_by_loadout` and the GPU gates follow it. |
| `disabledServices` | `[]` | Compose names in DISABLED_SERVICES: no start or restart, `disabled_reason` in the list. |
| `switching` | `false` | A loadout switch is running (also `api.setSwitching()`). |
| `holdSwitch` | `false` | An accepted activation leaves the switch running until `api.setSwitching(false)`. |
| `role` | `'admin'` | `'user'` gets the API's 403 on admin routes. |

`loadout-manager/tests/test_mock_api_refusals.py` compares refusals, the known names and the admin routes with the API.

When a backend route changes shape, change it in `data.js`; the page tests then show which components depended on the old shape. Do not invent shapes: read the route.

### Page smoke tests (`tests/ui/pages.js`, `pages.smoke.test.jsx`)

Every route is rendered in four situations (normal, unavailable, and the three failures). Each must leave the shell standing, log nothing unexpected to `console.error`, print no `NaN`/`undefined`, show the page's headings, and, when the backend is unavailable or failing, say so ("Unavailable: ...", "Failed to ...") instead of showing zeros, empty tables or "stopped". `tests/ui/routes.test.jsx` fails when a route in `App.jsx` has no smoke test or screenshot.

`gaps` in `pages.js` lists pages that do not yet behave that way. The case runs as `it.fails`: it passes while the page is wrong, and fails (XPASS) when the page is fixed, so the entry has to be deleted. Each gap carries a one-line reason.

`console.error` rule: in the normal and unavailable situations there must be none. In the failing ones only the app's own "Failed to ...:" report of a request it handled is allowed (`captureConsole` in `tests/ui/helpers.jsx`).

### Interactions (`tests/ui/interactions.test.jsx`)

Monitor tab routing and the 1h-24h range selector (and that it is remembered); the loadout assistant's Confirm / Dismiss card and its saved configs (provider forms, activate, create, test, delete; keys never shown; the mock keeps them in `tools/mock-api/assistant.js`, per mock instance); API key creation sending `name` and `scope`; the Alert Channels "Send test" button; "completed with N skipped" backups; Tools toggles; the setup wizard (probes once, step 2 gets the hardware); the log viewer (real response shape, stream replay, half-typed regex, no HTML injection).

## Screenshots (`npm run screenshots`)

Starts the Vite dev server (with `CHOKIDAR_USEPOLLING=1`), opens each page of `tools/screenshots/shots.js` in a headless Chrome that is **already installed** (nothing is downloaded), answers every API request from the mock API, and writes `NN-name-WIDTH.png` plus `report.json` to `tools/screenshots/out/` (git-ignored). The shell scrolls inside `.main-content`, so each picture is taken at the page's full height. The summary lists pictures with notes: a `console.error` with a healthy backend, a sideways scrollbar, content cut off with nothing to scroll it (a control past the edge of a panel or of the screen), a request the backend does not serve. For phones and tablets run `WIDTHS=360,390,768,1024`.

```
CHROME_PATH=/usr/bin/chromium npm run screenshots
ONLY=monitor,settings WIDTHS=1440 OUT=/tmp/shots npm run screenshots
BASE=http://127.0.0.1:5173 npm run screenshots     # use a dev server that is already running
```

Without a Chrome (`CHROME_PATH`, or `google-chrome`, `chromium` ... on `PATH`) or without the optional `playwright-core` package it exits with a message saying what is missing. It is not run by `npm test` or CI.
