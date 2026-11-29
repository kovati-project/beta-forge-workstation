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
| Label Studio (1.23.0, `:latest`) | `/label-studio/` | `LABEL_STUDIO_HOST=https://ai.local/label-studio` (Django `FORCE_SCRIPT_NAME`) and `LABEL_STUDIO_CSRF_TRUSTED_ORIGINS=https://ai.local` (without it the login POST is rejected as cross-origin: Django sees plain http behind the proxy). Two things in Label Studio ignore the prefix and Caddy sends them back under it: the login redirect `/user/login/?next=...` and its fonts (`/static/fonts/*`) | strips (keeping the prefix 404s) | yes, real image: sign-in, deep link while logged out, projects, import, the labeling screen, account and organization pages; no failed request except `/heidi-tips` (tips widget) and `/__lsa/` (its analytics beacon), which are root-absolute in its JS and left alone |
| OpenHands (0.59) | **`openhands.ai.local`** | cannot be fixed: the SPA is built with root-absolute assets (`/assets/...`) and a router basename of `/`, and the server has no root-path setting. Own hostname | own site | yes, real image: the app loads and `/settings` renders with its API calls on the new host. The only 4xx is `/api/settings`, which OpenHands answers 404 until settings are saved. A conversation (the `/socket.io` WebSocket) was not started: no sandbox runtime in the rig |
| Langfuse (`langfuse:2`) | **`langfuse.ai.local`** | cannot be fixed: Next.js `basePath` is compile-time. Measured: with `NEXT_PUBLIC_BASE_PATH=/langfuse` at run time, `/langfuse/` only 308s to `/langfuse`, `/langfuse/api/public/health` and `/langfuse/auth/sign-in` 404, and assets stay at `/_next/...`. Own hostname, with `NEXTAUTH_URL` (`LANGFUSE_URL`) defaulting to `https://langfuse.ai.local` | own site | yes, real image with postgres: sign-up page, `POST /api/auth/signup`, NextAuth credentials sign-in and session over `https://langfuse.ai.local` |

Also fixed for every `/x/*` route: a bare `/x` now redirects to `/x/` (permanent).
`/webui/...`, `/dify/...`, `/openhands/...` and `/langfuse/...` redirect to the new
hostnames, keeping the rest of the path, so old bookmarks keep working. `https://ai.local/` goes to `https://webui.ai.local/`.

WebSockets: removed every `header_up -Upgrade`. It stripped the handshake header for
loadout, n8n, Jupyter and Dify; `reverse_proxy` upgrades connections by itself.

### Dify's `/v1` API on `dify.ai.local`

`/v1` is Dify's service API: programs call it with an app or dataset API key as
`Authorization: Bearer <key>` and have no Authentik session, so forward auth used to
lock them out. A request now skips forward auth when **all three** hold:

* the path is `/v1` or under `/v1/` (case-sensitive; Caddy cleans `..` and `%2e` first, so
  `/v1/../console/api/...` is not `/v1`),
* the request as the client sent it (`{http.request.orig_uri}`, before Caddy's cleaning)
  is a plain path: every segment made of letters, digits, `_`, `-` and inner dots, no
  `..`/`.` segment, no `%` escape, no backslash, `;` or `//`. This is the guard against
  path confusion between Caddy and `dify-api`: a request like `/v1/x%2f..%2fconsole`,
  `/v1/a/..%5cconsole` or `//v1/x` is not exempt, so it goes through forward auth and gets
  a login redirect/401 without a session, whatever `dify-api` would have made of it. Dify's
  service API paths (`/v1/chat-messages`, `/v1/datasets/<uuid>/documents`, ...) never need
  an escape. The query string is not restricted, and
* it carries `Authorization: Bearer <something>` (scheme case-insensitive, any blanks
  between, the same shape Dify's own parser accepts).

`loadout-manager/tests/test_caddy_dify_routes.py` runs the real site block under a real Caddy
(CI job `caddy / routes`) and sends these raw paths.

Why that is safe: `dify-api` validates the key itself (an app key for the app endpoints, a
dataset key for the dataset/knowledge ones); a made-up or revoked key gets `401` from Dify, so
the header is only a way past Authentik, not a credential Caddy checks. The one `/v1` route
documented as keyless is `GET /v1/`, public version metadata. This rests on a read of Dify's
`controllers/service_api` on its main branch (app, dataset, file preview, human-input form,
workflow events and knowledge routes all call `validate_app_token` or
`validate_and_get_api_token`), not on an audit of the `:latest` image the stack runs: if a
future Dify release adds a keyless `/v1` route, it becomes reachable by anyone who sends any
`Bearer` header. The
exempt route also deletes any client-supplied `X-Authentik-*` headers before proxying.
Everything else stays behind Authentik: `/v1` with no Bearer header (a browser), the
console (`/console/api`), the web-app API (`/api`), `/files` and the Dify web UI. The
console and web app also send Bearer tokens (their JWTs), which is why the exemption is
tied to the `/v1` path and does not look at the header alone.

Not exempt, on purpose: **Langfuse's** SDK ingestion (`/api/public/*`, Basic auth with its
own keys) is still behind forward auth on `langfuse.ai.local`. Clients inside the stack
use `langfuse:3000` directly. An SDK outside it would need the same kind of exemption.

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
* **Label Studio's direct port** (`:8081`): `/health` and the `/` redirect still answer (the
  health check passes), but its pages link to `https://ai.local/label-studio/`, so use
  that URL. The dashboard's Label Studio, OpenHands and Langfuse links point at the
  Caddy URLs.
* **Langfuse's direct port** (`:3002`): sign-in there redirects to
  `https://langfuse.ai.local` (`NEXTAUTH_URL`). To use the port without Caddy, set
  `LANGFUSE_URL=http://<host>:3002` in `docker/.env`. Existing Langfuse browser sessions
  end (new cookie origin); data is untouched.
* `https://ai.local/loadout/` now needs the pinned `ai-loadout` network for sign-in to
  be accepted by the API: see [security-api-access.md](../security-api-access.md#trusted-proxy).

## One-time host steps

Do these in this order. The Caddyfile can be deployed first; the two new hostnames
simply do not work until steps 1 and 2.

1. **DNS / hosts on every client:**
   ```text
   <workstation-ip>  ai.local auth.ai.local webui.ai.local dify.ai.local openhands.ai.local langfuse.ai.local
   ```
   The certificates for the new names come from the same Caddy internal CA as `ai.local`.
   (`openhands.ai.local` and `langfuse.ai.local` are the additions of the second round; a
   client that already has the first four only needs those two.)

2. **Authentik: one login for `ai.local` and its subdomains.** The forward-auth proxy
   provider is in *single application* mode with external host `https://ai.local`, so it
   authenticates `ai.local` only; a request for `webui.ai.local` would get an error from the
   outpost. In the Authentik admin UI (`https://auth.ai.local/if/admin/`):
   Applications > Providers > *(the Caddy forward-auth proxy provider)* > Edit:
   set the mode to **Forward auth (domain level)**, **Authentication URL**
   `https://ai.local`, **Cookie domain** `ai.local`. Save. Paths on `ai.local` keep working
   (domain level covers the apex too). There is nothing more to do in Authentik for
   `openhands.ai.local` and `langfuse.ai.local`: the same domain-level provider covers them. This lives in Authentik's database, not in this
   repo, and the field names may differ slightly between Authentik versions.
   Rollback: set it back to *Forward auth (single application)* with external host
   `https://ai.local`; then only the four subdomains stop working.

3. **Caddy:**
   ```bash
   sudo cp configs/caddy/Caddyfile.security /data/caddy/Caddyfile     # cp keeps the bind-mounted inode
   docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
   ```

4. **Recreate the services whose env changed** (their config is read at start):
   `grafana`, `prometheus`, `alertmanager` (`docker compose -f docker/compose.monitoring.yml up -d`),
   `n8n`, `dify-web`, `dify-api` (`compose.agentic.yml`), `jupyterlab` and `label-studio`
   (`compose.training.yml`), `minio` and `langfuse` (`compose.storage.yml`). Recreating
   `jupyterlab` stops running notebook kernels. Label Studio keeps its data (named volume);
   `openhands` needs no recreate (nothing in its config changed).

5. **The `ai-loadout` network recreate**, see
   [security-api-access.md](../security-api-access.md#trusted-proxy) (needed before the UI at
   `/loadout/` is accepted by the API once `LOADOUT_REQUIRE_AUTH=true`).

## Check it

From a client with the hosts entries (or `curl --resolve`):

```bash
for p in webui loadout grafana prometheus n8n jupyter minio label-studio openhands langfuse; do
  printf '%-14s' "/$p"; curl -sk -o /dev/null -w '%{http_code} %{redirect_url}\n' https://ai.local/$p
done        # 301 .../x/   (webui, openhands, langfuse: 302 https://<name>.ai.local/)
curl -sk -o /dev/null -w '%{http_code}\n' https://ai.local/loadout/status     # 302 to auth.ai.local until you are signed in
```

Then in a browser, signed in: `/loadout/` shows the dashboard with live data,
`/n8n/` opens the editor, `/jupyter/lab` opens Lab and a notebook kernel starts
(WebSocket), `https://webui.ai.local/` shows Open WebUI, `/label-studio/` shows the Label
Studio login (a page opened while logged out lands back on the right page after sign-in),
`https://openhands.ai.local/` and `https://langfuse.ai.local/` show their apps.

The Dify API with a key, from any machine with the hosts entry and no Authentik session
(an app key from Dify's *API Access* page):

```bash
curl -sk https://dify.ai.local/v1/parameters -H 'Authorization: Bearer app-...'   # 200, JSON from Dify
curl -sk -o /dev/null -w '%{http_code}\n' https://dify.ai.local/v1/parameters       # 302 to auth.ai.local (no key)
curl -sk -o /dev/null -w '%{http_code}\n' https://dify.ai.local/v1/parameters \
     -H 'Authorization: Bearer nope'                                               # 401 from Dify (bad key)
curl -sk -o /dev/null -w '%{http_code}\n' https://dify.ai.local/console/api/setup \
     -H 'Authorization: Bearer app-...'                                            # 302: console still gated
```

## How it was verified

Throwaway rig on a dev machine (nothing on the host): the real `Caddyfile.security`,
a stub Authentik that approves every forward-auth request as an admin, the real apps
(Grafana, Prometheus, n8n 1.68.0, Jupyter, MinIO built from `docker/minio`, this
branch's loadout-manager with `LOADOUT_REQUIRE_AUTH=true`) on two Docker networks
shaped like `ai-loadout` (pinned subnet, Caddy at `.254`) and `ai-workstation`, driven by
headless Chrome. For each page: final URL, failed requests (4xx/5xx, aborted),
and WebSockets opened. The second round (Label Studio, OpenHands, Langfuse, Dify `/v1`) used
the same Caddyfile with Label Studio 1.23.0, OpenHands 0.59 and Langfuse 2 (with postgres)
as real containers, and a stub for every other upstream (one that echoes the path and
headers it received, plus a stub Authentik that approves only requests carrying a session
cookie) to curl each route: where it goes, what path the upstream sees, who gets the
302 to the login. The rig is not in the repo; `test_caddyfile_routes.py` pins
the parts that can regress silently (prefix strip/keep versus each app's setting).

## Limits

* Open WebUI, Dify, OpenHands and Langfuse need the Authentik step above; until then they are unreachable
  through Caddy (they were broken before, so nothing that worked stopped working).
* `/v1` needs the `Authorization: Bearer` header to skip forward auth (see above). A client
  that sends its key some other way (query string, custom header) is sent to the Authentik
  login. Dify does not take keys any other way.
* Langfuse's SDK ingestion API is still behind forward auth on `langfuse.ai.local` (see above).
* Label Studio phones home to Google Analytics from its own pages (`COLLECT_ANALYTICS`);
  unrelated to this change, not touched.
