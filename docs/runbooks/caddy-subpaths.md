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
| n8n | `/n8n/` | `N8N_PATH=/n8n/`, `N8N_EDITOR_BASE_URL=https://ai.local/n8n/` | strips (n8n serves `/assets` and `/rest` at its root and writes the prefix into the page; keeping it broke the assets) | yes: editor, `rest/*`, push WebSocket `/n8n/rest/push` stays open. The page template has one URL that ignores `N8N_PATH`, `<script src="/rest/sentry.js">`: see "n8n's `/rest/sentry.js`" below |
| JupyterLab | `/jupyter/` | `NOTEBOOK_ARGS=--ServerApp.base_url=/jupyter` | keeps the prefix | yes: Lab loads, `/jupyter/api/events/subscribe` WebSocket works |
| MinIO console | `/minio/` | `MINIO_BROWSER_REDIRECT_URL=https://ai.local/minio/` | strips | yes (image built from `docker/minio`): login page and `/minio/api/v1/login` |
| Open WebUI | **`webui.ai.local`** | cannot be fixed: the frontend is built with root-absolute URLs and has no base-path setting. Own hostname | own site | the site starts and answers (502 with no upstream in the rig); the Open WebUI image itself was **not** run (4 GB), so "no sub-path support" is upstream's documented limitation, not something re-measured here |
| Dify | **`dify.ai.local`** | cannot be fixed: `NEXT_PUBLIC_BASE_PATH` is a *build-time* setting. Measured: with it set at run time `/dify/signin` 404s and assets stay at `/_next/...`. Own hostname; Caddy sends `/console/api`, `/api`, `/v1`, `/files`, `/triggers`, `/mcp` to `dify-api:5001`, `/e/` to `dify-plugin-daemon:5002` and the rest to `dify-web:3000` (as Dify's own nginx does); `dify-web` gets `CONSOLE_API_URL`/`APP_API_URL`, which its entrypoint turns into the browser API prefixes | own site | Caddy side and the image's entrypoint inspected; the Dify stack was **not** run, so the dify-api env (`CONSOLE_API_URL` ... `FILES_URL`) is unverified |
| Label Studio (image `1.23.2`) | `/label-studio/` | `LABEL_STUDIO_HOST=https://ai.local/label-studio` (Django `FORCE_SCRIPT_NAME`) and `LABEL_STUDIO_CSRF_TRUSTED_ORIGINS=https://ai.local` (without it the login POST is rejected as cross-origin: Django sees plain http behind the proxy). Two things in Label Studio ignore the prefix and Caddy sends them back under it: the login redirect `/user/login/?next=...` and its fonts (`/static/fonts/*`) | strips (keeping the prefix 404s) | yes, real image: sign-in, deep link while logged out, projects, import, the labeling screen, account and organization pages; no failed request except `/heidi-tips` (tips widget, root-absolute in its JS, left alone). Re-run on the pinned tag with its phone-home settings off in the third round (see "How it was verified") |
| OpenHands (0.59) | **`openhands.ai.local`** | cannot be fixed: the SPA is built with root-absolute assets (`/assets/...`) and a router basename of `/`, and the server has no root-path setting. Own hostname | own site | yes, real image: the app loads and `/settings` renders with its API calls on the new host. The only 4xx is `/api/settings`, which OpenHands answers 404 until settings are saved. A conversation (the `/socket.io` WebSocket) was not started: no sandbox runtime in the rig |
| Langfuse (`langfuse:2`) | **`langfuse.ai.local`** | cannot be fixed: Next.js `basePath` is compile-time. Measured: with `NEXT_PUBLIC_BASE_PATH=/langfuse` at run time, `/langfuse/` only 308s to `/langfuse`, `/langfuse/api/public/health` and `/langfuse/auth/sign-in` 404, and assets stay at `/_next/...`. Own hostname, with `NEXTAUTH_URL` (`LANGFUSE_URL`) defaulting to `https://langfuse.ai.local` | own site | yes, real image with postgres: sign-up page, `POST /api/auth/signup`, NextAuth credentials sign-in and session over `https://langfuse.ai.local`; SDK-shaped calls to `/api/public/*` with keys and no session (see "Langfuse's `/api/public` API") |

Also fixed for every `/x/*` route: a bare `/x` now redirects to `/x/` (permanent).
`/webui/...`, `/dify/...`, `/openhands/...` and `/langfuse/...` redirect to the new
hostnames, keeping the rest of the path, so old bookmarks keep working; so do the bare
`/webui`, `/dify`, `/openhands` and `/langfuse`. All of these keep the query. `https://ai.local/`
goes to `https://webui.ai.local/`.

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
`validate_and_get_api_token`), not on an audit of the `1.20.0` image the stack runs: if a
future Dify release adds a keyless `/v1` route, it becomes reachable by anyone who sends any
`Bearer` header. The
exempt route also deletes client-supplied `X-Authentik-Username`, `-Groups` and `-Email`
headers before proxying. `/e/`, `/triggers` and `/mcp` (plugin endpoints, webhook triggers,
Dify's MCP server) skip forward auth too, without a Bearer header; see the site block.
Everything else stays behind Authentik: `/v1` with no Bearer header (a browser), the
console (`/console/api`), the web-app API (`/api`), `/files` (except `GET`/`HEAD` on the
signed download URLs, `@dify_files` in the Caddyfile) and the Dify web UI. The
console and web app also send Bearer tokens (their JWTs), which is why the exemption is
tied to the `/v1` path and does not look at the header alone.

### Langfuse's `/api/public` API on `langfuse.ai.local`

`/api/public/*` is Langfuse's public API: SDK ingestion (`POST /api/public/ingestion`), and
reads such as traces, prompts, scores and datasets. SDKs call it with the project's keys as
HTTP Basic auth, `Authorization: Basic base64(<public key>:<secret key>)`, and have no
Authentik session, so an SDK outside the stack could not use `langfuse.ai.local` (clients
inside the stack use `langfuse:3000` directly and never hit this). Same arrangement as Dify's
`/v1`: a request skips forward auth when **all three** hold:

* the path is `/api/public` or under `/api/public/` (case-sensitive; Caddy cleans `..` and
  `%2e` first, so `/api/public/../auth/session` is not `/api/public`),
* the request as the client sent it (`{http.request.orig_uri}`, before cleaning) is a plain
  path: no `.`/`..` segment (also behind an encoded slash), no `%2e`, `%5c`, `%00` or `%25`
  escape, no backslash, `;` or `//`. `%2f` stays allowed on purpose: SDKs send a prompt named
  `team/greeting` as `/api/public/v2/prompts/team%2Fgreeting`, and Next.js keeps it inside one
  segment. Anything else goes through forward auth. Tested against a real Caddy in
  `loadout-manager/tests/test_caddy_langfuse_routes.py` (CI job `caddy / routes`), and
* it carries `Authorization: Basic <base64>`. The shape is the one Langfuse itself parses
  (v2: the value must start with `Basic ` with one space, case-sensitive, then base64), no
  looser: `basic ...`, two blanks, a tab, `Basic` with nothing after it, or a body that is not
  base64 stay behind Authentik, and Langfuse would have refused them anyway.

Why that is safe: Langfuse checks the keys on every route under `/api/public/` that returns
data (read from the v2 image's `src/features/public-api/server/apiAuth.ts`: a hash of the
secret key is looked up and the public key must match; a made-up pair gets `401` from
Langfuse; verified against a real Langfuse behind this Caddyfile on nine routes). The two
routes that need no keys, `/api/public/health` and `/api/public/ready`, return a status and
the version only. The exempt route deletes client-supplied `X-Authentik-Username`, `-Groups` and
`-Email` headers.
Everything else stays behind Authentik: the web UI, `/api/auth/*` (NextAuth), `/api/trpc/*`
(the UI's own data calls, which use the session cookie, not keys), `/api/admin/*`, and
`/api/public/*` with no `Basic` header.

Limits, on purpose: the exemption does **not** cover `Authorization: Bearer <public key>`,
which Langfuse accepts with a reduced (scores-only) scope and its browser-side SDK uses; that
traffic still gets the Authentik login. It also relies on Langfuse v2's behaviour: if Langfuse
is ever upgraded, check that a route under `/api/public/` still refuses a request without
valid keys (the "Check it" block does that). The exempt route is reachable by anyone who can
reach `langfuse.ai.local`; the only thing between them and the API is the key check in
Langfuse, and Caddy adds no rate limit of its own.

### n8n's `/rest/sentry.js`

n8n's editor page template contains `<script src="/rest/sentry.js">`: root-absolute, built
from the REST endpoint name without `N8N_PATH`, so on `https://ai.local/n8n/` the browser asked
`https://ai.local/rest/sentry.js`, which Caddy answered with 404 (seen with real n8n 1.68.0 in
headless Chrome). n8n serves that file itself, at its own root, and it sets
`window.sentry = {dsn, environment, release, ...}` from `N8N_FRONTEND_SENTRY_DSN` (empty here).
The editor's Sentry plugin returns early when `window.sentry.dsn` is falsy, and a missing
script gives the same result, so nothing the user can see was broken: one failed request and
one console error per page load, and a DSN, had somebody set `N8N_FRONTEND_SENTRY_DSN`, would
never have reached the browser. Caddy now proxies exactly that path (`handle /rest/sentry.js`,
forward auth, no prefix strip) to n8n. It is not `/rest/*`: n8n's REST API stays under
`/n8n/rest/`, behind the same forward auth, and `https://ai.local/rest/settings` is still 404.

Since #271 n8n is pinned to 1.123.112. Its editor template no longer loads `sentry.js` (it
loads `/n8n/static/base-path.js` and `/n8n/static/posthog.init.js`, both under `N8N_PATH`), so
the `/rest/sentry.js` route is no longer requested by the editor. It is left in place: it only
reaches n8n behind forward auth. The rest of this runbook was verified with n8n 1.68.0; the
subpath has not been re-checked with 1.123.112 (host check in the #271 PR).

Things that moved as a side effect:

* **Jupyter's direct port** is `http://localhost:8888/jupyter/` (loopback only, #68); `/` is a 404 with a `base_url`.
  `healthcheck.sh`, `validate-phase07.sh`, `deploy-phase07.sh` and the UI's service link
  were updated.
* **Prometheus's direct port** (loopback only): the UI is at `http://localhost:9091/query`
  (its bare `/` redirects to the prefixed URL). `/-/healthy`, `/metrics` and the API are unchanged.
* **Grafana's direct port** (loopback only, #68) redirects to `https://ai.local/grafana/`,
  except for `/grafana/` and `/api`, which it serves itself. On the workstation or through
  an SSH tunnel, use `http://localhost:3001/grafana/`.
* **n8n webhooks** are advertised under `https://ai.local/n8n/` since #474 and sit behind
  forward auth: see [n8n webhooks](#n8n-webhooks).
* The `dify-web` env lines `NEXT_PUBLIC_API_PREFIX` / `NEXT_PUBLIC_APP_API_PREFIX` were
  removed: the image's entrypoint overwrote them from `CONSOLE_API_URL`/`APP_API_URL`,
  so they never took effect.
* **Label Studio's direct port** (`:8081`, loopback only, #68): `/health` and the `/` redirect still answer (the
  health check passes), but its pages link to `https://ai.local/label-studio/`, so use
  that URL.
* **Dashboard links** (`ui/src/utils/serviceRegistry.js`): every app with a page that Caddy
  serves opens at its Caddy address, not at a direct port:
  `https://ai.local/{grafana,prometheus,n8n,jupyter,minio,label-studio}/` and
  `https://{webui,dify,openhands,langfuse,auth,comfyui,invokeai,kohya,unsloth}.ai.local/`.
  `overseer.ai.local` is an API without a page and has no link. The registry holds one URL
  per service, so there is no direct-port fallback behind the buttons; the ports themselves
  still answer where they did (Grafana's and Label Studio's pages redirect to the Caddy
  URL). The links need the hosts entries in "One-time host steps". Services
  Caddy does not serve (vLLM, Qdrant, ...) have no link, nor has Axolotl, a batch job
  without a page. `loadout-manager/tests/test_caddyfile_routes.py` checks every Caddy link against
  the Caddyfile's sites and `/x/*` routes.
* **Langfuse's direct port** (`:3002`, loopback only since #474): sign-in there redirects to
  `https://langfuse.ai.local` (`NEXTAUTH_URL`). To use the port without Caddy, tunnel it
  (`ssh -L 3002:127.0.0.1:3002 <user>@<workstation>`) and set
  `LANGFUSE_URL=http://localhost:3002` in `docker/.env`. Existing Langfuse browser sessions
  end (new cookie origin); data is untouched.
* `https://ai.local/loadout/` now needs the pinned `ai-loadout` network for sign-in to
  be accepted by the API: see [security-api-access.md](../security-api-access.md#trusted-proxy).

## n8n and Langfuse: loopback ports (#474)

`:5678` and `:3002` are published on `127.0.0.1` only. From the LAN both are reached through
Caddy, behind Authentik; scripts on the workstation keep using `localhost`, and containers on
`ai-workstation` use `http://n8n:5678` and `http://langfuse:3000`.

### n8n webhooks

The `/n8n/` route forward-auths everything under it, the webhook, form and wait-resume paths
(`/n8n/webhook/...`, `/n8n/webhook-test/...`, `/n8n/form/...`, `/n8n/webhook-waiting/...`)
included. n8n shows those URLs under `https://ai.local/n8n/` (`WEBHOOK_URL`):

| Caller | Use | Works |
|---|---|---|
| A browser signed in to Authentik, as someone who [may open n8n](authentik-https.md#who-can-open-which-app) | the URL n8n shows | yes |
| A container on `ai-workstation` (a workflow calling itself, loadout-manager's alert webhook) | `http://n8n:5678/webhook/<path>` | yes |
| A program on the workstation | `http://localhost:5678/webhook/<path>` | yes |
| Another machine or an outside service | the URL n8n shows | **no**: redirected to the Authentik login |

Nothing opens a webhook path without Authentik. Doing so is a separate decision: each such
webhook would then be protected only by its own URL and whatever authentication its Webhook
node is configured with, which can be none.

### Langfuse accounts

Sign-up is disabled (`AUTH_DISABLE_SIGNUP=true`), because `langfuse:2` otherwise lets anyone
who reaches it register. That also blocks the first account on a fresh install, and the
sign-up of someone invited to an organization. To create an account, open sign-up, register,
and close it again, on the workstation:

```bash
# 1. open sign-up (the variable in the shell wins over docker/.env, and nothing is saved)
LANGFUSE_AUTH_DISABLE_SIGNUP=false docker compose -f docker/compose.storage.yml up -d --no-deps langfuse
# 2. open https://langfuse.ai.local, pass Authentik, choose "Sign up"
# 3. close sign-up again
docker compose -f docker/compose.storage.yml up -d --no-deps langfuse
docker exec langfuse printenv AUTH_DISABLE_SIGNUP          # must print: true
```

If `docker/.env` has a `LANGFUSE_AUTH_DISABLE_SIGNUP=false` line, remove it: it keeps sign-up
open. To see which accounts exist:

```bash
docker exec postgres psql -U langfuse -d langfuse -c 'select email, created_at from users order by created_at'
```

## Response headers

Every HTTPS site in `Caddyfile.security` imports `(security_headers)` and gets these
(`dify.ai.local` imports `(security_headers_framable)` and sets its frame header itself, see
the exception below):

| Header | Value | Why |
|---|---|---|
| `X-Content-Type-Options` | `nosniff` | the browser takes the `Content-Type` as sent and does not guess |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | current browsers' own default, written down. Django's CSRF check (Authentik, Label Studio) still gets the `Origin` and `Referer` it needs; `no-referrer` would not |
| `X-Frame-Options` | `SAMEORIGIN` | another origin cannot put the page in a frame |

Caddy adds a header only to an answer that does not have it (`?`), so **an app's own value
wins** and nothing is sent twice. By their source (not measured on the running apps),
Authentik, Grafana and the MinIO console refuse all framing (`DENY`), n8n's editor page
and Label Studio send their own `Referrer-Policy`, and JupyterLab and Langfuse send a CSP
with `frame-ancestors`, beside which browsers ignore `X-Frame-Options`.

**Exception: Dify's published web apps.** `dify.ai.local` sends no frame header on
`/agent`, `/chat`, `/chatbot`, `/completion`, `/webapp-signin`, `/workflow` and what is
under them, because Dify's *Embed* snippets put those pages in another site's frame. They
are dify-web 1.20.0's own list of embeddable paths; it refuses framing itself
(`X-Frame-Options: DENY`) on its other pages. Check the list when `DIFY_TAG` is bumped.

Not set on Caddy's own `502` for an app that is down (an empty answer), on the port 80
redirect or on the internal metrics port. No HSTS (a browser that has not installed
Caddy's internal CA could then no longer click past the certificate warning) and no
`Content-Security-Policy` of Caddy's own.

**What `SAMEORIGIN` blocks.** Each of your hostnames counts as a different one: a page of
`comfyui.ai.local` in a frame inside `webui.ai.local` stays empty, unless the app sends a
frame rule of its own that allows it. The apps under a path on `ai.local` share that one
name and can frame each other.

On `dify.ai.local`, the `/files/...` previews and the `/e/...` plugin pages are not among
the exceptions. A page of another name cannot frame them, and neither can a web app that is
itself embedded in such a page (the browser checks every page around a frame). Setting
`ALLOW_EMBED=true` on `dify-web`, so that Dify lets its other pages be framed, is not
enough for another name to frame them: turn the rule off here as well.

### If an app breaks

Each change is in `configs/caddy/Caddyfile.security`; then copy and reload as in step 3 of
"One-time host steps" below.

* **A frame stays empty** (the browser console names `X-Frame-Options`), one hostname: in
  its site block, replace `import security_headers` with `import security_headers_framable`.
* **The same on `dify.ai.local`**, whose block has no `import security_headers` line: delete
  its `header @dify_not_embeddable ?X-Frame-Options SAMEORIGIN` line. To open only some
  paths, add them to `@dify_not_embeddable` instead, for example `/files/* /e/*`.
* **The same for one app under a path on `ai.local`**, for example `/n8n/`: in the
  `ai.local` block, replace the import with
  ```text
  import security_headers_framable
  @frame_protected not path /n8n/*
  header @frame_protected ?X-Frame-Options SAMEORIGIN
  ```
  For a second path, add it to the same matcher (`not path /n8n/* /jupyter/*`). Caddy
  refuses a file that defines `@frame_protected` twice.
* **One named origin** may frame a hostname, and no other: use
  `import security_headers_framable` and add
  `header ?Content-Security-Policy "frame-ancestors 'self' https://<that origin>"`. On
  `dify.ai.local`, put it in place of the `X-Frame-Options` line and keep the matcher:
  `header @dify_not_embeddable ?Content-Security-Policy "..."`. The published web apps
  there can still be framed by any origin. Two things to know first:
  * It is not added where the app sends a CSP of its own; if that CSP has no
    `frame-ancestors`, any origin can then frame those answers.
  * It overrides an app's own `X-Frame-Options`, `DENY` included (Authentik and the Dify
    console send that): browsers ignore that header next to `frame-ancestors`. The origin
    you name can then frame pages the app wanted in no frame.
* **A script or stylesheet is refused for its MIME type**: remove the
  `X-Content-Type-Options` line from `(security_headers_framable)`.

Removing the `Referrer-Policy` line does not help an app: the value is what browsers do
without it, so a referrer check that fails is not caused by it.

Apart from the named origin above, none of this affects a header the app sends itself:
change it in the app. For example Grafana stops sending `DENY` with `GF_SECURITY_ALLOW_EMBEDDING=true`, and then
gets Caddy's `SAMEORIGIN` unless its frame rule is turned off here too.

`loadout-manager/tests/test_caddy_security_headers.py` expects the rules as they are in the
repo. If you commit one of these changes, change that test with it.

## Time limits

Set in the global block of `Caddyfile.security`, except the sign-in check's, which is in
`(authentik_forward_auth)`.

| What is waited for | Limit | Setting |
|---|---|---|
| A client that stops sending its upload | 10 min | `servers { timeouts { read_body_idle } }` |
| A client that stops taking an answer, for example a paused download | 1 h | `servers { timeouts { write_idle } }` |
| The request headers | 1 min | Caddy's default |
| Authentik's answer to the sign-in check | 90 s | `response_header_timeout` on `forward_auth` |
| Open requests when Caddy stops or restarts | 5 s | `grace_period` |

The first two count only the time in which nothing gets through, on each read or write. A
large upload or download that keeps moving, a quiet SSE stream, a WebSocket and a slow
model answer are not cut by them, however long they take. Caddy sets no limit on how long
an app takes to answer. The apps behind it may have limits of their own.

So a client that stalls in an upload is held for 10 minutes before it is let go, and one
that does not read its answer for 1 hour, each with its connection to the app. Caddy's
default for both is 1 minute.

**Authentik accepts the connection but does not answer.** Every page behind sign-in loads
for 90 s, then shows an empty `504`. Access stays refused, and recovers as soon as
Authentik answers. `docker logs caddy` says `timeout awaiting response headers`; look at
`docker logs authentik`. An app that is merely down gives an empty `502` at once.

**HTTP versions.** HTTP/1.1 and HTTP/2. HTTP/3 is off (`protocols h1 h2`): only TCP 443 is
published, so a browser could not reach it.

**Stop and restart.** Caddy stops accepting connections, waits up to 5 s for open requests
and exits, which cuts what is still running (uploads and streams included). It has to be
below Docker's stop time (10 s).

**Reload.** `caddy reload` with an unchanged file does nothing. With a changed file,
uploads, downloads, SSE streams and requests waiting for their answer go on until they are
done, but **every open WebSocket is closed at once** (code 1001): Jupyter kernels and
terminals, the n8n editor's push channel, Open WebUI, OpenHands, ComfyUI and Loadout live
views drop, and rely on the page to reconnect. So reload when a dropped terminal does not
matter. If a request from before the reload outlives the 5 s, Caddy logs an error,
`server graceful shutdown 5s timeout`; nothing was cut.

`loadout-manager/tests/test_caddy_time_limits.py` runs the file under a real Caddy and checks
these numbers.

## What the logs leave out

The access log (`/var/log/caddy/access.log`, every site with `import access_log`) and Caddy's
own log (`docker logs caddy`) write `REDACTED` in place of:

* **Headers,** of a request or an answer: `Authorization`, `Proxy-Authorization`, `Cookie`
  and `Set-Cookie` (Caddy does this itself), and `X-API-Key`, `X-N8N-API-KEY`, `Api-Key`,
  `Apikey`, `X-Api-Token`, `X-Goog-Api-Key`, `X-Auth-Token`, `X-Access-Token`,
  `Private-Token`, `X-Gitlab-Token`, `X-Webhook-Secret`, `X-Session-API-Key`,
  `X-App-Passport`, `X-Amz-Security-Token`, `Sec-WebSocket-Protocol` and the CSRF token
  headers. Those with a `-` also when written with `_` in place of every `-`, `Set-Cookie`
  aside.
* **Query and fragment values** of parameters named like a credential (`token`, `code`,
  `state`, `sign`, `key`, `api_key`, `password`, `session_id`, `sid`, `cookie`, `otp`,
  anything with `token` or `secret` in the name, ...), in any letter case.
* **A user name and password** written into an address (`http://user:password@host`).
* **Dify's URL secrets:** the id or code after `/e/`, `/triggers/...` and `/mcp/...`. This goes
  by the path, so the same paths on another hostname are treated alike.

That holds for the request URI and for the headers that repeat a URL (`Referer`,
`X-Forwarded-Uri`, `X-Original-Url`, `X-Original-Uri`, `X-Authentik-Redirect-Uri`,
`Dify-Hook-Url`, the response's `Location`, `Content-Location` and `Refresh`).
Method, host, the rest of the path, status, size, duration and client address are logged as
before, in the same JSON fields.

When reading a log: a value that is or carries an escaped URL or query is replaced as a
whole, because what is inside cannot be told apart. That includes some harmless ones, such
as a value starting with `%2F` or containing `%3D` (a Grafana query with a label filter).

Anything else is written as the client or the app sent it. A new credential header goes in
`(log_filter)`, a new parameter name in the first expression of `(log_redact_url)`, both at
the top of `Caddyfile.security`. A new site gets `import access_log`, not a `log` block of its
own. `loadout-manager/tests/test_caddy_log_fields.py` checks all of this with made-up values.

## Changing the Caddyfile

**Check the file before it is copied or reloaded.** A file Caddy cannot load does no harm
while Caddy runs, but a Caddy that *starts* with it (a restart, a reboot, a recreated
container) serves nothing: every site is down.

`sudo bash scripts/deploy-phase13.sh` checks, saves the old file, copies and reloads (it skips
the check, and says so, when the Caddy image is not on the machine). By hand, paste this from
the checkout as one block: each line runs only if the one before it worked.

```bash
docker exec -i caddy caddy validate --adapter caddyfile --config /dev/stdin \
    < configs/caddy/Caddyfile.security &&
  sudo cp -p /data/caddy/Caddyfile "/data/caddy/Caddyfile.bak.$(date +%Y%m%d-%H%M%S)" &&
  sudo cp configs/caddy/Caddyfile.security /data/caddy/Caddyfile &&
  docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
```

Use `cp`: `install`, `mv` and editors that replace the file leave the running container
reading the old one.

**The check fails:** nothing was changed. Fix the file and run the block again.

**The reload fails:** the running Caddy still serves the old config, and its health check
stays green. **Do not restart Caddy** (or reboot) while the file on disk is the one that
failed. `Valid configuration` does not prove that a reload will work: the check does not open
the ports, for one, so a port that something else holds shows only at the reload. See what is
on disk, and which copies there are:

```bash
docker exec caddy caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile   # what is on disk now
ls /data/caddy/Caddyfile.bak.*                                                      # each named for when it was saved
```

Go back to the copy saved before your first try. **If the block was run again after a failed
reload, the newer copies are failed files, and they pass the check too.** Put the name of the
copy in the first line:

```bash
old='/data/caddy/Caddyfile.bak.<time>' &&
  docker exec -i caddy caddy validate --adapter caddyfile --config /dev/stdin < "$old" &&
  sudo cp "$old" /data/caddy/Caddyfile &&
  docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
```

**Caddy is not running** (or restarts in a loop), so there is nothing to `docker exec` into.
Check in a throwaway container of the same image, then keep what is on disk, copy and start,
as one block. `new` is the file to put there: the checkout's, or a saved copy. If this follows a
failed reload, use the copy from before your first try: the failed file passes the check.

```bash
new="$PWD/configs/caddy/Caddyfile.security"
test -f "$new" &&
  docker run --rm -v "$new:/etc/caddy/Caddyfile:ro" \
      "$(grep -m1 -oE 'caddy:[0-9][^ ]*' docker/compose.caddy.yml)" \
      caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile &&
  sudo cp -p /data/caddy/Caddyfile "/data/caddy/Caddyfile.bak.$(date +%Y%m%d-%H%M%S)" &&
  sudo cp "$new" /data/caddy/Caddyfile &&
  docker restart caddy
```

If `docker restart` says there is no such container, it was removed. `sudo bash
scripts/deploy-phase13.sh` creates it again, with the checkout's file. To start it on a saved
copy that you just put there, use `docker compose -f docker/compose.caddy.yml up -d` instead.

## One-time host steps

Do these in this order. The Caddyfile can be deployed first. The app hostnames need step 1,
and a browser sign-in on them step 2 as well. `auth.ai.local` (Authentik itself) and the
requests that carry their own key (Bearer on Dify's `/v1` and the overseer's `/tasks`, Basic on
Langfuse's `/api/public`) do not need step 2.

1. **DNS / hosts on every client:**
   ```text
   <workstation-ip>  ai.local auth.ai.local webui.ai.local dify.ai.local openhands.ai.local langfuse.ai.local comfyui.ai.local invokeai.ai.local kohya.ai.local unsloth.ai.local overseer.ai.local
   ```
   The certificates for the new names come from the same Caddy internal CA as `ai.local`.
   (`openhands.ai.local` and `langfuse.ai.local` are the additions of the second round; a
   client that already has the first four only needs those two. `comfyui`, `invokeai`,
   `kohya` and `unsloth` `.ai.local` are the third round, #213: their host ports are bound to
   loopback, so these names are the only way in from the LAN. `overseer.ai.local` is the
   fourth, #291: the OpenHands overseer API, port 3004 bound to loopback; scripts that send
   its Bearer token skip Authentik, see [openhands-overseer.md](openhands-overseer.md).)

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
   `https://ai.local`; then only the app subdomains stop working.

3. **Caddy:** check, copy and reload as in [Changing the Caddyfile](#changing-the-caddyfile).
   Do not copy a file that fails the check.
   A reload with a changed file closes every open WebSocket (Jupyter terminals, live
   views); uploads, downloads and streams go on. See [Time limits](#time-limits).

4. **Recreate the services whose env changed** (their config is read at start):
   `grafana`, `prometheus`, `alertmanager` (`docker compose -f docker/compose.monitoring.yml up -d`),
   `n8n`, `dify-web`, `dify-api` (`compose.agentic.yml`), `jupyterlab` and `label-studio`
   (`compose.training.yml`), `minio` and `langfuse` (`compose.storage.yml`). Recreating
   `jupyterlab` stops running notebook kernels. Label Studio keeps its data (named volume);
   `openhands` (`compose.codegen.yml`) does need a recreate: its port is now bound to
   `127.0.0.1:3003` (#192), which only takes effect when the container is recreated. Afterwards
   check from another machine that `:3003` is refused. The third round (Langfuse
   `/api/public`, n8n's `/rest/sentry.js`) is Caddy-only, plus one thing for Label Studio: it
   now starts from a pinned image tag, so **before** recreating it compare with what runs
   today: `docker inspect --format '{{.Config.Image}} {{.Image}}' label-studio`, then
   `docker image inspect <image id> --format '{{.RepoTags}} {{.RepoDigests}}'`. The pin is
   `1.23.2` (digest `sha256:afcc516a...`, built 2026-09-29). If the host runs something newer,
   set `LABEL_STUDIO_TAG` in `docker/.env`; if older, the recreate is an upgrade, so back up
   first (`/api/backup/run`). Rebuild the UI (`scripts/deploy-ui.sh`) for the dashboard links.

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

Langfuse's API from outside the stack, no Authentik session (keys from the project's
*Settings > API Keys*):

```bash
curl -sk -o /dev/null -w '%{http_code}\n' https://langfuse.ai.local/api/public/projects \
     -u 'pk-lf-...:sk-lf-...'                                    # 200 from Langfuse (valid keys)
curl -sk -o /dev/null -w '%{http_code}\n' https://langfuse.ai.local/api/public/projects \
     -u 'pk-lf-...:nope'                                         # 401 from Langfuse (bad secret)
curl -sk -o /dev/null -w '%{http_code}\n' https://langfuse.ai.local/api/public/projects   # 302 to auth.ai.local (no keys)
curl -sk -o /dev/null -w '%{http_code}\n' https://langfuse.ai.local/api/auth/session \
     -u 'pk-lf-...:sk-lf-...'                                    # 302: the UI's own endpoints stay gated
```

n8n's script, with a session (`302` without one): `curl -sk -b <session cookie> https://ai.local/rest/sentry.js`
returns `window.sentry={"dsn":"",...}`, and `https://ai.local/rest/settings` is `404`.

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
302 to the login. The third round (Langfuse `/api/public`, n8n's `/rest/sentry.js`, Label
Studio's pin and phone-home settings) ran the same Caddyfile twice, once in front of stubs
(125 curl assertions: every exempt and non-exempt shape of header and path, traversal and
encoded variants, forged `X-Authentik-*` headers, the old routes unchanged) and once in front of
the real apps, with their settings taken from `docker compose config`: n8n 1.68.0, Label
Studio 1.23.2, Langfuse 2.95 with postgres and a project created at start-up. On the real
Langfuse: ingestion with valid keys returns `207` with one success and the trace reads back
with the same keys; a wrong secret, unknown keys and a Basic value with no colon get Langfuse's
own `401`; bogus keys get `401` on projects, models, scores, prompts, media, datasets, sessions,
users and observations; `Bearer <public key>` and no header get the Authentik `302`. On real
n8n in Chrome the editor's failed requests went from `404 /rest/sentry.js` plus n8n's own
`401 /n8n/rest/login` (no owner set up yet) to the `401` alone, and `window.sentry` went from
undefined to the object. On real Label Studio in Chrome (sign-in, projects, account and
organization pages) the hosts contacted went from `ai.local` plus `www.googletagmanager.com`
(login page) and `browser.sentry-cdn.com` plus `o227124.ingest.sentry.io` (app pages) to
`ai.local` only. The rig is not in the repo; `test_caddyfile_routes.py` pins
the parts that can regress silently (prefix strip/keep versus each app's setting).

## Limits

* A browser sign-in on an app's own hostname needs the Authentik step above; `auth.ai.local`
  and the requests that carry their own key (see "One-time host steps") do not. Open WebUI,
  Dify, OpenHands and Langfuse were broken before, so for them nothing that worked stopped
  working.
* `/v1` needs the `Authorization: Bearer` header to skip forward auth (see above). A client
  that sends its key some other way (query string, custom header) is sent to the Authentik
  login. Dify does not take keys any other way.
* Langfuse's `Bearer <public key>` calls (browser-side scores) still go through the Authentik
  login (see "Langfuse's `/api/public` API").
* Label Studio phones home by default: Google Analytics on its login and sign-up pages
  (`COLLECT_ANALYTICS`) and the vendor's Sentry reporters on its app pages (`SENTRY_DSN`,
  `FRONTEND_SENTRY_DSN`). `docker/compose.training.yml` turns all three off (the Sentry pair
  with empty values); removing those lines turns them back on.
* Label Studio is pinned to a tag (`LABEL_STUDIO_TAG`, `1.23.2`). An earlier version of this
  runbook said "1.23.0": that is the Python package version, which `label-studio version`
  still prints inside the `1.23.2` image (the `1.23.0` tag is a different, older image, built
  2026-03-13). The root-absolute paths Caddy has to send back under the prefix
  (`/user/login/`, `/static/fonts/*`) are behaviour of the image tested; re-check them after
  changing the tag. Left alone: `/heidi-tips` (404) and a console-only 404 for `/sw.js`.
