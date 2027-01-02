# Runbook: serve the Authentik login over HTTPS (`auth.ai.local`)

**Config:** `configs/caddy/Caddyfile.security` (site `auth.ai.local`)  
**Tracks:** issue #50 (forward-auth works, but the login hop was plain HTTP)  
**Applies to:** the workstation host (`adapress`) and every client that opens `https://ai.local`

## Why

Caddy forward-auth sends unauthenticated requests to Authentik's authorize
endpoint. Before this change that redirect pointed at
`http://192.168.1.103:9080/application/o/authorize/...`, so the Authentik login
page, and the username and password typed into it, crossed the LAN unencrypted.

Caddy now serves Authentik on its own TLS site, `https://auth.ai.local`
(`reverse_proxy authentik:9000` over the `ai-auth` network). Authentik does not
work reliably under a sub-path, which is why this is a separate hostname and not
`https://ai.local/auth/`.

## Where the redirect URL comes from

It is **not** in the repo. Nothing in `docker/compose.auth.yml`, the deploy
scripts or a blueprint sets it, and the `authentik` container has no
`AUTHENTIK_HOST*` variable. Two settings in Authentik's database decide it:

| Setting | Where in the Authentik UI | Current value | Target |
|---|---|---|---|
| Embedded outpost `authentik_host` | Applications > Outposts > *authentik Embedded Outpost* > Edit > Advanced settings > Configuration | `http://192.168.1.103:9080` (the host of the authorize redirect; the embedded outpost fills it in from the first URL Authentik was opened on) | `https://auth.ai.local/` |
| Proxy provider external host | Applications > Providers > *(the Caddy forward-auth proxy provider)* > Edit | `https://ai.local` (visible as the `redirect_uri=https://ai.local/outpost.goauthentik.io/callback` in the redirect) | unchanged |

For the embedded outpost, `authentik_host` is only used to build the URLs sent to
the **browser**. The outpost reaches the Authentik API in-process, so the
container doesn't have to resolve `auth.ai.local` or trust Caddy's internal CA.

The forward-auth endpoints stay where they are: `/outpost.goauthentik.io/*` on
`ai.local` (including the OAuth callback), unchanged.

## Procedure

### 1. Clients: hosts entries

Add `auth.ai.local` next to `ai.local`, pointing at the workstation's LAN address
(`<WORKSTATION_IP>`; it is DHCP-assigned, so check it with `ip -4 addr` on the host):

```text
# Linux/macOS: /etc/hosts    Windows: C:\Windows\System32\drivers\etc\hosts (as admin)
<WORKSTATION_IP>  ai.local auth.ai.local
```

The certificate for `auth.ai.local` is issued by the same Caddy internal CA as
`ai.local`. A client that already trusts that root
(`/data/caddy/certs/caddy/pki/authorities/local/root.crt` on the host) trusts the
new name too. Otherwise the browser shows the same warning it shows for
`ai.local`.

### 2. Host: deploy the Caddyfile and reload Caddy

```bash
cd ~/share/src/beta-workstation      # the repo checkout on the host (see scripts/README.md, "Deployment model")
git pull
```

Then check, save the old file, copy and reload, as one block: each line runs only if the one
before it worked, so a file that fails the check is not copied.

```bash
# cp writes in place, so the single-file bind mount keeps working
# (don't use sed -i or an editor that replaces the file: that breaks the mount).
docker exec -i caddy caddy validate --adapter caddyfile --config /dev/stdin \
    < configs/caddy/Caddyfile.security &&
  sudo cp -p /data/caddy/Caddyfile "/data/caddy/Caddyfile.bak.$(date +%Y%m%d-%H%M%S)" &&
  sudo cp configs/caddy/Caddyfile.security /data/caddy/Caddyfile &&
  docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
```

If the reload fails, the running Caddy still serves the old config: **do not restart it** with
the new file. [Changing the Caddyfile](caddy-subpaths.md#changing-the-caddyfile) says how to
check the file and go back.

A reload with a changed file closes every open WebSocket (Jupyter terminals, live views);
uploads, downloads and streams go on
([time limits](caddy-subpaths.md#time-limits)).

Check that the new site answers before you change Authentik:

```bash
curl -sk -o /dev/null -w '%{http_code}\n' \
  --resolve auth.ai.local:443:127.0.0.1 https://auth.ai.local/-/health/live/
# expect 200 (2xx)
```

### 3. Authentik UI: point the embedded outpost at `https://auth.ai.local/`

1. Open `https://auth.ai.local/if/admin/` (the old `http://<host>:9080/if/admin/`
   still works, but then your admin password goes over HTTP again) and log in as an
   admin.
2. **Applications > Outposts**. On the row **authentik Embedded Outpost**, click
   **Edit** (pencil icon).
3. Expand **Advanced settings**. In the **Configuration** YAML, set:

   ```yaml
   authentik_host: https://auth.ai.local/
   ```

   Leave the other keys as they are. If an `authentik_host_browser` key is
   present and not empty, set it to the same value or clear it.
4. Click **Update**. The embedded outpost picks up the change within a few seconds
   (no restart needed).
5. **Applications > Providers**: open the proxy provider used by Caddy
   (forward auth) and confirm that **External host** is `https://ai.local`. Don't
   change it: the OAuth callback must go back to `ai.local`, where
   `/outpost.goauthentik.io/*` is routed.

### 4. Verify

From the host, without a session:

```bash
curl -sk -o /dev/null -D - --resolve ai.local:443:127.0.0.1 \
  https://ai.local/grafana/ | grep -iE '^(HTTP|location)'
# expect: HTTP/2 302
#         location: https://auth.ai.local/application/o/authorize/?client_id=...
#                   &redirect_uri=https%3A%2F%2Fai.local%2Foutpost.goauthentik.io%2Fcallback...
```

Then, from a client with the hosts entries, open `https://ai.local/grafana/` in a
browser. You should land on the Authentik login at `https://auth.ai.local/...`
(padlock, no `http://` anywhere in the address bar). After you log in you should
be sent back to `https://ai.local/grafana/`.

## If Authentik does not answer

Caddy gives the sign-in check 90 s. When Authentik accepts the connection and stays
silent, every page behind sign-in then ends in an empty `504`, and access stays refused
([time limits](caddy-subpaths.md#time-limits)). Check `docker logs authentik`.

## Rollback

Set `authentik_host` back to `http://192.168.1.103:9080` on the embedded outpost
(step 3). The `auth.ai.local` Caddy site can stay; it is unused if nothing
redirects to it.

## Follow-ups (not done here)

- Authentik is still published on `:9080` (HTTP) and `:9443`. Once logins go
  through `auth.ai.local`, restrict those ports to localhost/management with UFW
  (`docs/runbooks/ufw-setup.md`, #33). Don't remove the port mapping: the deploy,
  health and validation scripts probe `http://localhost:9080`.
- The `/if/*` route on `ai.local` (initial setup without auth) is now redundant
  with `auth.ai.local` and can be removed in a later change.

## Who can open which app

**Tracks:** #1153. The Authentik groups decide which apps a person can open:

| Group | Apps |
|---|---|
| **User** | Open WebUI |
| **Developer** | also Dashboard, ComfyUI, Dify, Grafana, InvokeAI, JupyterLab, Kohya, Label Studio, Langfuse, n8n, OpenHands, Unsloth |
| **Administrator** | every app, MinIO and Prometheus included |
| no group | nothing |

Members of Authentik's own **authentik Admins** group (`akadmin`) can always open
everything. A group opens apps, nothing more: managing users and secrets in the Dashboard
still takes `authentik Admins`.

One rule per app decides three things: the tile on **My applications**, the app's address,
and **Sign in with Authentik** in Grafana, Langfuse and Open WebUI. Someone without access
gets a page that names the group it takes by default.

Published Dify chat apps and n8n forms are pages of those apps: only people who may open
Dify or n8n reach them. Two addresses count as one of the apps: the model API at `https://ai.local/v1` opened
with an Authentik session (a browser) goes with Open WebUI, and `overseer.ai.local` with
OpenHands. **Nothing changes for API keys, webhooks and health checks** that did not go
through the Authentik login before (`/v1` with a Bearer key, Dify's service API, triggers
and signed file links, the overseer's Bearer token, Langfuse's public API with project
keys). The rules are about the addresses Caddy serves, not the ports on the workstation.

### Setting the rules up

The rules are **application entitlements** on your forward auth application (the one whose
provider is the Caddy sign-in, for example *AI Workstation*), one per app, named like its
tile. `bash scripts/authentik-tiles.sh` makes the ones that are missing, with the groups of
the table, and binds each app's tile to them. `deploy-phase13.sh` runs it.

- **New installation:** after you create the forward auth application, run
  `bash scripts/authentik-tiles.sh` once. Until then only `authentik Admins` can open the
  apps. It prints `access: up to date` when the rules are there.
- **Existing installation:**
  1. Put everyone who is to keep access into a group (**Directory > Users**). After the
     update, someone in none of the three and not in `authentik Admins` can open nothing.
  2. `bash scripts/update.sh`
  3. `sudo bash scripts/deploy-phase13.sh`. It sets the rules up and then installs the
     new Caddyfile. Read its `access:` lines. If it warns that the tiles and access rules
     were not set, or an `access:` line says so, only `authentik Admins` can open the apps
     until `bash scripts/authentik-tiles.sh` succeeds (rules from an earlier run stay).
     (If you copy the Caddyfile by hand, run that script first.)
  4. Whoever is signed in has to [sign out](https://ai.local/outpost.goauthentik.io/sign_out)
     once (the link is on the refusal page too): the old session does not carry the rules.

An application that already has bindings of its own (for example from
[Open WebUI single sign-on](#open-webui-single-sign-on-oidc-optional)) keeps them, and each
run says so: its tile and Authentik sign-in follow those bindings, its address follows the
entitlement. To have one rule again, remove them from the application and run
`bash scripts/authentik-tiles.sh`.

If the sign-in provider has **Unauthenticated URLs** set, those requests are now refused:
they carry no groups. For an n8n webhook, see [n8n webhooks](caddy-subpaths.md#n8n-webhooks).

### Add a person

1. Create the user, either in the Dashboard (**Admin > Users > + Create User**, as a member
   of `authentik Admins`) or in Authentik (**Directory > Users > Create**, then **Set
   password**). Give them an email address in lower case.
2. Put them into **User**, **Developer** or **Administrator** (the Dashboard's form has
   the groups; in Authentik, the user's **Groups** tab).
3. Make the accounts the apps need. The group lets them reach an app; these have accounts
   of their own, which Authentik does not create:
   - **Open WebUI:** sign-up is closed. Add the account under **Admin Panel > Users**, with
     the same email address (or see [New accounts](#new-accounts-optional) for single
     sign-on).
   - **Langfuse:** sign-up is closed too: [Langfuse accounts](caddy-subpaths.md#langfuse-accounts).
   - **Grafana** (without single sign-on), **n8n**, **Dify**, **Label Studio** and
     **MinIO** have their own logins: add the person there if they are to use them.
4. They sign in at `https://auth.ai.local/` and see the tiles of their apps.

### Change who may open an app

In `https://auth.ai.local/if/admin/`: **Applications > Applications**, open your forward
auth application, tab **Application entitlements**, expand the entitlement named like the
app (`n8n`, `open-webui`, `dashboard`, ...) and add or remove group or user bindings. The
address, the tile and the sign-in all follow, and `authentik-tiles.sh` and updates leave
your bindings as they are.

- **Change the entitlement, not the bindings on the app's own application.** A binding
  there changes the tile and single sign-on only, not the address.
- To close an app to everyone but `authentik Admins`, remove its bindings. Do not delete
  the entitlement: the next run makes it again, with the default groups.
- A group of your own works like the three: bind it to the entitlements.
- Do not rename `authentik Admins`, and do not use `|` in a group name: Authentik
  separates the names with it when it tells Caddy.

A new route in the Caddyfile names its app on the sign-in line, `import
authentik_forward_auth <slug> "<name>" <default group>` (inside its `handle`), and a new
app also gets a line in `configs/authentik/access.py` and a tile.
`loadout-manager/tests/test_caddy_app_access.py` fails until it has; a route that names no
app opens for `authentik Admins` only.

### When a change takes effect

- **The address:** Authentik tells Caddy a person's groups and entitlements as they were
  when the sign-in session began. The session lasts for the **Token validity** of the
  forward auth provider (24 hours as the admin UI creates it). For a change to count
  sooner, the person [signs out](https://ai.local/outpost.goauthentik.io/sign_out) and opens
  the app again, or you delete their session (**Directory > Users**, the user,
  **Sessions**). To take access away at once, do the second.
- **Sign in with Authentik:** within about 5 minutes. A session the app already gave, and
  its API keys, go on: disable the account in the app too.
- **The tiles:** Authentik keeps each person's list for up to a day. **Customization >
  Policies > Clear cache** shows the change now.

## Tiles on the Authentik page

**Tracks:** #1149. `https://auth.ai.local/` shows a tile for each app under **My applications**:

| Group | Tiles |
|---|---|
| Apps | Dashboard (the Loadout Manager), Dify, Grafana, Label Studio, Langfuse, n8n, Open WebUI, OpenHands |
| Apps that only run with some loadouts | ComfyUI, InvokeAI, JupyterLab, Kohya, Unsloth. The tile is there also while the app is stopped |
| System administration | MinIO, Prometheus |

A tile is a link; it does not sign you in to the app. A person sees the tiles of the apps
they may open ([Who can open which app](#who-can-open-which-app)). The tiles open the
`ai.local` names, so a client needs the hosts entries of
[One-time host steps](caddy-subpaths.md#one-time-host-steps).

The tiles are applications without a provider (until `setup-sso.sh` gives Grafana, Langfuse or
Open WebUI one), made by
`configs/authentik/blueprints/kovati-tiles.yaml`, which the Authentik worker applies by
itself. It makes only the ones that are missing.

### On an existing installation

1. Update the checkout (`bash scripts/update.sh`). The worker notices the new file; in
   **Customization > Blueprints**, **Kovati - app tiles** turns **successful** within a
   few minutes.
2. Run once:

   ```bash
   bash scripts/authentik-tiles.sh
   ```

   It hides the tiles of the apps in `DISABLED_SERVICES`, which the worker cannot do.
3. Reload **My applications**. The tile of your forward auth application (for example
   *AI Workstation*), which only led to Open WebUI, is gone: its **Launch URL** is now
   `blank://blank`. The application itself is still there and still carries the sign-in
   for every app: **do not delete it**. This happens only while its launch URL was
   `https://ai.local/` or empty; one you chose yourself is kept.

An application you made yourself with the slug of a tile (the table above in lower case,
`label-studio` and `open-webui` with a dash) is left as it is; if it has no bindings, it
gets the [rule](#who-can-open-which-app) of its app.

On a new installation the tiles are there after `deploy-phase13.sh`. Give the forward auth
application the **Launch URL** `blank://blank` when you create it.

### Changes

- **After changing `DISABLED_SERVICES`:** `bash scripts/authentik-tiles.sh`. Nothing else
  runs it but `deploy-phase13.sh`. A disabled app's tile is hidden, not deleted, and gets
  its launch URL back when the app is taken out of the list.
- **Your own name, icon, group or address** for a tile: edit the application. It stays.
- **Remove a tile for good:** set its **Launch URL** to `blank://blank`. A deleted one
  comes back the next time the blueprint is applied.
- **Who sees a tile:** [change who may open the app](#change-who-may-open-an-app). The
  tiles are bound to the expression policy `kovati-app-access`, which asks for the app's
  entitlement. It takes the place of `kovati-tiles-administrators` on MinIO and
  Prometheus; a rule of yours there is kept. The text of `kovati-app-access` is the
  script's: each run puts it back, so change the entitlement, not the policy.

## Open WebUI single sign-on (OIDC, optional)

**Tracks:** #452. **Off by default.** Without the `WEBUI_OIDC_*` keys in
`docker/.env`, Open WebUI behaves as before.

`bash scripts/setup-sso.sh open-webui` ([below](#single-sign-on-for-the-apps)) does steps
2 and 3 and writes the keys of step 5, all but the email merge. What follows is the same
by hand, and the background.

`webui.ai.local` asks for a login twice: Authentik (Caddy forward auth), then Open
WebUI's own form. With OIDC, the form gets a **Continue with Authentik** button
which uses the Authentik session you already have, with no second password. It is
still one click: Open WebUI v0.13.5 only redirects by itself when the password form
is disabled, and this setup keeps the form.

No request header is trusted (`open-webui` shares the `ai-workstation` network, so
any container there could send one). Caddy and the forward auth are unchanged.

The variable names and the behaviour described here were read from the Open WebUI
`v0.13.5` source. **The sign-in has not been run against a live Authentik**, so do
the checks in step 6.

Steps marked **[SECRETS]** show or handle a secret.

### Before you start

- The HTTPS procedure above is applied (the embedded outpost's `authentik_host` is
  `https://auth.ai.local/`).
- Clients open Open WebUI as `https://webui.ai.local`. SSO does not work through
  `http://<host>:3000`; the password login there is unchanged.
- In Open WebUI, **Admin Panel > Settings > General > WebUI URL** is empty or
  `https://webui.ai.local`. A different saved value is where you land after SSO.

### 1. Match the email addresses first

SSO links accounts **by email address**. Note the address of your Open WebUI admin
account (**Admin Panel > Users**; `WEBUI_ADMIN_EMAIL` is only what a fresh install
used, default `admin@kovati.local`). Then give your Authentik user that address
(**Directory > Users > edit**), or change the Open WebUI account's address to the
Authentik one.

Do this before step 5. With a different address you do not reach your account:
sign-in is refused, or, with sign-up enabled, you get a second, empty, non-admin
account. The password form keeps working, so you can sign in, delete that account
(**Admin Panel > Users**) and fix the address.

Linking by email trusts the address Authentik sends, and Open WebUI v0.13.5 does
not check that it was verified. While `WEBUI_OIDC_MERGE_ACCOUNTS_BY_EMAIL` is on,
any Authentik user who may use the application and has the address of an existing
Open WebUI account gets that account, **also after its owner has linked it**.
**Authentik does not require email addresses to be unique.** Before you turn it on:

- In **Directory > Users**, search for your admin address (and the address of every
  other Open WebUI account). No other user who may open Open WebUI may have it.
- No enrollment flow (**Flows and Stages > Flows**, designation Enrollment) and no
  social-login source (**Directory > Federation and Social login**) may put users
  into a group that opens it.
- In **System > Settings**, **Allow users to change email** is off (Authentik's
  default), or a user could set yours.

Turn it off again as soon as the existing users have linked (step 7).

### 2. [SECRETS] Authentik: provider and application

In `https://auth.ai.local/if/admin/`:

1. **Applications > Providers > Create > OAuth2/OpenID Provider**:

   | Field | Value |
   |---|---|
   | Name | `Open WebUI` |
   | Authorization flow | `default-provider-authorization-implicit-consent` |
   | Client type | Confidential |
   | Redirect URIs | mode **Strict**: `https://webui.ai.local/oauth/oidc/login/callback` |
   | Signing Key | `authentik Self-signed Certificate` |
   | Subject mode | based on the user's hashed ID (default). Changing it later unlinks every account |
   | Scopes | `openid`, `email`, `profile` (default) |

   Note the **Client ID** and the **Client Secret**.
2. **Applications > Applications**: edit `Open WebUI`, the [tile](#tiles-on-the-authentik-page)
   (slug `open-webui`), and choose the provider `Open WebUI`. If there is none, create it:
   name `Open WebUI`, slug `open-webui`, provider `Open WebUI`.
3. Who may sign in is already decided by [Who can open which app](#who-can-open-which-app)
   (run `bash scripts/authentik-tiles.sh` if you created the application just now). **Be in
   `authentik Admins` or one of its groups yourself.** An application with no binding is
   open to every Authentik user.

### 3. Let the container reach and trust `auth.ai.local`

Open WebUI fetches the discovery document and the token from the same
`https://auth.ai.local` your browser uses. It needs the name (set in step 5) and
Caddy's internal root certificate.

**Side effect of `WEBUI_OIDC_HOST`:** it **removes the name `host.docker.internal`**
from Open WebUI (the one `extra_hosts` entry then names `auth.ai.local` instead).
Connections, Tools or Functions saved in the admin UI that use that name stop
working. Look for it first (**Admin Panel > Settings**, the connection and tool
pages; **Workspace > Tools** and **Admin Panel > Functions**) and put the address it
stood for instead, normally `172.17.0.1`:
`docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}'`.

Put a bundle of the image's public CAs plus Caddy's root into the `open-webui` volume
(a certificate is not a secret):

```bash
cd ~/share/src/beta-workstation      # the repo checkout on the host
tmp="$(mktemp -d)"
docker exec open-webui cat /etc/ssl/certs/ca-certificates.crt > "$tmp/oidc-ca-bundle.pem"
sudo cat /data/caddy/certs/caddy/pki/authorities/local/root.crt >> "$tmp/oidc-ca-bundle.pem"
chmod 644 "$tmp/oidc-ca-bundle.pem"
docker cp "$tmp/oidc-ca-bundle.pem" open-webui:/app/backend/data/oidc-ca-bundle.pem
rm -r "$tmp"
```

Check from inside the container that Caddy and Authentik answer:

```bash
gw="$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')"
docker exec open-webui curl -s --cacert /app/backend/data/oidc-ca-bundle.pem \
  --resolve "auth.ai.local:443:$gw" \
  https://auth.ai.local/application/o/open-webui/.well-known/openid-configuration
# expect JSON whose "issuer" and endpoints all start with https://auth.ai.local/
```

The bundle is used through `SSL_CERT_FILE`, which replaces the default trust store of
Python's `ssl` module. `httpx` (the OIDC sign-in) and `aiohttp` use that default, so
the bundle holds the public CAs too and their other HTTPS calls keep working.
`requests` is not affected: it keeps its own `certifi` roots, and does not trust
Caddy's root. Repeat this step if Caddy's CA is ever recreated, and now and then
after an Open WebUI image upgrade so the public CAs stay current.

### 4. Back up

```bash
bash scripts/backup.sh      # includes the open-webui volume, where the accounts are
```

### 5. [SECRETS] Set the keys and recreate Open WebUI

Add to `docker/.env` (mode 600; `docker/.env.example` describes each key). If the
client secret contains a `$`, put it in single quotes.
`WEBUI_OIDC_HOST` removes `host.docker.internal` from Open WebUI (step 3):

```text
WEBUI_OIDC_CLIENT_ID=<client id>
WEBUI_OIDC_CLIENT_SECRET=<client secret>
WEBUI_OIDC_PROVIDER_URL=https://auth.ai.local/application/o/open-webui/.well-known/openid-configuration
WEBUI_OIDC_REDIRECT_URI=https://webui.ai.local/oauth/oidc/login/callback
WEBUI_OIDC_PROVIDER_NAME=Authentik
WEBUI_OIDC_MERGE_ACCOUNTS_BY_EMAIL=true
WEBUI_OIDC_ENABLE_SIGNUP=false
WEBUI_OIDC_HOST=auth.ai.local
WEBUI_OIDC_CA_BUNDLE=/app/backend/data/oidc-ca-bundle.pem
```

```bash
docker compose -f docker/compose.webui.yml up -d open-webui
```

### 6. Verify

1. In a private window, open `https://webui.ai.local`, pass the Authentik login,
   click **Continue with Authentik**. You are in your **existing** account: your
   chats are there and **Admin Panel** is visible.
2. A user who [may not open Open WebUI](#who-can-open-which-app) is refused by Authentik.
3. A user who may, but has no Open WebUI account, is refused while
   `WEBUI_OIDC_ENABLE_SIGNUP` is false.
4. The password login still works, on `https://webui.ai.local` and on `:3000`.
5. If you use Open WebUI API keys (off by default), they still work on `:3000`: they
   are Open WebUI's own and do not involve OIDC. `https://webui.ai.local` asks for the
   Authentik login first, with or without SSO.

```bash
docker logs open-webui 2>&1 | grep -iE 'oauth|oidc|ssl' | tail -20   # if a sign-in fails
```

### 7. Turn email merge off

Do this once every existing account has signed in through Authentik. Do not leave
merge on (step 1).

1. Comment out `WEBUI_OIDC_MERGE_ACCOUNTS_BY_EMAIL` in `docker/.env`.
2. `docker compose -f docker/compose.webui.yml up -d open-webui`
3. Sign in with **Continue with Authentik** once more: linked accounts stay linked.

An existing account that had not signed in by then cannot use SSO until merge is on
again; its password login still works.

### New accounts (optional)

Set `WEBUI_OIDC_ENABLE_SIGNUP=true` only if new Authentik users should get accounts
on their first sign-in. They get the **Default User Role** (**Admin Panel >
Settings > General**; compose seeds `user`, which is active at once, no approval).

### If the CA bundle is missing

The bundle lives in the `open-webui` volume. After the volume is recreated, or
restored from a backup taken before step 3, the file is gone while
`WEBUI_OIDC_CA_BUNDLE` still names it: the SSO sign-in and other `httpx`/`aiohttp`
HTTPS calls fail, and Open WebUI may not start. Comment out `WEBUI_OIDC_CA_BUNDLE`, recreate
(`docker compose -f docker/compose.webui.yml up -d open-webui`), repeat step 3, then
set the key again and recreate once more.

### Logout and removing users

- **Logout** in Open WebUI ends its own session and, after an SSO sign-in, sends the
  browser to Authentik's end-session page for the application. Unless you also sign
  out of Authentik there, its session survives and **Continue with Authentik** signs
  you straight back in. To end everything, open
  `https://auth.ai.local/if/flows/default-invalidation-flow/` (Authentik itself);
  `https://ai.local/outpost.goauthentik.io/sign_out` ends the forward-auth session of
  the proxied apps.
- **Removing someone** from the group or from Authentik does not end their Open
  WebUI session (4 weeks by default) or their API keys. Delete or deactivate the
  account in **Admin Panel > Users** as well.

### Roll back

1. Comment out every `WEBUI_OIDC_*` line in `docker/.env`.
2. `docker compose -f docker/compose.webui.yml up -d open-webui`
3. In Authentik, delete the `Open WebUI` provider if you are done with it; the application
   stays as the tile, with its rule. The CA bundle in the volume is then unused.

The OAuth settings are read from the environment only (not saved in Open WebUI's
database), so this removes the button. Linked accounts keep their password. Accounts
that SSO created have a random one: set a password for them in **Admin Panel >
Users**, or delete them. Sessions already signed in stay signed in until they expire.

## Single sign-on for the apps

**Tracks:** #1150, #452. **Off by default**, and each app keeps its own password login.

Grafana, Langfuse and Open WebUI can offer **Sign in with Authentik**.
`scripts/setup-sso.sh` does the technical part; matching the accounts is yours, and comes
first. What the apps do with their settings was read from the source of the pinned
versions. CI runs the script against a real Authentik, but **no sign-in has been run in a
browser**, so do step 4.

The apps ask Authentik under the same name your browser uses, `https://auth.ai.local`,
through Caddy on this host, and trust Caddy's root certificate. So the HTTPS procedure
above has to be applied, and you open the apps by their `https://` names.

Steps marked **[SECRETS]** write or handle a secret.

### 1. Match the accounts first

Do this before step 2. An app knows your account by its **email address**. Give your Authentik user
(**Directory > Users > edit**) and your account in each app the same address, in lower
case:

| App | Your account there | Do |
|---|---|---|
| Grafana | `admin` | set its email address (its **Profile** page), and the same in `docker/.env` as `GRAFANA_OIDC_ADMIN_EMAIL` |
| Langfuse | the one you created | nothing else if the address already matches. Sign-up is closed, so the account [must exist](caddy-subpaths.md#langfuse-accounts) |
| Open WebUI | the admin account | [step 1 above](#1-match-the-email-addresses-first) |

Linking by email trusts the address Authentik sends, verified or not. Before you go on,
check the three points under [Open WebUI, step 1](#1-match-the-email-addresses-first):
nobody else has your address, no enrollment flow or social login adds users, and **Allow
users to change email** is off. Keep that last one off for as long as
`GRAFANA_OIDC_ADMIN_EMAIL` is set: whoever has that address is a Grafana Admin.

### 2. [SECRETS] Run the script

On the workstation, naming the apps you want:

```bash
cd ~/share/src/beta-workstation      # the repo checkout on the host
bash scripts/setup-sso.sh grafana langfuse open-webui
```

It adds a client ID and secret to `docker/.env`, copies Caddy's root certificate for the
apps, and makes in Authentik one OAuth2 provider per app, with its exact redirect URI,
attached to the application `grafana`, `langfuse` or `open-webui`. An application that is
there (its tile on the Authentik page) keeps its name and address; a missing one is made.
A provider you made by hand is taken over: claims are put into the ID token, token
encryption is switched off, and Langfuse's gets an RSA signing key if it had another. No
secret is printed, and a second run changes nothing. For Open WebUI it does steps 2 and 3
of its section above and writes the keys of step 5, all but the email merge; read the note
there on `host.docker.internal`.

**With the keys in `docker/.env` the button is as good as on.** Anything that recreates an
app from then on turns it on: an ordinary `bash scripts/update.sh`, a stack update from the
dashboard, or any `up -d`.

**Who gets in** is decided by [Who can open which app](#who-can-open-which-app), which
`bash scripts/authentik-tiles.sh` sets up (run it if this script made an application). It
does not touch the app's password login. An application with no binding lets every Authentik
user sign in, though Caddy still refuses the app's address to someone without access. In
Grafana each person who signs in gets an account:
**Admin** for members of `authentik Admins` or `Administrator`, **Viewer** for everyone
else, set again at every sign-in. Langfuse and Open WebUI refuse a person who has no
account there (unless you opened their sign-up).

### 3. [SECRETS] Switch it on

Add to `docker/.env`, for the apps you set up. All but the first line are for the first
sign-in only: they let it take over the existing account with your address.

```text
GRAFANA_OIDC_ADMIN_EMAIL=<your address, exactly as in Authentik>
GRAFANA_OIDC_EMAIL_LOOKUP=true
LANGFUSE_OIDC_ALLOW_ACCOUNT_LINKING=true
WEBUI_OIDC_MERGE_ACCOUNTS_BY_EMAIL=true
```

Leave out the line of an app that you list in `DISABLED_SERVICES`: `up -d` would start it.

```bash
bash scripts/backup.sh
docker compose -f docker/compose.monitoring.yml up -d --no-deps grafana
docker compose -f docker/compose.storage.yml up -d --no-deps langfuse
docker compose -f docker/compose.webui.yml up -d --no-deps open-webui
```

### 4. Sign in once, then close the door again

1. In a private window, open `https://ai.local/grafana/`, `https://langfuse.ai.local` and
   `https://webui.ai.local`, and sign in with Authentik. You are in your **existing**
   account: in Grafana as `admin`, with **Administration** in the menu; in Langfuse with
   your organization and projects; in Open WebUI with your chats.
2. Comment out `GRAFANA_OIDC_EMAIL_LOOKUP`, `LANGFUSE_OIDC_ALLOW_ACCOUNT_LINKING` and
   `WEBUI_OIDC_MERGE_ACCOUNTS_BY_EMAIL`, and run the `up -d` commands again. Linked
   accounts stay linked. **Keep `GRAFANA_OIDC_ADMIN_EMAIL`**: without it your next
   sign-in renames `admin` to your Authentik user name and, outside the two admin groups,
   makes it a Viewer.
3. Sign in with Authentik once more, and once with the password.

```bash
docker logs grafana 2>&1 | grep -iE 'oauth|tls|certificate' | tail -20    # if a sign-in fails
docker logs langfuse 2>&1 | grep -iE 'oauth|certificate|next-auth' | tail -20
```

### Later

- **A new client secret:** `bash scripts/setup-sso.sh --rotate grafana` (or another app),
  then the app's `up -d` command. The Secrets page and `init-secrets.sh` leave these
  alone, because Authentik holds the other copy.
- **Caddy's CA was recreated, or the host was rebuilt or restored:** run the script again
  for your apps, then `docker restart` the ones that run.
- **Removing someone** from Authentik does not end their session in an app, and their
  password there, if they have one, still works. Disable the account in the app too.

### Go back

1. Comment out the `GRAFANA_OIDC_*`, `LANGFUSE_OIDC_*` or `WEBUI_OIDC_*` lines in
   `docker/.env` and run the app's `up -d` command (not for a disabled app). The button is
   gone.
2. In Authentik, delete the app's provider. The application may stay: it is a plain link
   then.
3. Passwords keep working. Accounts that a sign-in created have none you know: delete them
   in the app, or set one. A lost Grafana admin password:
   `docker exec -it grafana grafana cli admin reset-admin-password --password-from-stdin`.
4. **Grafana's `admin` keeps the login name and role of its last SSO sign-in.** If that is
   no longer `admin` and Admin, put them back on the workstation, after step 1: until then
   Grafana refuses the change. (Its Profile page stays locked for an account that has used
   SSO, so this goes through the API.) `curl` asks for the password; the address is the
   account's:

   ```bash
   curl -u 'you@example.org' -X PUT -H 'Content-Type: application/json' \
     -d '{"login":"admin","email":"you@example.org"}' http://localhost:3001/api/user
   curl -u 'you@example.org' -X PATCH -H 'Content-Type: application/json' \
     -d '{"role":"Admin"}' http://localhost:3001/api/orgs/1/users/1
   ```

   The second one works for a Viewer too: the first account stays the Grafana server admin.

### Apps that keep their own login

| App | Why |
|---|---|
| MinIO console | our MinIO build has no OpenID sign-in on the console: its login handler always answers with the access key form and has no OAuth route |
| n8n | single sign-on (OIDC) needs an n8n Enterprise licence |
| Dify | the Community edition signs in with email, GitHub or Google; it takes no other provider |

These stay behind the Authentik login that Caddy asks for first, so you sign in twice.
