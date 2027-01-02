# Loadout Manager API: authentication, roles and CSRF

Covers FR-02 (#120) and FR-03 (#121). Code: `loadout-manager/api/access.py`,
`api/keys.py`, `main.py`. Tests: `tests/test_api_secure_by_default.py`,
`tests/test_csrf.py`, `tests/test_api_access.py`, `tests/test_env_unavailable.py`.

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
confirmed sign-in works through `https://ai.local/loadout/`. The Settings page
refuses it while [no admin could get in](#turning-sign-in-on-from-the-settings-page).

### What enforcement protects (default-deny)

Everything is protected except:

* `GET`/`HEAD`: `/status`, `/loadouts`, `/health`, `/metrics`, `/api/setup/status`,
  `/api/auth/status`, `/api/metrics/{gpu,system,containers}`, `/api/services`
  (list only), `/api/activity`, `/api/training/status`
* the built UI files (`static/`, only paths that are real files, plus `/`)
* `POST /api/alerts/webhook` (Alertmanager)
* `POST /api/keys/bootstrap` (guards itself, see below)
* `OPTIONS` (CORS preflight)

`/api/activity` is open because the dashboard polls it without credentials, so
its events carry no alert text (name and severity only; the rest is in
`/api/alerts/history`) and no assistant backend URL (#409). A line for a
deleted storage item, vector collection or backup uses fixed wording without the
item's name ("deleted a file under datasets", "deleted a collection", "deleted a
backup"); a service restart names the service, and a missed scheduled switch
names the loadout and its time. These delete and restart lines
carry no error text, command output or host path; those are in the
loadout-manager log. The lines of a [switch or Stop](#how-a-switch-or-stop-ended)
name loadouts and services and give the reason that `/status` gives in
`last_error`; a scheduled switch that was not started gives the refusal's reason,
cut before any configuration it quotes.

So `/api/storage/*` (including `preview`), `/api/services/*/logs`, `/api/network`,
`/api/stack/images`, `/api/operations/*`, `/api/traces`, `/api/metrics/*/history`
(the Prometheus-backed Monitor graphs), `/schedule`, `/docs`,
`/openapi.json` and `/ws` all need credentials. A new route is protected until
someone adds it to `OPEN_READ_PATHS` in `api/access.py`. The test
`test_every_route_is_protected_unless_allowlisted` walks the route table to
enforce this.

The service log routes are open to any signed-in user and to read-only keys.
They, and the streams that carry command output (stack update, setup, backup),
blank secret values first (#480): the secret-named values of `docker/.env`,
`NAME_PASSWORD=...` forms and URL passwords. That is a filter, not a guarantee:
a credential a service generates itself and prints without such a name gets
through. `docker logs` on the host is not filtered.

Credentials, either one:

* an API key: `Authorization: Bearer nk_...` or `X-API-Key: nk_...`
* the Authentik identity header `X-Authentik-Username`, **only** when the socket
  peer is in `LOADOUT_TRUSTED_PROXIES`. The default is exactly Caddy's fixed
  address on the `ai-loadout` network (`172.29.250.254/32`, see
  [Trusted proxy](#trusted-proxy)). `X-Authentik-Groups` is trusted under the
  same rule. From any other source both headers are ignored, in every mode,
  including appliance mode (`KOVATI_OS_MODE=appliance`, which used to accept
  the header from anyone when enforcement was off).

Appliance mode (`KOVATI_OS_MODE=appliance`) turns enforcement on exactly like
`LOADOUT_REQUIRE_AUTH=true`. Since #284 it is read like the other settings here:
the process environment first, then `docker/.env`, per request, so setting it on
the Settings page applies at once (no recreate), with the same lockout-safe
order of steps as below. Only `workstation` and `appliance` are accepted
(`PATCH /api/config/KOVATI_OS_MODE` answers 400 otherwise; an unknown value
hand-edited into `docker/.env` counts as `workstation`). `GET /status` reports
the mode in effect as `system_mode`, which is what the UI switches on.
In appliance mode Settings > Configuration shows an admin the mode, so that it
can be set back there, and no other setting. Everyone else sees only that the
configuration is managed by the administrator.

### Roles

These need the admin role on top of authentication: `/api/admin/*`,
`/api/secrets*`, `/api/keys*`, `/api/config*`, `DELETE /api/storage/file`, and
(#161) the routes that change the host or destroy data:

* every write under `/api/setup/` (the wizard writes `docker/.env` and provisions;
  `GET /api/setup/status` stays open, the UI asks it before anyone signs in),
* `POST /api/stack/update` and `POST /api/stack/rollback/*`,
* `POST /api/backup/restore/*` and `DELETE /api/backup/{id}`,
* `DELETE /api/vectors/collections/{name}` (drops a Qdrant collection and its points),
* user management is all under `/api/admin/users` (list, create, edit, delete,
  and `POST /api/admin/users/{id}/promote|demote`), so the `/api/admin` prefix
  above covers it. The `/api/auth/users` routes Settings > Auth used were removed
  in #288 and answer 404; `GET /api/auth/status` stays open (see above).
  `DELETE /api/admin/users/{id}` also refuses (409), even for an admin, the only
  active admin and (#607) any account whose Authentik `type` is not `internal` or
  `external`: service accounts, or a type that is missing or unknown. Delete
  those in Authentik,
* every write under `/loadouts` (custom loadouts) and `/api/assistant` (saved
  configs and their keys, activating a config, probing URLs, and chat, whose
  tools edit loadouts without a confirmation step),
* (#216) `POST /activate/{profile}`, `POST /stop`, `POST /api/services/{name}/start|stop`
  and `POST /api/backup/run`: switching or stopping the GPU loadout, starting or
  stopping a service and triggering a backup. The same applies to the Operations
  page's routes for these, `POST /api/operations/backup` (the same backup run) and
  `POST /api/operations/restart-service` (force-recreates a service; restarts a database
  container without recreating it),
* (#302) `POST /api/training/start|stop|export`,
  `POST /api/models/vllm/activate|download` (and `.../download/cancel`, #361),
  `DELETE /api/models/vllm/incomplete/{name}` (deletes a partial download, #398),
  `POST /schedule` and
  `DELETE /schedule/{id}`: starting GPU work, repointing a vLLM slot, pulling
  large models and changing scheduled loadout switches,
* (#328) `PATCH /api/operations/alert-routing` and `POST /api/alerts/channels/test`:
  rewriting Alertmanager's routing and sending a notification through every
  channel. `PATCH /api/backup/config`, `PATCH /api/network` and
  `POST /api/models/load-lora` (501 or no-op today) are gated the same way,
* (#353) `POST /api/models/local/register` (links a model directory into the
  vLLM model directory), `POST /api/mcp/test` and `POST /api/mcp/{name}/test`
  (open an MCP session on the probed server; every write under `/api/mcp` is
  admin) and `POST /api/operations/system-update` (501 today, gated before it
  can do anything).

(The read-only backup/stack/setup GETs stay ordinary.)

Through Caddy, "signed-in user" means one who may open that address
([Who can open which app](runbooks/authentik-https.md#who-can-open-which-app)): the
Dashboard takes the Developer group, `https://ai.local/v1` the one for Open WebUI.

Writes that stay open to any signed-in user, on purpose (#353 sweep):

* `POST /api/vectors/search`: a read-only similarity query; POST only because
  the query vector is in the request,
* `POST /api/voice/transcribe` and `POST /api/voice/synthesize`: using the voice
  services the active loadout already runs; nothing is stored or changed,
* `POST /api/alerts/webhook`: Alertmanager, authenticated by its own bearer
  token (see "Alertmanager webhook" below), not by a user,
* `POST /api/keys/bootstrap`: answers only on loopback inside the container
  while no admin key exists (see "First key and lockout safety" below).
In appliance mode the setup writes are gated too: `main.py` used to skip
authentication for every `/api/setup` path there.

* An API key counts as admin when its scope is `admin` or it has none (see
  "API key scopes" below). Keys with any other scope are read-only.
* An Authentik user is admin when `X-Authentik-Groups` (group names joined with
  `|`) contains `LOADOUT_ADMIN_GROUP`, default `authentik Admins`, Authentik's
  built-in administrators group. Match is exact.
* Other signed-in users keep everything else (reading
  storage, ...) and get 403 on the routes above.

`/api/keys*` and `/api/config*` are in the admin set because a non-admin who
could mint a key (keys are admin) or turn `LOADOUT_REQUIRE_AUTH` off would
otherwise escalate.

### Storage browsing (`/api/storage/list`, `/preview`, `/detail?type=filesystem`)

Read-only keys and non-admin users may call these, so they read the data
directories only: `datasets/`, `outputs/`, `models/`, `checkpoints/` and
`training/` under `/data` (`READABLE_ROOTS` in `api/storage.py`). The rest of
`/data` answers 403, for every role, admins included: `backups/` (a run holds a
copy of `docker/.env`), `loadout-manager/` (keys, the assistant's provider keys,
the VPN key, Alertmanager's receivers) and other services' state. The Hugging
Face token files (`token`, `stored_tokens`) under `models/` are refused too.

* The path is checked after symlinks are resolved: a link in a data directory to
  a refused place is refused, and a listing describes it as a link only.
* Listing `/data` itself shows the readable directories only.
* `preview` reads at most 256 KiB of a file (`truncated` says when that cut the
  answer short).
* `GET /api/storage/summary` still reports the size of `backups/`, marked
  `"browsable": false`. Backup runs are listed by `GET /api/backup/history`.

Do not put credentials under the readable directories. A new directory under
`/data` is not readable until it is added to `READABLE_ROOTS`.

### Assistant backend URL (`/api/assistant/test`, `PUT /api/assistant/config`, `/api/assistant/configs`)

`POST /api/assistant/test` sends one `GET <base_url>/models` from inside the
loadout-manager container and returns the status or the error text. With
enforcement on it is admin-only (above). With enforcement off, which is the
default, anyone who can reach the API can call it, exactly as they can `PUT` the
backend URL and then chat. So the URL is restricted the same way on both routes,
and a URL the test refuses cannot be saved either:

* only `http` and `https`;
* no userinfo (`user:password@`), query or fragment (422): the key has its own
  write-only field. A config saved before this rule keeps working, `GET
  /api/assistant/config` and `/configs` show those parts as `***`, and the URL
  has to be re-entered without them the next time it is saved;
* link-local addresses (`169.254.0.0/16`, `fe80::/10`, which is where cloud
  instance-metadata services live), the metadata addresses `169.254.169.254`,
  `fd00:ec2::254` and `100.100.100.200`, the names `metadata.google.internal`,
  `metadata` and `instance-data`, and multicast/broadcast are refused (422). The
  check covers literals in any form the OS accepts (`2852039166`, `0xa9fea9fe`,
  IPv4-mapped IPv6) and names that resolve to such an address;
* loopback, private (RFC 1918), shared (`100.64.0.0/10`) and public addresses
  stay allowed: a model server is normally on this machine (`localhost`,
  `host.docker.internal`, a managed container) or the LAN;
* redirects are not followed;
* the stored API key is only sent to the endpoint it was saved for (#140): a
  changed base URL, region, provider or Bedrock authentication drops it unless
  the same request brings a new one. A test of an edited form uses that config's
  stored key only while the endpoint is unchanged, and a test of a config not yet
  created (`POST /api/assistant/configs/test`) uses no stored key;
* the same rules apply to every saved config (`/api/assistant/configs*`) and to
  the Anthropic provider's base URL, which must also be `https` unless the host
  is local, on the LAN or a single-label container name (the key travels in the
  request). The Bedrock endpoint is never a URL: it is derived from a region that
  matches `^[a-z]{2}(-[a-z]+)+-[0-9]{1,2}$` as `bedrock-runtime.<region>.amazonaws.com`.

What this does not do: it is not an allowlist, so with enforcement off the probe
can still tell whether a LAN host/port answers (open vs refused vs timeout).
Turn enforcement on (`LOADOUT_REQUIRE_AUTH=true`) to limit the route to admins.
The check resolves the name once before the request; a DNS record that changes
between the check and the request is not covered.

### API key scopes

A key's `scope` is enforced. Create keys with `POST /api/keys` `{"name", "scope"}`
(what the UI sends) or `POST /api/keys/generate?name=&scope=`; the response and
`GET /api/keys` carry `scope` and the effective `access`.

| scope | access | meaning |
|---|---|---|
| none / `admin` | `admin` | full operator credential, every route |
| `read-only` | `read-only` | GET/HEAD on non-admin routes only |

A read-only key gets 403 on any POST/PUT/PATCH/DELETE and on every admin route,
including admin GETs such as `/api/secrets` and `/api/keys` (so it cannot read
or mint credentials). It may open `/ws`. Unknown scope labels are refused with
400 when creating a key (a typo must not become an admin key); a stored label
the code does not know is treated as read-only.

Retired labels (#214): `all-inference`, `vllm-4gpu`, `vllm-embed` and
`vllm-pair-a` named an inference target but only ever meant read-only. A stored
key with one is rewritten to `read-only` the next time the key store is read
(same secret, same access; the old label is kept in the store file as
`former_scope`). A create request that still sends one succeeds and returns a
key with `scope: "read-only"`, and logs a warning, so existing scripts keep
working. Update them to send `read-only`.

Keys created before scopes were enforced have no scope and keep full access. The
scope cannot be changed afterwards: create another key, then
[revoke the old one](#replacing-and-revoking-keys). The first key from
`bootstrap` has no scope (admin) unless `scope=` is given.

These keys are for the Loadout API only. Scopes do not restrict anything on the
model servers (vLLM, Open WebUI); those do not read this key store, and vLLM
takes no key at all.

### Replacing and revoking keys

To replace a key, create the new one first, move what uses it over, then revoke
the old one (Expose > API Keys, or `DELETE /api/keys/<name>`). The host scripts
use the key in `LOADOUT_API_KEY` (their environment, else `docker/.env`;
`healthcheck.sh` reads only its environment): put the new one there before you
revoke the old one.

If the key file cannot be written (a read-only folder, a full disk), creating or
revoking a key answers 500 and says that nothing was changed: no key is added,
and the one to revoke is still accepted.

While sign-in is on, revoking the last admin key answers 409 and removes
nothing: create another admin key first. An Authentik admin signed in through
`https://ai.local/loadout/` may still revoke it, because they can create a new
one there. The host scripts have no working key until the new one is in
`LOADOUT_API_KEY`.

### First key and lockout safety

`POST /api/keys/bootstrap?name=<n>[&scope=<s>]` creates a key only if

1. no admin key exists (checked and written atomically), and
2. the caller connects from loopback inside the container, with no
   `X-Forwarded-For` / `X-Real-IP` / `Forwarded` header.

```bash
docker exec loadout-manager curl -sX POST 'http://127.0.0.1:8800/api/keys/bootstrap?name=admin'
```

It returns the key once. While an admin key exists it answers 409. Every other
source, including the LAN, Caddy and Docker's bridge gateway, gets 403.

The same command makes a new admin key when only read-only keys are left (leave
`scope` out, and pick a name that is not taken); the other keys stay. With a key
file that cannot be read, or has a damaged entry, bootstrap is refused as before
and the file is left as it is.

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
`LOADOUT_REQUIRE_AUTH=false` (takes effect immediately), or use the key. With no
admin key left, the bootstrap command above makes one.

### Turning sign-in on from the Settings page

`PATCH /api/config/<key>` (Settings > Configuration) answers 409, with nothing
saved, to a change that turns sign-in on (`LOADOUT_REQUIRE_AUTH`, or
`KOVATI_OS_MODE=appliance`) while no admin could get in afterwards. One of
these is needed:

* an admin API key in the key file: scope `admin`, or none. A read-only key
  does not count, nor does `LOADOUT_API_KEY` unless it is such a key. Create one
  on Expose > API Keys and keep it;
* a request that comes through Authentik as a member of `LOADOUT_ADMIN_GROUP`,
  that is, the change is made at `https://ai.local/loadout/` by an admin.

While the key file cannot be read, only the second one works. A setting that the
process environment overrides is saved without this check, as it has no effect.
Editing `docker/.env` on the host is not checked either. The page asks for
confirmation before it saves either change.

While sign-in is on, the same call also checks that an admin can still get in
before saving `LOADOUT_ADMIN_GROUP` or `LOADOUT_TRUSTED_PROXIES`, clearing them
included (409, nothing saved). One of these is needed:

* an admin API key in the key file, as above;
* your own Authentik sign-in still counting as admin with the new value: you are
  a member of the group, and your requests come from a trusted proxy.

To change either one on the host, edit its line in `docker/.env` (removing the
line restores the default). It applies at the next request, without a restart.

Host scripts that POST to `localhost:8800` (`scripts/start-all.sh`,
`scripts/update.sh` with `UPDATE_REACTIVATE_LOADOUT=1`,
`scripts/update-system.sh driver`) send `Authorization: Bearer $LOADOUT_API_KEY`,
taken from the environment or, when it is not exported, from `docker/.env`. The
key is passed to curl on stdin, never on its command line, so `ps` does not show
it. Without a key they get 401 once enforcement is on (#394).

`scripts/validate-phase06.sh` sends the same key with its requests to the manager,
and says so when the manager refuses it.

In appliance mode `GET /status` needs a key too. `start-all.sh`, `deploy-ui.sh`
and `deploy-phase06.sh` send the same one to see a running loadout switch, or
other work of the manager that a restart would cut off, before they restart
loadout-manager. Without a key the manager accepts, they warn that they cannot
see either and restart it.

Direct `http://<host>:8800` in a browser: reads on the allowlist and the UI
files load, but every other page gets 401, because browsers cannot send a key.
Use `https://ai.local/loadout/`.

`/ws`: the handshake must come from an allowed origin (always) and, with
enforcement on, carry a key or trusted-proxy identity. Browsers cannot set
headers on a WebSocket, so a browser client works through Caddy only. The UI
does not use `/ws` today.

Live connections follow changes to access settings and keys. `/ws` and the event
streams (service logs, stack update, backup, setup, database waits) are checked
again about once a second against `docker/.env` and the key file, and closed when
those no longer admit them: `/ws` with code 1008, a stream after the line
`Live view closed: ...`. What a stream was showing runs on. A `docker/.env` or
key file that cannot be read closes nothing: it counts as last read.

### When docker/.env cannot be read (503)

The switches above live in `docker/.env`. If that file is there but cannot be
read (no permission, an I/O error, bytes that are not UTF-8, something that is
not a file, a file that has lost every setting it had, or an unfinished write of
it), the API cannot tell what they say and fails closed:

| `docker/.env` | A request that needs sign-in |
|---|---|
| readable | as the settings in it say |
| unreadable, sign-in was on when last read | 503 |
| unreadable, sign-in was off when last read | allowed, as before |
| unreadable, never read since loadout-manager started | 503 (but an emptied file with no unfinished write is then allowed: sign-in off) |
| missing | allowed: no settings, the defaults apply (sign-in off) |

* The 503 body is `{"detail": {"message": "Access settings are unavailable:
  docker/.env cannot be read, ..."}}`. A valid API key or an Authentik sign-in
  does not get past it: the way back in is the file on the host.
* `/health`, `/metrics`, the dashboard's own reads and the UI files (the
  allowlist above) keep answering. In appliance mode those reads still need
  credentials if the mode was read before; if the file was never read, the mode
  is unknown and they are open.
* The other settings from the file (admin group, trusted proxies, allowed hosts
  and origins, webhook token) also stay as last read. If the file was never
  read, the Alertmanager webhook answers 503 as well, and so does the model
  endpoint on `:8801` (it cannot tell whether a key is set). If it was read,
  `:8801` keeps asking for the keys as last read.
* Security Policies (`GET /api/admin/security-policies`) is refused with the same
  503, so the Admin page shows that message in place of the values and no
  `require_auth_source` is returned. (The API's value for this state,
  `unreadable`, can appear in a response only if the file stops being readable
  while that request is already being handled.)
* "Sign-in was off" is what was last *read*. If you turn sign-in on with an edit
  that also makes the file unreadable, it is not on: check for the 401 below.
* A missing file does not happen to a running container: compose will not start
  loadout-manager without `docker/.env`, and the mount keeps the file.
* A write is unfinished by the same rule that makes a settings save answer 409:
  a `.env.bak-write-*` in `docker/` or `docker/env-pending/` that does not hold
  what `docker/.env` holds. For the first 10 seconds after that copy was written
  the write counts as running: the settings as last read are used and nothing is
  refused. A copy equal to `docker/.env`, and a copy under another name, change
  nothing.
* The loadout manager cleans up temporary files left by an interrupted save, in
  `docker/`, `docker/env-pending/` and its data folder: one it has seen
  unchanged for ten minutes is removed. This never removes a `.env.bak-write-*`
  or a backup, and nothing in the two `docker/` folders while a write is
  unfinished. In its container `docker/` is read-only: what a host script left
  there, the next script that looks for an unfinished write removes, and the
  manager's log names it once.
* Not detected: a file with no unfinished write beside it that was cut short but
  still holds some settings, or that is valid UTF-8 with wrong content, is read
  as it is. So is an empty file that was never read with settings in it
  (defaults, sign-in off).

**Getting back in.** All on the host, from the repository root. Confirm the
cause first; the log names the type of error once, when it starts, and never
the file's content:

```bash
docker logs loadout-manager 2>&1 | grep 'Cannot read docker/.env'
```

A garbled, cut or emptied file can be what an interrupted write left. Then a
copy of the content being written is still there, and this says where it is and
how to put it back (it prints nothing when no write is unfinished):

```bash
bash -c 'source scripts/lib/env-file.sh; env_file_complete docker/.env'
```

1. `PermissionError`: `ls -l docker/.env`. It must be a regular file that the
   container's root user can read (who must also be able to list `docker/` and
   `docker/env-pending/`). Give it back to the user who runs the stack
   and keep it private: `sudo chown "$USER" docker/.env && chmod 600 docker/.env`.
   With Docker user namespaces or a network file system, root in the container
   may not be that owner; fix the mapping or the mount rather than making the
   file world-readable (it holds every secret).
2. `UnicodeDecodeError`: find out what is in the file. `file docker/.env` names
   the encoding, and this prints the numbers of the lines that are not UTF-8
   (numbers only, the lines can hold secrets):
   `LC_ALL=C.UTF-8 grep -naxv '.*' docker/.env | cut -d: -f1`.

   **A few bad lines** in a file that is otherwise fine: copy the file first,
   then re-type those values in an editor and save as UTF-8.

   ```bash
   (umask 077 && cp docker/.env "docker/.env.bak-encoding-$(date +%Y%m%d-%H%M%S)")
   ```

   **The whole file** in another encoding: run the block below from the
   repository root, with `from=` set to what `file` said: `utf-16` for `UTF-16`,
   `latin1` for `ISO-8859`, `cp1252` for `Non-ISO extended-ASCII`. For anything
   else, restore a backup or re-type the file. Do not convert by hand: with the
   wrong `-f`, `iconv` can report success and write garbage that is valid UTF-8,
   which lifts the 503 with sign-in off. The block copies the file, converts into
   a second file, and writes that into `docker/.env` only if it is valid UTF-8,
   has no NUL bytes and has the same setting names as before. It refuses a
   `latin1` / `cp1252` conversion of a file that already has UTF-8 text in it.

   <!-- tests/test_env_encoding_doc.py runs this block -->
   ```bash
   from=CHANGE-ME
   f=docker/.env
   b=$f.bak-encoding-$(date +%Y%m%d-%H%M%S)
   t=$f.bak-converted
   names() { tr -d '\000\376\377' < "$1" | LC_ALL=C grep -a -o '^[A-Za-z_][A-Za-z0-9_]*='; }
   mixed() { LC_ALL=C.UTF-8 grep -ax '.*' "$1" | LC_ALL=C grep -q '[^[:print:][:space:]]'; }
   if (umask 077 && cp "$f" "$b" && rm -f "$t" && iconv -f "$from" -t utf-8 "$b" > "$t") &&
     { [ "$from" = utf-16 ] || ! mixed "$b"; } &&
     iconv -f utf-8 -t utf-8 "$t" > /dev/null &&
     [ "$(tr -dc '\000' < "$t" | wc -c)" -eq 0 ] &&
     [ -n "$(names "$t")" ] &&
     [ "$(names "$b")" = "$(names "$t")" ]
   then
     if cat "$t" > "$f"; then
       rm -f "$t"
       echo "converted; the original is kept in $b"
     else
       echo "WRITE FAILED: $f may be incomplete. Restore it from $b now: cat $b > $f"
     fi
   else
     echo "NOT converted; $f is unchanged (copy, if made: $b)"
   fi
   ```

   `cat` writes into the same file, so its owner and mode stay and the container
   sees the change. Keep the copy until the check at the end of this section has
   passed. After `WRITE FAILED` (a full disk, say), free space and restore the
   copy before anything else: a file cut short can read as sign-in off.
3. `IsADirectoryError`: something put a directory there. Remove it, restore
   the file from a backup (or create it with `bash scripts/init-secrets.sh`) and
   restart loadout-manager.
4. `OSError`: an I/O error. Check `dmesg` and the disk before writing anything;
   restore the file from a backup if it is damaged.
5. `EmptyEnvFile`: the file holds no settings, although it did when last read.
   Restore it from a backup by writing into it (`cat <backup> > docker/.env`).
   If you cleared it on purpose, leave this state by writing at least one setting
   line into it (the file then applies as written: without a sign-in line,
   sign-in is off), or by restarting loadout-manager (the empty file then reads
   as no settings: sign-in off).
6. `UnfinishedWrite`: run the `env_file_complete` command above. It says where
   the copy is and how to restore or remove it. Either one applies at the next
   request, without a restart.

**Restart or not.** A change of owner or mode, and an edit that writes into the
same file, apply at the next request. loadout-manager mounts the file itself,
so a tool that saves by writing a new file and renaming it over the old one
(`sed -i`, `mv`, some editors) leaves the container with the old one. Run
`docker restart loadout-manager` (not during a loadout switch, nor while
`GET /status` names work under `busy`) if it still
answers 503, and also if it was started while the file was unreadable: the CORS
origins are built at start.

**Do not restart before the file is fixed**: the settings as last read are lost.
A file that cannot be read (permission, encoding, I/O error, a directory, an
unfinished write) then gets 503 for everything that needs sign-in. An emptied,
comment-only or NUL-filled file with no unfinished write is not refused: **it
reads as sign-in off after a restart, and the API is open.** Restore it before
restarting, and before anything else restarts loadout-manager (a reboot does).

**Then check** that the API answers normally:
`curl -i http://<host>:8800/api/secrets` answers 401 with sign-in on, not 503.
A 200 there means sign-in is now off: compare the sign-in lines with your copy
(`grep -E '^(LOADOUT_REQUIRE_AUTH|KOVATI_OS_MODE)=' docker/.env`) and set them
again. Only when the answer is right, remove the copies; each one holds every
secret: `rm -f docker/.env.bak-encoding-* docker/.env.bak-converted`.

### When the API key file cannot be read (503)

The API keys are in `/data/loadout-manager/api_keys.json`. If that file is there
but cannot be read (no permission, not JSON, a folder), a request that needs
sign-in and has only an API key to do it with answers **503**, `API keys cannot
be checked right now: ...`: the key is not known to be wrong, and nobody is let
in by it. A sign-in through Authentik works as before, a request without a key
gets 401 as before, and what is open without credentials stays open; a new `/ws`
is refused. The loadout-manager log names the file. Repair or restore it on the
host; it is read again at the next request.

A missing or empty file holds no keys (401). A file in which only some entries
cannot be used keeps accepting the others; `GET /api/keys`, creating and
revoking answer 503 until it is repaired on the host.

### Trusted proxy

Caddy is the only thing that may vouch for an Authentik identity. It reaches
loadout-manager over the `ai-loadout` network, and the default trusted set is
exactly its address there, `172.29.250.254/32`:

* `docker/compose.loadout.yml` pins the network's subnet (`LOADOUT_NET_SUBNET`,
  default `172.29.250.0/24`);
* `docker/compose.caddy.yml` gives Caddy a fixed address on it
  (`CADDY_LOADOUT_IP`, default `172.29.250.254`);
* `api/access.py` trusts `CADDY_LOADOUT_IP`/32 unless `LOADOUT_TRUSTED_PROXIES`
  is set explicitly. A malformed list trusts nobody.

This replaced `172.16.0.0/12`, which contains the bridge gateway (`.1`).
Docker's userland proxy presents the gateway as the source of every connection to
the published port, so any process on the host could send
`X-Authentik-Username` / `-Groups` to `localhost:8800` and be treated as a
signed-in admin. Verified with a throwaway network: a connection from Caddy's
address arrives from `172.29.250.254`, one from a host process to the published
port arrives from `172.29.250.1`.

Why a fixed address and not resolving `caddy` at request time: a lookup on every
authenticated request needs a cache, and the cache needs invalidating when Caddy is
recreated; the answer can also be a different address from the one the connection
comes from, because a container on two networks is reached over whichever one Docker
resolves first. A pinned address has no moving parts and fails closed. The cost is
the one-time network recreate below, and the address must be outside the range
Docker hands out automatically (it counts up from `.2`), hence `.254`.

Caddy proxies to the name `loadout-manager-caddy`, a network alias that
`docker/compose.loadout.yml` registers on `ai-loadout` only. The plain name
`loadout-manager` exists on both of its networks (`ai-loadout` and
`ai-workstation`), and which address Docker's DNS returns to Caddy (which is on
both too) is not guaranteed; the `ai-workstation` one would not be trusted and
every signed-in user would get 401. The alias has exactly one address.
`loadout-manager` must therefore be recreated (picking up the alias) before the
new Caddyfile is deployed or reloaded, or `/loadout/` answers 502 until it is.

If Caddy ever reaches loadout-manager from another address (say, it is moved off
`ai-loadout`), requests arrive untrusted and get 401: set `CADDY_LOADOUT_IP` or
`LOADOUT_TRUSTED_PROXIES` to match.

**One-time on an existing host.** Docker cannot change a network's subnet in
place, and `docker compose up` on the new file would stop loadout-manager and then
fail to remove the network while Caddy is attached (checked with Compose 5.8).
`scripts/deploy-phase06.sh`, `deploy-ui.sh` and `start-all.sh` therefore refuse to
run (before stopping anything) while `ai-loadout` still has the old subnet. Recreate it:

```bash
docker stop caddy
docker compose -f docker/compose.loadout.yml down
docker network rm ai-loadout 2>/dev/null || true
docker compose -f docker/compose.loadout.yml up -d
docker compose -f docker/compose.caddy.yml up -d     # recreated with the fixed address
docker exec loadout-manager python -c 'from api import access; print(*access.trusted_proxies())'   # 172.29.250.254/32
```

If `172.29.250.0/24` is taken (`docker network ls`; `docker network inspect`), set
`LOADOUT_NET_SUBNET` and `CADDY_LOADOUT_IP` in `docker/.env` first.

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

The check runs whether or not `LOADOUT_REQUIRE_AUTH` is on.

**When a change takes effect.** The CORS response headers are built once, when
loadout-manager starts: after changing `WORKSTATION_HOST` or
`LOADOUT_ALLOWED_ORIGINS` (docker/.env or the Settings page), restart
loadout-manager for CORS to follow. The write check above re-reads both on every
request, so a new origin can make writes at once; only a cross-origin page *reading*
responses waits for the restart. Rebuilding the CORS middleware per request was not
worth the code: the UI is same-origin and needs no CORS, and the list almost never
changes. (The Settings page description says so too.)

The UI sends the header from `ui/src/utils/http.js`, which wraps `window.fetch`
once (imported first in `main.jsx`) and adds `X-Requested-With: kovati-ui` to
same-origin writes. The same wrapper puts the mount point in front of API paths
when the UI is served under `https://ai.local/loadout/` (see
[caddy-subpaths](runbooks/caddy-subpaths.md)). The Vite dev server proxy presents `Origin:
http://localhost:8800` to the backend (`ui/vite.config.js`).

FastAPI's `/docs` "Try it out" does not send the header, so writes from it get
403 when run from a browser; use curl or a key header there.

## Alertmanager webhook

`POST /api/alerts/webhook` cannot present an API key (Alertmanager has no way to
get one) and used to be open to the whole LAN, so anyone could fill the alert
history and activity feed with fake alerts. It now takes a shared secret:

* `ALERTMANAGER_WEBHOOK_TOKEN` in `docker/.env` (generated by
  `scripts/init-secrets.sh`, listed in `config.MANAGED_SECRETS`, rotatable from the
  Secrets page, which recreates alertmanager).
* `configs/alertmanager/alertmanager.yml` sends it as `Authorization: Bearer ...`
  (`http_config.authorization.credentials_file: /tmp/webhook-token`). Alertmanager
  cannot read environment variables in its config, so the compose entrypoint writes
  the variable to that file (mode 600) before starting it. No secret is in the repo.
* loadout-manager compares in constant time and reads `docker/.env` per request, so
  rotation needs no loadout restart. The check runs before the body is parsed.
* Independent of `LOADOUT_REQUIRE_AUTH`; the token is not an API key and opens nothing else.

**Not set yet = still open.** A host whose `docker/.env` predates the setting keeps
working (alerts are not dropped on upgrade) and loadout-manager logs a warning at
startup. Add the token and recreate alertmanager:

```bash
bash scripts/init-secrets.sh --ensure-webhook-token     # adds it only if missing; prints nothing secret
docker compose -f docker/compose.monitoring.yml up -d alertmanager
```

`scripts/deploy-phase10.sh` runs the first command for you.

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

Before saving `LOADOUT_ALLOWED_HOSTS` or `LOADOUT_ALLOWED_ORIGINS`, clearing them
included, `PATCH /api/config/<key>` (Settings > Configuration) checks that this
page stays reachable: the `Host` and `Origin` of the request that saves must
still be accepted with the new value (409, nothing saved). To change either one
on the host, edit its line in `docker/.env`; it applies at the next request, the
CORS headers apart (see "When a change takes effect" above).

## Error responses (#289)

Every error response of the API, whatever its status, has one body:

```json
{"detail": {"message": "AlertManager config not found; see the loadout-manager log"}}
{"detail": {"message": "Invalid Alertmanager config; nothing was written",
            "errors": ["route.receiver 'nope' is not a defined receiver"]}}
```

* `message` is always there. It is fixed text chosen by the route: it never
  carries a path inside the container or on the host, an exception's text, or an
  upstream service's reply (#364/#367); those go to the loadout-manager log.
* One exception to the fixed text: when a container exits right after
  `POST /api/services/{name}/start`, `message` is its last log lines, with
  secret values blanked (#480).
* `errors` is there only when there is a list of separate problems: request
  validation (422, FastAPI's `{loc, msg, type}` items; `message` is then
  `"field: problem; ..."`), a custom loadout (`POST/PUT /loadouts`) and the
  Alertmanager routing (`PATCH /api/operations/alert-routing`).
* A few routes add their own fields next to `message` so a client can branch
  without parsing text: `GET /api/admin/status` (`authentik`, `url`) and
  `GET /api/voice/status` (`whisper`, `piper`, `whisper_reason`).
* The access layer's own answers (400 Host not allowed, 403 Origin / CSRF /
  admin only / read-only key, 401 with `WWW-Authenticate: Bearer`, 503 while
  [docker/.env cannot be read](#when-dockerenv-cannot-be-read-503) or
  [the API key file cannot be read](#when-the-api-key-file-cannot-be-read-503))
  use the same body. In appliance mode the 401 used to be the plain text `Unauthorized`.
* An unexpected exception is a 500 with the message
  `Internal server error; see the loadout-manager log`.

Route code keeps raising `HTTPException(status, "text")`; the exception
handlers in `loadout-manager/api/errors.py` give every error this shape.

Not covered: the OpenAI-compatible model endpoint (`api/llm_proxy.py`, its own
app serving `/v1/*`) answers errors in OpenAI's `{"error": {...}}` shape,
which its clients expect.

**For API consumers.** Until #289 `detail` was usually a string (and a raw list
for validation errors). Read `detail.message`; to support both versions, use
`detail.message` when `detail` is an object and `detail` itself when it is a
string. Status codes did not change, except the 200 → 503 below. Later,
`GET /api/traces` went from 502 to 503 when Langfuse answers with another HTTP status.

### Saving a custom loadout that changed meanwhile

`GET /loadouts` gives each custom loadout a `version`, which changes whenever its
stored entry does. A client that sends it back in the body of
`PUT /loadouts/{name}` does not undo a change made since it read the list: the
answer is then 409 with `code: "changed"` next to `message`, and nothing is
written. Read the list again and send the new `version`. Without `version` the
save replaces whatever is stored, as before. A loadout deleted meanwhile is 404
either way. The Loadout page sends it; the loadout assistant does not.

### "Cannot be read right now" is 503

Routes that report on another service answer **503** with the body above when
that service cannot be read. Until #289 they answered 200
`{"available": false, "reason": ...}`, which a script could mistake for data:

| Route | 503 when |
|---|---|
| `GET /api/services` | Docker cannot be queried (was 200 `{}`) |
| `GET /api/stack/images` | Docker cannot be queried |
| `GET /api/operations/services` | Docker cannot be queried |
| `GET /api/operations/logs` | Docker cannot be queried, or the service's container does not exist |
| `GET /api/metrics/containers` | Prometheus cannot be queried |
| `GET /api/metrics/gpu/history`, `GET /api/metrics/system/history` | Prometheus is unreachable, times out, fails every query, or has no data for the range. When only some of its metrics fail, the answer is 200 and each of those has its reason in `error` |
| `GET /api/traces` | Langfuse keys are missing or rejected, Langfuse is unreachable or times out, it answers with another HTTP status, or with something that is not a list of traces |
| `GET /api/admin/users`, `/api/admin/groups`, `/api/admin/oauth2-apps`, `/api/admin/auth-logs` | `AUTHENTIK_TOKEN` is not set, or Authentik refuses or cannot be reached |

When Docker is the source the message is fixed (`Docker cannot be queried; see
the loadout-manager log`): Docker's own error can name its socket path.
Successful answers of these routes still carry `"available": true` for older
clients.

Not changed: fields that say one part of a larger answer is missing stay as they
are (`/status` `gpu_telemetry.available` and `unreadable`, `GET /api/metrics/gpu` `available`,
`GET /api/network` `routes_available` and `interfaces.available`), and so does
`GET /api/training/status`, whose `available: false` means "this API does not
track training jobs", not an outage.

### How a switch or Stop ended

A switch is over, and `switching` false, when its containers have started. A model
server can take about half an hour more to load, or never answer. The Activity
feed has one line for each switch and Stop, whoever started it:

| Outcome | Line |
|---|---|
| the containers started | `loadout '…' started; waiting for … to become healthy` |
| the switch failed, rolled back or not | `switch to loadout '…' failed …`, with the reason of `last_error` |
| a Stop | `stopped loadout '…'`, or `Stop failed: …` |
| a scheduled switch | the same, marked `scheduled`; if refused, `scheduled switch to loadout '…' was not started: …` |

After a start, also one that rolls back a failed switch, the loadout's services
are watched, and one more line says how that went:

- `all services healthy after …`
- at once when it is clear: a service `keeps restarting` (the same judgement as
  "crash loop" in the services list) or `has exited` / `has no container` for a
  minute
- after 40 minutes: `started, not healthy yet after …`, or that it could not be
  told because Docker did not answer. A slow load is not a failure.

A service without a healthcheck counts as healthy once it has run for a minute.
After a problem there is a further line only if all become healthy after all, or
when Docker answers again.

Meanwhile `GET /status` has `health`: `{"state": "waiting" | "not_healthy" |
"unknown", "services": [...]}`, with the services that state is about. It is null
when there is nothing to report: all were healthy when last looked (a later crash
is for the [alerts](runbooks/alerts.md#loadoutservicedegraded) to say), nothing
was started, or loadout-manager has restarted since (except for a training job, below).

The watch ends without a line when a switch or Stop takes the containers down, or
loadout-manager stops. It leaves a training job (`axolotl`) that has ended to the
watch below. A service that is started, stopped or recreated through the
API (Tools, Operations, an image update, a rollback, a secret rotation or a config
change) is no longer watched; the line then names the others. None of this sets
`last_error` or changes `loadout_scheduled_switches_total`.

**How a training job ended.** While the active loadout has a job (`axolotl`),
loadout-manager looks at its container every 15 seconds and writes one line per run:
`loadout 'training-lora-text': axolotl finished after 3 h 12 min`, or `failed (exit
code 1)`, `failed (out of memory)`, `was stopped` (Stop on Tools), `was stopped or
killed (exit code 137)`, or that it has no container any more. "Out of memory" is
the host's memory; a run that ran out of GPU memory normally shows as `failed` with
an exit code, and its container log says why. A failure is written at the second
look. This goes on after a restart of loadout-manager; a job that ended meanwhile is
reported then. `health` is then `{"state": "job_finished" | "job_stopped" |
"job_failed", "services": ["axolotl"]}` until the next switch or Stop, and Tools
shows the same reason on the service's card. The loadout stays active: press Stop,
or switch, to free its GPUs for another one.

**A switch or Stop that a restart cut off.** Before anything is taken down the
manager saves what it is about to do. When it starts and finds that unfinished, it
records what Docker shows, and starts, stops and removes nothing:

- the loadout whose containers can exist then (the old one during the teardown and
  a rollback, the new one while it starts) is active, with the services that run, if
  one of its GPU services runs; otherwise no loadout is active;
- it compares two looks 30 seconds apart, and waits up to 2 minutes for containers
  that exist and do not run yet (after a reboot). Meanwhile `busy` in `/status` says
  so, and activating a loadout, a scheduled switch and starting a GPU service are
  answered **409**. `/stop` works. While Docker does not answer, nothing is changed
  or refused, and it looks again every 30 seconds;
- unless all of the old or all of the new loadout runs, `last_error` and an Activity line
  say which switch was interrupted, and `switch_interrupted` in `/status`
  (`{"from", "to", "started", "loadout", "not_running", "boot_restore",
  "boot_services", "boot_unless_running"}`, `to` null for a Stop) and
  the [SwitchInterrupted](runbooks/alerts.md#switchinterrupted) alert stay until the
  next successful switch or a Stop. A Stop with `keep_resume=true` does not count.

A loadout can then be only partly started: stop it, then activate it again.
`scripts/start-all.sh` waits for that check and says when the loadout it finds
running is incomplete.

At a boot `start-all.sh` also restores the loadout that was still on record when
the restart came (`boot_restore`, with its `boot_services`), which is the case
when it came during a teardown: the old loadout is started again, also when the
teardown was a Stop's.
Not when another switch has taken anything down since (also one that then failed), a
Stop came, a driver update recorded a loadout to resume, or a GPU service of the
interrupted switch runs (`boot_unless_running`). When the restart came later, nothing
is restored. A GPU service that was started by hand beside the old loadout and still
runs also ends it: the manager then goes by what runs, without that message.

If the state file could not be written (`state_not_saved`) and the manager restarts,
the record is the older one. It is given up when one of its GPU services has no
container while a GPU service outside it runs: the loadout that matches what runs is
recorded, or none, and `last_error` then names what runs. Not covered: after an
orderly reboot no GPU container is left, so the older record stays and that loadout
is started.

### A schedule change that cannot be saved is 500

`POST /schedule` and `DELETE /schedule/{id}` answer **500** with the body above
when the schedule file cannot be written. Nothing is changed: a new entry is not
added, and a deleted one stays scheduled. A scheduled switch that cannot be
started because of an error is listed by `GET /schedule` with `last_status`
`failed`.

### An entry that cannot run is named

`GET /schedule` lists an entry as it is, and adds `problems`, a list of
sentences, to one that:

- has a `time` that is not a 24h HH:MM, or `days` that name no day from 0
  (Monday) to 6 (Sunday): it never runs;
- has the same `id` and `time` as an enabled entry above it: it is not run on the
  days both are due;
- names a loadout that is not there, or one that is left out, for example a custom
  loadout whose service was renamed in a compose file (the reason follows).

The file is not changed for this. `DELETE /schedule/{id}` removes every entry
with that `id`; add the ones you want again. A loadout delete and `POST /schedule`
take turns, so that no entry is added for a loadout that is being deleted.

### A schedule file that cannot be used

The schedule is used as a whole or not at all. While the file cannot be read, is
not a list of entries, or holds one entry that cannot be used, no scheduled switch
runs, `GET /schedule` and the changes to it answer **503**, a loadout cannot be
deleted, and the file is not changed. It is tried again about every 30 seconds.
The Activity feed gets one entry when this begins, one when the reason changes and
one when the file can be used again (or is gone). Restarts add none while the last
of these is still in the feed. A read that fails after another reason was given
adds none either, as a failing disk can alternate the two.
`loadout_schedule_file_usable` is 0 meanwhile, and the
[ScheduleFileUnusable](runbooks/alerts.md#schedulefileunusable) alert fires after
5 minutes.

An empty file counts as no scheduled switches. If the scheduler had entries the
last time it looked, the Activity feed says the file is empty; this raises no
alert.

Damage, or a file that has been emptied, is noticed when loadout-manager starts,
not while it is running with a schedule it has already read.

### A missed scheduled switch is reported, not run late

The scheduler starts an entry only in its own minute. When loadout-manager was
down then (restart, reboot, deploy) or the scheduler did not get to it (the
machine slept), the run does not happen, and the next one is at its next
scheduled time. It is reported once (twice if the manager dies while saving the
report), in the log and the Activity feed, and
`GET /schedule` adds two fields to the entry:

| Field | Holds |
|---|---|
| `last_missed` | the latest scheduled time that was missed (Unix time) |
| `missed_count` | how many of the entry's runs that one gap covered |

Both are absent until a run has been missed, and stay after later runs: compare
`last_missed` with `last_run`. `last_status` and `last_error` still describe the
last run that was started or refused; a missed run changes neither, is not
counted in `loadout_scheduled_switches_total` and raises no alert.

Nothing is reported for an entry added, changed or enabled since the scheduler
last looked, for a disabled or deleted one, on the first start, for a time that
daylight saving skips, or for a gap of more than a year. The last look is kept
in `schedule-checked.json` next to the schedule file; without a usable one,
nothing before the start is reported. Restoring an older copy of both files from
a backup can report runs as missed that did happen.

The scheduler cannot tell a clock that was ahead from one that is behind now.
Whenever the clock shows an earlier time than at its last look, missed runs are
looked for again from that time:

- A report for a time that, by this clock, is still to come is removed from the
  entry, and the Activity feed says so. A clock showing a date before 2026 was
  never set: nothing is removed then.
- An entry whose next time it already ran for, too early, is not run at that time
  ([not started twice](#a-scheduled-switch-is-not-started-twice)). The Activity
  feed names, once, the entry's loadout and that time. Delete the entry and add it
  again if it should run then.
- An entry added or changed while the clock was up to two days ahead is reported
  only from the time the clock showed when the scheduler first saw it.
- If the clock was in fact behind, a run reported as missed before is removed and
  reported again once the clock is right, unless the entry has run later than that
  or the clock was more than a year behind. A switch that ran while the clock was
  behind can make a later run that did happen be reported as missed. After more
  than two days behind, days from before the entry was added can be counted too.

### A scheduled switch is not started twice

When a scheduled time comes due, the entry keeps it as `last_due` (for example
`2026-01-05 03:00`, in the schedule's time zone, shown by `GET /schedule`). It is
saved with the run's first result, so before a switch is started. A restart of
loadout-manager within that minute therefore does not run the entry again, whether
the switch succeeded, was refused or did not finish, and a loadout activated by
hand in between stays. The same holds for the hour that daylight saving repeats.
The entry runs at its next scheduled time.

A run that a restart stopped, before the switch began or during it, is not run
again either. It gets `last_status` `failed` with `last_error` `interrupted: …`,
is reported in the log and the Activity feed, and counts as a failed scheduled
switch ([ScheduledSwitchFailed](runbooks/alerts.md#scheduledswitchfailed)). It is
not reported as missed.

- If the schedule file cannot be written (a full disk, for example), scheduled
  switches still run, but a restart within the same minute can start one again.
- A stop before `last_due` was saved means nothing was started: the entry runs if
  loadout-manager is back within the minute, and is otherwise reported as missed.
- Each entry keeps only its latest time. One edited by hand in the file keeps
  it; one deleted and added again starts without it. After the clock is set back
  by a day or more, the earlier days run again.
- For an entry saved before `last_due` existed, `last_run` is used instead.

### Alert routing: one shape, secrets masked

`GET /api/operations/alert-routing` returns `{route, receivers, inhibit_rules,
config_path}`, and `PATCH` accepts the same body (`config_path` is ignored), so
GET → PATCH of the unchanged body → GET gives the same answer. Until #289 GET
returned only receiver names. Receivers are full objects, so their credentials
are masked:

* the value under any key that names a secret (`token`, `secret`, `password`,
  `key`, `credential` anywhere in the name: `api_key`, `bot_token`,
  `app_token`, `token_id`, `alert_source_token`, `auth_password`,
  `credentials`, `client_secret`, ...), every value of the `values` and
  `secrets` lists of `http_headers`, and every value in `proxy_connect_header`
  and `oauth2.endpoint_params`, numbers included, reads `••••••`;
* a URL (`url`, `api_url`, `webhook_url`, `proxy_url`, ...) that carries
  userinfo, a path, a query or a fragment keeps only scheme, host and port:
  `https://ntfy.sh/••••••`, `http://proxy.example:3128/••••••`. Where a
  password cannot be told from the rest of the URL (an unencoded `/`, `?` or
  `#`, or an `@` further on), no host is named: `https://***/••••••`;
* `*_file` keys (paths Alertmanager reads) are not masked, and the `global`
  section is never returned.

On PATCH a masked value is replaced by the stored one only when its entry can
be matched for certain: receivers by name; inside a receiver, an unchanged list
(same length, every entry equal once masked) by position, otherwise each entry
by being the only stored entry that looks the same once masked. Where different
stored values are shown alike (two URLs on one host), an entry gets its own back
only if it, and every stored entry that looks like it, is sent as `GET` gave it,
in its place. A masked value that cannot be matched (an entry was edited, or
entries that are shown alike were removed, inserted or reordered, or nothing is
stored there) is a 422 that names the field and writes nothing; send the real
value for it.

Validation errors (422) list `{loc, msg, type}` only: the submitted value
(pydantic's `input`) and `ctx` are dropped, so a password sent in a malformed
body is not echoed back.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `LOADOUT_REQUIRE_AUTH` | `false` | enforce authentication |
| `LOADOUT_TRUSTED_PROXIES` | Caddy's `CADDY_LOADOUT_IP`/32 | CIDRs whose `X-Authentik-*` headers are believed (explicit list replaces the default) |
| `CADDY_LOADOUT_IP` | `172.29.250.254` | Caddy's fixed address on `ai-loadout` (also `docker/compose.caddy.yml`) |
| `LOADOUT_NET_SUBNET` | `172.29.250.0/24` | pinned `ai-loadout` subnet (`docker/compose.loadout.yml`) |
| `ALERTMANAGER_WEBHOOK_TOKEN` | empty (open) | bearer secret Alertmanager must send to `/api/alerts/webhook` |
| `LOADOUT_ADMIN_GROUP` | `authentik Admins` | Authentik group with admin rights |
| `LOADOUT_ALLOWED_ORIGINS` | empty | extra browser origins for writes and CORS |
| `LOADOUT_ALLOWED_HOSTS` | empty | extra Host names accepted (DNS-rebinding allowlist) |
| `WORKSTATION_HOST` | `10.10.10.2` | also added to the allowed origins |

A value saved on the Settings page (`PATCH /api/config/<key>`) is taken as typed: compose does
not expand a `$NAME` or `${NAME}` in it, nor cut it at ` #`. One that holds either is written
quoted in `docker/.env`. A value with `$` or ` #` that also holds a `'` or ends in a single
`\\` needs double quotes with escapes: compose and the loadout manager read it as typed, but the
host scripts (`scripts/lib/env-file.sh`) keep the escapes. So editing a value that refers to a variable, say
`http://${WORKSTATION_HOST}:5173`, makes the reference plain text; only a value sent back
unchanged stays as it was. The loadout manager does not expand references in the variables
above anyway; for a setting that compose reads and should follow another variable, edit
`docker/.env` on the host.

Quotes or spaces around a value, and anything after a closing quote (`"a" b` is read as `a`),
are not kept: it is saved, and the answer's `note`, which the page shows, says that it was not
saved exactly as typed. A value with a control character (a line break, NUL, escape and the
like; a tab is allowed) is refused with 400 and nothing is written, as is one that double
quotes would turn into a control character (`"a\nb"`).
