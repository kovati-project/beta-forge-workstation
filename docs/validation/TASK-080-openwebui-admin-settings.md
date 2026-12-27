# TASK-080 — Validate Open WebUI admin settings are configured correctly

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated on
the workstation. The current status is in the next section; everything from "Original findings"
on is kept as history.

## Current status (2026-12-25)

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| Open WebUI not behind the identity layer (forward auth) | Fixed | #178 | `configs/caddy/Caddyfile.security` 281-286: `webui.ai.local` imports `authentik_forward_auth`; `/webui` on `ai.local` redirects there (77-79). Host re-check on #34 (2026-12-25): it redirects to Authentik |
| `auth_trusted_header: False`: no sign-in from the forward-auth identity | **Still open** (by decision) | - | `docker/compose.webui.yml` 81-83: trusted-header login is deliberately not used while `:3000` is reachable without Caddy. Single sign-on is #452 |
| `oauth.providers: {}`: no Authentik login path | **Still open** (#452) | - | draft PR #539 (opt-in Authentik OIDC) waits for an owner decision, marked do not merge |
| Port 3000 reachable on the LAN with a local account, bypassing Authentik | **Still open** (#33) | - | `docker/compose.webui.yml` 19 publishes `3000:8080` on every interface; the firewall is #33 (open, `blocked:deploy`). Open WebUI's own login still applies |
| Settings saved in the admin panel (they override the environment) | **Needs a host check** | - | needs an admin login; listed on #34 |

Notes:

- **The stated check still passes.** Sign-up off and login required: `docker/compose.webui.yml` 71
  (`ENABLE_SIGNUP=false`), confirmed read-only on the host on 2026-12-25 (comment on #34). Since
  #264 the container also creates the first admin itself (73-85), so a fresh install's first
  visitor cannot claim admin.
- The Caddy TLS dependency (#50) is tracked in `TASK-114-caddy-forward-auth.md`.

---

## Original findings (history)

Written before the re-check above. Line numbers, ports, images and "defect" wording describe
the code and the host at that time.

**Issue:** #34
**Result: PASS on the stated check / FAIL on SSO integration**

### The stated check passes

`GET http://192.168.1.103:3000/api/config` (Open WebUI 0.9.6):

```
enable_signup                         False
auth                                  True
enable_login_form                     True
enable_signup_password_confirmation   False
auth_trusted_header                   False
enable_ldap                           False
enable_websocket                      True
default_models                        None
oauth.providers                       {}
```

**Signup is disabled and authentication is on**, which is what
`ENABLE_SIGNUP=false` (`docker/compose.webui.yml:41`) intends. Confirmed against the
runtime config rather than the container environment, which is stronger evidence —
`docker inspect` shows what was *passed*, this shows what is actually *in effect*.
(`docker inspect` was unavailable anyway; `nestled` is not in the `docker` group.)

### The finding the issue does not ask about

**Open WebUI is not wired into the SSO architecture at all:**

- `auth_trusted_header: False` — Open WebUI will not accept forward-auth headers, so
  even a working Caddy → Authentik chain could not sign a user in. Identity would stop
  at the proxy.
- `oauth.providers: {}` — no OAuth provider is registered, so there is no Authentik
  login path either.
- `enable_login_form: True` — the local username/password form is the only way in.

The Phase 13 design is Caddy forward-auth in front of Authentik in front of the
services. Open WebUI is configured for **neither** mechanism. Combined with #50
(Caddy's TLS listener is broken) and #33 (UFW disabled), the practical access path
today is: connect directly to port 3000 over the LAN and use a local account, with
the entire identity layer bypassed.

That local account is at least genuinely gated — signup off, auth on — so this is a
missing integration rather than an open door.

### Verdict

The task's own question passes. Flagging the SSO gap separately: it is invisible if
you only check the signup flag, and it means #50 cannot deliver SSO for this service
even once TLS is fixed.
