# Authentik + Caddy Debug Handoff

**Date:** 2026-06-29  
**Author:** Kasem Omary  
**Status:** Authentik resolved ✅ — Caddy resolved ✅ — `dcgm-exporter` checked ✅ — both script TODOs done ✅

> **Re-checked 2026-12-25 against main at `ac67cdd`, from the code, git history, issues and PRs only.** No host was contacted. Host results quoted here were recorded earlier by others and are cited.
>
> This is a history of the 2026-06-29 outage, not a runbook. For the Authentik login over HTTPS use [runbooks/authentik-https.md](runbooks/authentik-https.md); for the `*.ai.local` hostnames and sub-paths, [runbooks/caddy-subpaths.md](runbooks/caddy-subpaths.md). Sections marked **Update** say what has changed since June.

---

## What Was Broken

The entire auth stack (`authentik`, `caddy`) was down, blocking all user-facing services that use Authentik SSO via Caddy forward-auth.

---

## Root Causes Found & Fixed

### 1. Authentik server crash-loop — `command: server` missing
**File:** `docker/compose.auth.yml`

The `authentik` container (web server) was restarting with exit code 0 every ~10 seconds. The `authentik-worker` was healthy. The logs showed only Django management command help text — not an error.

**Cause:** The Authentik Docker image (`ghcr.io/goauthentik/server:latest`) no longer ships a default `CMD`. The entrypoint is `dumb-init -- ak` with no argument, which prints help and exits 0. The `authentik-worker` service works because it has `command: worker` explicitly set. The `authentik` server service was missing `command: server`.

**Fix applied:**
```yaml
# docker/compose.auth.yml — added line 45
authentik:
  image: ghcr.io/goauthentik/server:latest
  command: server          # ← this line was missing
  ...
```

**Update:** `command: server` is still there (`authentik` service). The image is no longer `ghcr.io/goauthentik/server:latest`: both Authentik services now use `beryju/authentik:${AUTHENTIK_TAG:-2025.2.4}` (PR #430, `a4a72fa`; the reason is in the comment above `image:` in `docker/compose.auth.yml`).

---

### 2. Caddyfile syntax errors — two invalid directives
**File:** `configs/caddy/Caddyfile.security` (deployed to `/data/caddy/Caddyfile`)

Caddy was crash-looping with exit code 1. Two distinct syntax errors:

**Error A:** `header_uri` is not a valid Caddy v2 directive (lines 38, 63, 79, 108).  
**Fix:** Replaced all 4 occurrences with `header_up` (the correct directive for manipulating upstream request headers in a `reverse_proxy` block).

```
# Before (invalid)
header_uri -Upgrade
# After (correct)
header_up -Upgrade
```

**Error B:** `abort` takes no arguments in Caddy v2 (line 137).  
**Fix:** Changed `abort 404` to `respond 404`.

```
# Before (invalid)
handle {
    abort 404
}
# After (correct)
handle {
    respond 404
}
```

**Update:** do not re-apply the `header_up -Upgrade` lines. The current `configs/caddy/Caddyfile.security` has none, and the comment above its `ai.local` site says why adding them breaks WebSockets (n8n, Jupyter).

---

### 3. `/data/caddy/Caddyfile` was never created
**Script:** `scripts/deploy-phase13.sh`

The deploy script creates `/data/authentik/` directories but never copies `configs/caddy/Caddyfile.security` to `/data/caddy/Caddyfile`. Caddy's volume mount expects the file to exist at runtime.

**Manual fix applied on server:**
```bash
sudo mkdir -p /data/caddy/certs /data/caddy/config /var/log/caddy
sudo cp configs/caddy/Caddyfile.security /data/caddy/Caddyfile
```

**Permanent fix needed:** Add these lines to `scripts/deploy-phase13.sh` after the `/data/authentik/` directory creation block.

**Update:** done, see TODO 2 below. Don't copy the file by hand on a normal deploy; run `bash scripts/deploy-phase13.sh`.

---

## Status on 2026-06-29

| Service | Status | Notes |
|---------|--------|-------|
| `authentik` (server) | ✅ Running | Fixed with `command: server` |
| `authentik-worker` | ✅ Running (healthy) | Was already running |
| `authentik-postgres` | ✅ Running (healthy) | Was already running |
| `authentik-redis` | ✅ Running (healthy) | Was already running |
| `caddy` | ✅ Running | TLS cert issued for `ai.local` via local CA |
| `dcgm-exporter` | 🔲 Unknown | Mentioned at end of session — not investigated |

---

## Remaining Work (status on 2026-12-25)

| # | Item | Status |
|---|------|--------|
| 1 | Investigate `dcgm-exporter` | ✅ Done (#29, #28) |
| 2 | `deploy-phase13.sh` copies the Caddyfile | ✅ Done (#62) |
| 3 | `start-all.sh` waits for Authentik | ✅ Done (#63) |
| 4 | `ai-auth` network warning | Needs a host check (no issue) |

### 1. Investigate `dcgm-exporter` — done

- [TASK-061](validation/TASK-061-dcgm-exporter.md) (#29, closed) recorded a pass on the live host: the exporter served `DCGM_FI_DEV_*` metrics.
- A later host check recorded on #28 (2026-12-25, release 0.3.0 at `5ab203c`) found `dcgm-exporter` up as a Prometheus target and `DCGM_FI_DEV_GPU_UTIL` returned for all 4 GPUs.
- The service is defined in `docker/compose.monitoring.yml`; to change its counters see [runbooks/dcgm-counters.md](runbooks/dcgm-counters.md).

Whether it is healthy right now needs a host check.

### 2. `scripts/deploy-phase13.sh` Caddyfile copy — done

Fixed in commit `a5a8263` (merged by `afb36de`), issue #62 closed. The "Caddy forward auth config" block of the script (`CADDY_SRC` / `CADDY_DEST`) creates the directories, validates the config when the Caddy image is present locally, backs up a differing `/data/caddy/Caddyfile`, copies the new one, then starts Caddy and reloads it if it was already running.

The same commit fixed a TLS handshake failure found later for `localhost` and bare IPs; see [TASK-114](validation/TASK-114-caddy-forward-auth.md).

### 3. `scripts/start-all.sh` Authentik health-wait — done

Fixed in commit `9323414` (merged by `527a419`), issue #63 closed. After the auth stack starts, the script waits for the `authentik` container to be healthy (`AUTHENTIK_WAIT_TIMEOUT`, default 180 s) and exits with an error if it is not. It now also starts Caddy itself (step "5b", #279, PR #301).

### 4. Network warning on compose up — needs a host check

The warning seen in June:
```
WARN: a network with name ai-auth exists but was not created for project "ai-auth-stack"
Set `external: true` to use an existing network
```
In the repo, `docker/compose.auth.yml` (project `ai-auth-stack`) creates `ai-auth`, and `docker/compose.caddy.yml` already marks it `external: true`. No script creates it by hand. Whether the warning still appears depends on how the network that exists on the host was created, which the code cannot show. No issue tracks this.

### Related, still open

- #50: forward auth end to end. A host check recorded there (0.3.0, `5ab203c`) found unauthenticated requests sent to Authentik over `https://auth.ai.local` (#107); a signed-in request through Caddy was still to be confirmed.

---

## How to Verify Everything Is Working

```bash
# All four Authentik containers healthy
docker ps --filter "name=authentik" --format "table {{.Names}}\t{{.Status}}"

# Authentik health endpoint
curl -sf http://localhost:9080/-/health/live/ && echo "Authentik OK"

# Caddy can reach Authentik through the ai-auth network
docker exec caddy wget -q -O /dev/null http://authentik:9000/-/health/live/ && echo "Caddy→Authentik OK"

# Caddy is up
docker ps --filter "name=caddy" --format "table {{.Names}}\t{{.Status}}"

# Run built-in validation
bash scripts/validate-phase13.sh
```

**Update:** as written in `scripts/validate-phase13.sh`, the "All security networks created" check looks for `ai-inference`, `ai-training`, `ai-storage`, `ai-monitoring`, `ai-agents` and `ai-auth`. Of these, the compose files define only `ai-auth` as a network, so a failure of that one check does not mean Authentik or Caddy is broken ([TASK-110](validation/TASK-110-security-audit.md) saw the same on the host).

If Authentik needs initial admin setup, open this (`<WORKSTATION_HOST>` is the workstation's address, #51):
```
http://<WORKSTATION_HOST>:9080/if/flow/initial-setup/
```
This is plain HTTP. With the `auth.ai.local` hosts entry from [runbooks/authentik-https.md](runbooks/authentik-https.md), use `https://auth.ai.local/if/flow/initial-setup/` instead.

---

## Files Changed

| File | What Changed |
|------|-------------|
| `docker/compose.auth.yml` | Added `command: server` to the `authentik` service |
| `configs/caddy/Caddyfile.security` | `header_uri` → `header_up` (×4); `abort 404` → `respond 404` (×1) |
| `scripts/deploy-phase13.sh` | Caddyfile copy step — done later, `a5a8263` (#62) |
| `scripts/start-all.sh` | Health-wait after auth stack start — done later, `9323414` (#63) |

---

## Restart Commands (for reference)

```bash
# Restart just the authentik server (after any compose.auth.yml changes)
docker compose --env-file docker/.env -f docker/compose.auth.yml up -d authentik

# Restart Caddy (after Caddyfile changes; `bash scripts/deploy-phase13.sh` does this with a backup)
sudo cp configs/caddy/Caddyfile.security /data/caddy/Caddyfile
docker compose --env-file docker/.env -f docker/compose.caddy.yml restart caddy

# Full auth stack restart. Take a backup first: `down` removes the database
# containers too, and `up` creates them from the current compose definition.
docker compose --env-file docker/.env -f docker/compose.auth.yml down --remove-orphans
docker compose --env-file docker/.env -f docker/compose.auth.yml up -d
```

**Update:** the June version started `authentik-postgres authentik-redis` first and slept. Those are container names (the services are `postgres` and `redis`), and `up -d` now waits for both healthchecks before starting Authentik (#290).
