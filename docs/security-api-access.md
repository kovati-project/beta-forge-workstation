# Loadout Manager API: authentication, roles and CSRF

Covers FR-02 (#120) and FR-03 (#121). Code: `loadout-manager/api/access.py`,
`api/keys.py`, `main.py`. Tests: `tests/test_api_secure_by_default.py`,
`tests/test_csrf.py`, `tests/test_api_access.py`.

The Loadout Manager listens on `:8800` and its container holds `docker.sock`, so
anyone who can call it is effectively root on the host. Treat the API like SSH.

## The two layers

| Layer | Switch | What it stops |
|---|---|---|
| Origin / CSRF check | always on | a web page on another site driving the API from your browser |
| Authentication + roles | `LOADOUT_REQUIRE_AUTH=true` | any other caller without a key or Authentik sign-in |

### Default: still OFF (read this)

`LOADOUT_REQUIRE_AUTH` still defaults to `false`. Startup logs a boxed
`SECURITY WARNING` while it is off.

Why not flip it: the UI at `http://<host>:8800` sends no credentials. With
enforcement on, its writes and every non-allowlisted read return 401, so the
existing host (which people open directly on `:8800`) would lose its UI on the
next deploy, and a "deny unless a key exists" middle ground has the same effect
because the UI has nowhere to put a key. Flipping it needs one operator action
with a known recovery path (below), not a side effect of a code deploy.

Set it to `true` in `docker/.env` (or the Settings page) as soon as you have
confirmed sign-in works through `https://ai.local/loadout/`.

### What enforcement protects (default-deny)

Everything is protected except:

* `GET`/`HEAD`: `/status`, `/loadouts`, `/health`, `/metrics`, `/api/setup/status`,
  `/api/auth/status`, `/api/metrics/{gpu,system,containers}`, `/api/services`
  (list only), `/api/activity`, `/api/alerts`, `/api/training/status`
* the built UI files (`static/`, only paths that are real files, plus `/`)
* `POST /api/alerts/webhook` (Alertmanager)
* `POST /api/keys/bootstrap` (guards itself, see below)
* `OPTIONS` (CORS preflight)

So `/api/storage/*` (including `preview`), `/api/services/*/logs`, `/api/network`,
`/api/stack/images`, `/api/operations/*`, `/api/traces`, `/schedule`, `/docs`,
`/openapi.json` and `/ws` all need credentials. A new route is protected until
someone adds it to `OPEN_READ_PATHS` in `api/access.py`. The test
`test_every_route_is_protected_unless_allowlisted` walks the route table to
enforce this.

Credentials, either one:

* an API key: `Authorization: Bearer nk_...` or `X-API-Key: nk_...`
* the Authentik identity header `X-Authentik-Username`, **only** when the socket
  peer is in `LOADOUT_TRUSTED_PROXIES` (default `172.16.0.0/12`, the Docker
  bridge range Caddy is on). `X-Authentik-Groups` is trusted under the same
  rule. From any other source both headers are ignored, in every mode,
  including appliance mode (`KOVATI_OS_MODE=appliance`, which used to accept
  the header from anyone when enforcement was off).

### Roles

These need the admin role on top of authentication: `/api/admin/*`,
`/api/secrets*`, `/api/keys*`, `/api/config*` and `DELETE /api/storage/file`, plus
every write (POST/PUT/PATCH/DELETE) under `/loadouts` (custom loadouts) and
`/api/assistant` (backend URL and key, probing URLs, and chat, whose tools edit
loadouts without a confirmation step). Their GETs stay ordinary.

* An API key counts as admin when its scope is `admin` or it has none (see
  "API key scopes" below). Keys with any other scope are read-only.
* An Authentik user is admin when `X-Authentik-Groups` (group names joined with
  `|`) contains `LOADOUT_ADMIN_GROUP`, default `authentik Admins`, Authentik's
  built-in administrators group. Match is exact.
* Other signed-in users keep everything else (switching profiles, reading
  storage, ...) and get 403 on the routes above.

`/api/keys*` and `/api/config*` are in the admin set because a non-admin who
could mint a key (keys are admin) or turn `LOADOUT_REQUIRE_AUTH` off would
otherwise escalate. Not yet role-gated, and worth a follow-up: `/api/backup`
restore/delete, `/api/stack/update|rollback`, `/api/setup/*`.

### API key scopes

A key's `scope` is enforced. Create keys with `POST /api/keys` `{"name", "scope"}`
(what the UI sends) or `POST /api/keys/generate?name=&scope=`; the response and
`GET /api/keys` carry `scope` and the effective `access`.

| scope | access | meaning |
|---|---|---|
| none / `admin` | `admin` | full operator credential, every route |
| `read-only` | `read-only` | GET/HEAD on non-admin routes only |
| `all-inference`, `vllm-4gpu`, `vllm-embed`, `vllm-pair-a` | `read-only` | the labels the UI's API Keys page offers; they name an inference target, not a management right, so on the Loadout API they read only |

A read-only key gets 403 on any POST/PUT/PATCH/DELETE and on every admin route,
including admin GETs such as `/api/secrets` and `/api/keys` (so it cannot read
or mint credentials). It may open `/ws`. Unknown scope labels are refused with
400 when creating a key (a typo must not become an admin key); a stored label
the code does not know is treated as read-only.

Keys created before scopes were enforced have no scope and keep full access. The
scope cannot be changed afterwards: revoke the key and create another. The first
key from `bootstrap` has no scope (admin) unless `scope=` is given.

Scopes do not restrict anything on the model servers (vLLM, Open WebUI); those
do not read this key store.

### First key and lockout safety

`POST /api/keys/bootstrap?name=<n>[&scope=<s>]` creates a key only if

1. no keys exist (checked and written atomically), and
2. the caller connects from loopback inside the container, with no
   `X-Forwarded-For` / `X-Real-IP` / `Forwarded` header.

```bash
docker exec loadout-manager curl -sX POST 'http://127.0.0.1:8800/api/keys/bootstrap?name=admin'
```

It returns the key once. After that it answers 409. Every other source,
including the LAN, Caddy and Docker's bridge gateway, gets 403.

Why loopback and not a one-time token in the logs: the token would sit in
`docker logs` (and anything that ships them) until used, and a leaked or
replayed log line is a credential. Loopback needs no secret at rest, and
reaching it already requires `docker exec` on the host, which is the same power
`docker.sock` gives. The relay-header check covers a proxy running in the
container's network namespace, which would otherwise make everyone look local.

Recommended order to turn enforcement on:

1. Deploy this change (enforcement still off). Check the logs for the warning.
2. Confirm you can sign in at `https://ai.local/loadout/` and that you are in
   `LOADOUT_ADMIN_GROUP` (open Settings; Secrets should load).
3. Create a key: bootstrap command above (or the API Keys page). Store it.
4. Set `LOADOUT_REQUIRE_AUTH=true` in `docker/.env`. It is read per request, so
   no restart is needed; `docker compose ... up -d loadout-manager` is not
   required.
5. Check from another machine that `curl -i http://<host>:8800/api/secrets`
   returns 401 and `-H "X-API-Key: nk_..."` returns 200.

Recovery if you lock yourself out: edit `docker/.env` on the host, set
`LOADOUT_REQUIRE_AUTH=false` (takes effect immediately), or use the key.

Host scripts that call `localhost:8800` (`scripts/start-all.sh`,
`scripts/update-system.sh`) pass `X-API-Key: $LOADOUT_API_KEY` when that
variable is set. Without it they get 401 once enforcement is on.

Direct `http://<host>:8800` in a browser: reads on the allowlist and the UI
files load, but every other page gets 401, because browsers cannot send a key.
Use `https://ai.local/loadout/`.

`/ws`: the handshake must come from an allowed origin (always) and, with
enforcement on, carry a key or trusted-proxy identity. Browsers cannot set
headers on a WebSocket, so a browser client works through Caddy only. The UI
does not use `/ws` today.

Known limit: the default trusted range `172.16.0.0/12` also contains the bridge
gateway that Docker's userland proxy uses for connections to `localhost:8800`
on the host, so a local host process can present `X-Authentik-Username`.
Narrow `LOADOUT_TRUSTED_PROXIES` to Caddy's exact address or the ai-loadout
subnet to close that.

## CSRF (FR-03)

CORS now lists explicit origins, never `*` with credentials. A write
(POST/PUT/PATCH/DELETE) is refused with 403 when:

* it has an `Origin` header that is not allowed, or
* it looks like browser traffic (has `Origin` or `Cookie`) and carries neither
  `X-Requested-With` nor an API key header.

A cross-site page cannot send a custom header without a CORS preflight, which
is denied for foreign origins, and browsers always attach `Origin` to
cross-site writes, so the `/stop`, `/activate/*`, `/api/keys/generate?name=`
attacks from the issue no longer work. `curl`, scripts and Alertmanager send
neither header and keep working. `POST /api/alerts/webhook` is exempt.

Allowed origins: `http`/`https` for `WORKSTATION_HOST`, `ai.local`, `localhost`
and `127.0.0.1`, on the default port and on `:8800`, plus `LOADOUT_ALLOWED_ORIGINS`
(comma-separated full origins, `*` ignored). Other ports on those hosts (Open
WebUI, Grafana, ...) are deliberately not allowed. An origin that is an IP
literal equal to the request's own `Host` header is also allowed, so the UI
works when the box is browsed at its LAN IP even if that is not
`WORKSTATION_HOST`; a DNS-rebinding page has a hostname origin and never
matches.

The check runs whether or not `LOADOUT_REQUIRE_AUTH` is on. CORS origins are
computed at startup (a change to `WORKSTATION_HOST` / `LOADOUT_ALLOWED_ORIGINS`
needs a restart for CORS; the write check re-reads them per request).

The UI sends the header from `ui/src/utils/http.js`, which wraps `window.fetch`
once (imported first in `main.jsx`) and adds `X-Requested-With: kovati-ui` to
same-origin writes. The Vite dev server proxy presents `Origin:
http://localhost:8800` to the backend (`ui/vite.config.js`).

FastAPI's `/docs` "Try it out" does not send the header, so writes from it get
403 when run from a browser; use curl or a key header there.

## Host header allowlist (DNS rebinding)

Every request, in every mode, must carry a `Host` header that names this
machine; otherwise it gets 400. A DNS-rebinding page is served from a hostname
the attacker's DNS controls, so refusing unknown hostnames stops it reading
this API (file previews, service logs, network config) from a victim's browser
on the LAN, which the CSRF check alone does not (reads carry no `Origin`).
Accepted: IP literals, names without a dot (`localhost`, `loadout-manager`),
`*.local` (so `ai.local` and the Caddy hosts), `WORKSTATION_HOST`, hosts of
`LOADOUT_ALLOWED_ORIGINS`, and anything in `LOADOUT_ALLOWED_HOSTS`
(comma-separated; `*.example.com` matches subdomains). If you reach the box by
another DNS name (a tailnet name, a corporate domain), add it there or you will
see `400 Host ... is not allowed`.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `LOADOUT_REQUIRE_AUTH` | `false` | enforce authentication |
| `LOADOUT_TRUSTED_PROXIES` | `172.16.0.0/12` | CIDRs whose `X-Authentik-*` headers are believed |
| `LOADOUT_ADMIN_GROUP` | `authentik Admins` | Authentik group with admin rights |
| `LOADOUT_ALLOWED_ORIGINS` | empty | extra browser origins for writes and CORS |
| `LOADOUT_ALLOWED_HOSTS` | empty | extra Host names accepted (DNS-rebinding allowlist) |
| `WORKSTATION_HOST` | `10.10.10.2` | also added to the allowed origins |
