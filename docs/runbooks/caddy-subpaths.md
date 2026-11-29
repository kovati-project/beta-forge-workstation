# Runbook: how each app is served through Caddy (FR-13, #50)

`https://ai.local/webui` used to 404, `/loadout/` served a page whose API calls
went to the wrong place, and WebSockets were cut. This is what each app does now,
what had to change on the host, and how to check it. Config: `configs/caddy/Caddyfile.security`.
Static checks: `loadout-manager/tests/test_caddyfile_routes.py`.

## Why a path prefix is not enough

Caddy can strip or keep `/grafana`, but it cannot rewrite the links an app puts
in its own pages. An app that emits `/assets/x.js` or `/api/...` sends the browser
to `https://ai.local/assets/x.js`, which is not the app. So each app is either
**configured for its prefix** (it writes `/grafana/assets/...` itself) or **given its
own hostname** (its root-absolute links are then correct). Fixes that only work on
paper were not shipped: every app below was started and loaded in headless Chrome
behind the real Caddyfile, with a stub forward-auth, and the requests it made were
checked (see "How it was verified").

## Per app

| App | URL | What was done | Caddy | Verified |
|---|---|---|---|---|
| Loadout Manager UI | `/loadout/` | Vite `base: './'`; the fetch/EventSource wrapper in `ui/src/utils/http.js` puts the runtime mount point (`ui/src/utils/basePath.js`) in front of root-absolute API paths | strips `/loadout` | yes: dashboard loads, 0 failed requests, all calls under `/loadout/`; `/ws` handshake works |
| Grafana | `/grafana/` | `GF_SERVER_ROOT_URL=https://ai.local/grafana/`, `GF_SERVER_SERVE_FROM_SUB_PATH=true` | keeps the prefix (removed the meaningless `X-Script-Name`) | yes: login page, assets, `/api/health` |
| Prometheus | `/prometheus/` | `--web.external-url=https://ai.local/prometheus/`, `--web.route-prefix=/` | strips | yes: UI and API calls. The bare `/` redirected to `/query` (a 404 on ai.local) before |
| n8n | `/n8n/` | `N8N_PATH=/n8n/`, `N8N_EDITOR_BASE_URL=https://ai.local/n8n/` | strips (n8n serves `/assets` and `/rest` at its root and writes the prefix into the page; keeping it broke the assets) | yes: editor, `rest/*`, push WebSocket `/n8n/rest/push` stays open. One root-absolute link remains, `/rest/sentry.js`, which 404s (telemetry only) |
| JupyterLab | `/jupyter/` | `NOTEBOOK_ARGS=--ServerApp.base_url=/jupyter` | keeps the prefix | yes: Lab loads, `/jupyter/api/events/subscribe` WebSocket works |
| MinIO console | `/minio/` | `MINIO_BROWSER_REDIRECT_URL=https://ai.local/minio/` | strips | yes (image built from `docker/minio`): login page and `/minio/api/v1/login` |
| Open WebUI | **`webui.ai.local`** | cannot be fixed: the frontend is built with root-absolute URLs and has no base-path setting. Own hostname | own site | the site starts and answers (502 with no upstream in the rig); the Open WebUI image itself was **not** run (4 GB), so "no sub-path support" is upstream's documented limitation, not something re-measured here |
| Dify | **`dify.ai.local`** | cannot be fixed: `NEXT_PUBLIC_BASE_PATH` is a *build-time* setting. Measured: with it set at run time `/dify/signin` 404s and assets stay at `/_next/...`. Own hostname; Caddy sends `/console/api`, `/api`, `/v1`, `/files` to `dify-api:5001` and the rest to `dify-web:3000` (as Dify's own nginx does); `dify-web` gets `CONSOLE_API_URL`/`APP_API_URL`, which its entrypoint turns into the browser API prefixes | own site | Caddy side and the image's entrypoint inspected; the Dify stack was **not** run, so the dify-api env (`CONSOLE_API_URL` ... `FILES_URL`) is unverified |
| Label Studio, OpenHands, Langfuse | `/label-studio/`, `/openhands/`, `/langfuse/` | **not fixed** (outside the FR-13 list). Same class of problem; expect broken assets or links until each gets a hostname or base-path setting. Langfuse's Next.js `basePath` is compile-time like Dify's | unchanged, plus the `/x` to `/x/` redirect | no |

Also fixed for every `/x/*` route: a bare `/x` now redirects to `/x/` (permanent).
`/webui/...` and `/dify/...` redirect to the new hostnames, keeping the rest of the
path, so old bookmarks keep working. `https://ai.local/` goes to `https://webui.ai.local/`.

WebSockets: removed every `header_up -Upgrade`. It stripped the handshake header for
loadout, n8n, Jupyter and Dify; `reverse_proxy` upgrades connections by itself.

Things that moved as a side effect:

* **Jupyter's direct port** is `http://<host>:8888/jupyter/`; `/` is a 404 with a `base_url`.
  `healthcheck.sh`, `validate-phase07.sh`, `deploy-phase07.sh` and the UI's service link
  were updated.
* **Prometheus's direct port**: the UI is at `http://<host>:9091/query` (its bare `/`
  redirects to the prefixed URL). `/-/healthy`, `/metrics` and the API are unchanged.
* **Grafana's direct port** redirects to `https://ai.local/grafana/`.
* **n8n webhooks** stay on `WEBHOOK_URL` (`:5678`), outside forward auth, on purpose:
  outside systems cannot sign in to Authentik.
* The `dify-web` env lines `NEXT_PUBLIC_API_PREFIX` / `NEXT_PUBLIC_APP_API_PREFIX` were
  removed: the image's entrypoint overwrote them from `CONSOLE_API_URL`/`APP_API_URL`,
  so they never took effect.
* `https://ai.local/loadout/` now needs the pinned `ai-loadout` network for sign-in to
  be accepted by the API: see [security-api-access.md](../security-api-access.md#trusted-proxy).

## One-time host steps

Do these in this order. The Caddyfile can be deployed first; the two new hostnames
simply do not work until steps 1 and 2.

1. **DNS / hosts on every client:**
   ```text
   <workstation-ip>  ai.local auth.ai.local webui.ai.local dify.ai.local
   ```
   The certificates for the new names come from the same Caddy internal CA as `ai.local`.

2. **Authentik: one login for `ai.local` and its subdomains.** The forward-auth proxy
   provider is in *single application* mode with external host `https://ai.local`, so it
   authenticates `ai.local` only; a request for `webui.ai.local` would get an error from the
   outpost. In the Authentik admin UI (`https://auth.ai.local/if/admin/`):
   Applications > Providers > *(the Caddy forward-auth proxy provider)* > Edit:
   set the mode to **Forward auth (domain level)**, **Authentication URL**
   `https://ai.local`, **Cookie domain** `ai.local`. Save. Paths on `ai.local` keep working
   (domain level covers the apex too). This lives in Authentik's database, not in this
   repo, and the field names may differ slightly between Authentik versions.
   Rollback: set it back to *Forward auth (single application)* with external host
   `https://ai.local`; then only `webui.ai.local` and `dify.ai.local` stop working.

3. **Caddy:**
   ```bash
   sudo cp configs/caddy/Caddyfile.security /data/caddy/Caddyfile     # cp keeps the bind-mounted inode
   docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
   ```

4. **Recreate the services whose env changed** (their config is read at start):
   `grafana`, `prometheus`, `alertmanager` (`docker compose -f docker/compose.monitoring.yml up -d`),
   `n8n`, `dify-web`, `dify-api` (`compose.agentic.yml`), `jupyterlab` (`compose.training.yml`),
   `minio` (`compose.storage.yml`). Recreating `jupyterlab` stops running notebook kernels.

5. **The `ai-loadout` network recreate**, see
   [security-api-access.md](../security-api-access.md#trusted-proxy) (needed before the UI at
   `/loadout/` is accepted by the API once `LOADOUT_REQUIRE_AUTH=true`).

## Check it

From a client with the hosts entries (or `curl --resolve`):

```bash
for p in webui loadout grafana prometheus n8n jupyter minio; do
  printf '%-12s' "/$p"; curl -sk -o /dev/null -w '%{http_code} %{redirect_url}\n' https://ai.local/$p
done        # 301 .../x/   (webui: 302 https://webui.ai.local/)
curl -sk -o /dev/null -w '%{http_code}\n' https://ai.local/loadout/status     # 302 to auth.ai.local until you are signed in
```

Then in a browser, signed in: `/loadout/` shows the dashboard with live data,
`/n8n/` opens the editor, `/jupyter/lab` opens Lab and a notebook kernel starts
(WebSocket), `https://webui.ai.local/` shows Open WebUI.

## How it was verified

Throwaway rig on a dev machine (nothing on the host): the real `Caddyfile.security`,
a stub Authentik that approves every forward-auth request as an admin, the real apps
(Grafana, Prometheus, n8n 1.68.0, Jupyter, MinIO built from `docker/minio`, this
branch's loadout-manager with `LOADOUT_REQUIRE_AUTH=true`) on two Docker networks
shaped like `ai-loadout` (pinned subnet, Caddy at `.254`) and `ai-workstation`, driven by
headless Chrome. For each page: final URL, failed requests (4xx/5xx, aborted),
and WebSockets opened. The rig is not in the repo; `test_caddyfile_routes.py` pins
the parts that can regress silently (prefix strip/keep versus each app's setting).

## Limits

* Open WebUI and Dify need the Authentik step above; until then they are unreachable
  through Caddy (they were broken before, so nothing that worked stopped working).
* `/v1` (Dify's API-key service API) sits behind forward auth like everything else, so
  programmatic Dify clients cannot use `dify.ai.local` today.
