# Phase 13 — Security Hardening

> **Historical - do not follow.** Checked 2026-12-25 against `main`. Secrets are in `docker/.env` (written by `scripts/init-secrets.sh`), not a `.env` in the repository root, and Caddy is deployed by this phase (`scripts/deploy-phase13.sh`), not deferred. Steps 1 to 4 were checked against `scripts/deploy-phase13.sh` and `docker/compose.auth.yml`; the rest may be out of date.
>
> Use instead: [`scripts/deploy-phase13.sh`](../../scripts/deploy-phase13.sh), [`docs/runbooks/authentik-https.md`](../../docs/runbooks/authentik-https.md) and [`docs/runbooks/ufw-setup.md`](../../docs/runbooks/ufw-setup.md) (`scripts/setup-ufw.sh`).

**Services:** Authentik IdP (`:9080`), Authentik Worker, authentik-postgres, authentik-redis  
**Compose file:** `docker/compose.auth.yml`  
**Scripts:** `deploy-phase13.sh`, `validate-phase13.sh`, `security-hardening-audit.sh`  

---

## Prerequisites

- [ ] Phase 09 deployed — Storage stack running (Authentik uses its own Postgres, separate from Phase 09 Postgres)
- [ ] Phase 05 deployed — Open WebUI running (primary service being protected)
- [ ] Phase 06 deployed — it creates the `ai-loadout` network, which Caddy joins
- [ ] Port check: MinIO S3 API is on host port `9000` — Authentik is mapped to `9080:9000` (container internal still `:9000`; host port is `9080`)

**Phase 01 note:** `deploy-phase13.sh` also deploys `configs/caddy/Caddyfile.security` and starts Caddy (forward auth). See [authentik-https.md](../../docs/runbooks/authentik-https.md).

---

## Step 1 — Generate Secrets

`deploy-phase13.sh` generates no secrets. It needs `docker/.env` to exist and stops if it does not. `scripts/init-secrets.sh` writes that file (mode `600`), including `AUTHENTIK_PG_PASSWORD`, `AUTHENTIK_REDIS_PASSWORD` and `AUTHENTIK_SECRET_KEY`.

Run it on a **fresh install only**. On an installed host it asks `Regenerate all secrets?`, and `y` rotates every secret, the database passwords included.

```bash
ssh -t kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/init-secrets.sh"
```

**Back up `docker/.env`.** The Postgres password cannot be changed by editing the file once the Authentik database is initialised.

---

## Step 2 — Authentik Data Directories

There is nothing to do by hand: `deploy-phase13.sh` runs these two commands.

```bash
sudo mkdir -p /data/authentik/{postgres,redis,media,custom-templates}
sudo chmod 755 /data/authentik    # this directory only, not what is in it
```

**Warning:** do not `chmod` or `chown` `/data/authentik/postgres`, and do not run either recursively on `/data/authentik`. It is PostgreSQL's data directory, which PostgreSQL keeps at `0700`: it refuses to start if the directory is group- or world-readable (#291).

---

## Step 3 — Networks

There is nothing to create for Authentik. `docker/compose.auth.yml` defines its two networks and Compose creates them on the first start:

| Network | Services |
| ------- | -------- |
| `ai-auth` | `authentik`, `authentik-worker` (Caddy joins it too) |
| `ai-auth-backend` (internal) | `authentik`, `authentik-worker`, `postgres` (`authentik-postgres`), `redis` (`authentik-redis`) |

Caddy (`docker/compose.caddy.yml`) also joins the external `ai-workstation` and `ai-loadout` networks. `deploy-phase13.sh` creates `ai-workstation` if it is missing; `ai-loadout` comes from Phase 06.

---

## Step 4 — Deploy

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/deploy-phase13.sh"
```

The script:
1. Checks that `docker/.env` exists
2. Creates `/data/authentik/` directories
3. Starts `compose.auth.yml` (Postgres, Redis, Authentik server, Authentik worker)
4. Polls `http://localhost:9080/-/health/ready/` — waits up to 300s (`PHASE13_AUTHENTIK_TIMEOUT`)
5. Copies `configs/caddy/Caddyfile.security` to `/data/caddy/Caddyfile` (backing up a different one) and starts or reloads Caddy. A Caddy that cannot be started is reported and does not fail the phase. A `Caddyfile.security` that fails `caddy validate`, or a non-empty directory at `/data/caddy/Caddyfile`, does stop the script with an error
6. Prints the next steps (Authentik setup, firewall, security audit)

Authentik takes 30–90s to initialise its database schema on first start. The polling loop handles this.

---

## Step 5 — Initial Authentik Setup

Open `http://10.10.10.2:9080/if/flow/initial-setup/` in a browser.

1. Enter an email address for the admin account
2. Set a strong admin password
3. Click "Complete setup"

This creates the `akadmin` superuser account. You cannot log into Authentik without completing this step.

---

## Step 6 — Set Up Forward Auth in Authentik

Caddy asks Authentik before it passes a request on (`forward_auth` in `configs/caddy/Caddyfile.security`), so one proxy provider covers every app. No OAuth2 provider per app is needed.

In the Authentik admin UI (`http://10.10.10.2:9080/if/admin/`):

1. **Applications → Providers → Create → Proxy Provider**, mode **Forward auth (domain level)**: Authentication URL `https://ai.local`, cookie domain `ai.local`.
2. **Applications → Applications → Create**: any name, with that provider, Launch URL `blank://blank` (each app has a [tile of its own](../../docs/runbooks/authentik-https.md#tiles-on-the-authentik-page)).
3. **Applications → Outposts → authentik Embedded Outpost → Edit**: select the application.
4. On the workstation, `bash scripts/authentik-tiles.sh`: it sets up [who may open which app](../../docs/runbooks/authentik-https.md#who-can-open-which-app). Until then only `authentik Admins` can open them.

Then follow the [authentik-https runbook](../../docs/runbooks/authentik-https.md) for the login address and the [caddy-subpaths runbook](../../docs/runbooks/caddy-subpaths.md) for the names the clients need.

---

## Step 7 — User Groups

The groups **Administrator**, **Developer** and **User** are made by themselves and decide which apps a person can open: [Who can open which app](../../docs/runbooks/authentik-https.md#who-can-open-which-app), with how to add a person.

---

## Step 8 — Enable MFA for Admin Group

**Admin → Groups → authentik Admins → Edit → Add Policy: TOTP Authenticator**

After assigning, the next admin login will require TOTP setup. Use any TOTP app (Authy, Google Authenticator, etc.).

---

## Step 9 — Configure Host Firewall (UFW)

Use `scripts/setup-ufw.sh` ([runbook](../../docs/runbooks/ufw-setup.md)). Do not
type `ufw default deny incoming` / `ufw enable` by hand: with the wrong source
network that cuts off SSH, and UFW alone does not filter Docker's published ports.
The script allows SSH from your management network first and refuses to apply when
your own SSH client is outside it.

On the workstation:

```bash
# Keep a second SSH session (and console/BMC access) open.
bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user            # dry run
sudo bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user --apply
sudo bash scripts/setup-ufw.sh --check --allow-from <your management CIDR>
```

Default deny also blocks host services the script has no rule for (file sharing:
SMB, NFS, ...): `ufw allow` those before `--apply`.

---

## Step 10 — Enable auditd (Optional)

```bash
ssh kasemo@10.10.10.2 "sudo apt install -y auditd && sudo systemctl enable --now auditd"

# Audit privileged commands and Docker daemon interactions
ssh kasemo@10.10.10.2 "sudo auditctl -a always,exit -F arch=b64 -S execve -F uid=0 -k root_commands"
ssh kasemo@10.10.10.2 "sudo auditctl -w /var/run/docker.sock -p rwxa -k docker_socket"
```

---

## Step 11 — Run Security Audit

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/security-hardening-audit.sh"
```

The audit checks: container privilege levels, Docker daemon configuration, SSH hardening, UFW status, secret exposure in compose files.

---

## Step 12 — Validate

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/validate-phase13.sh"
```

Expected: automated checks pass (Authentik and Caddy containers, Authentik API on `:9080`, the deployed Caddyfile, secrets in `docker/.env`, networks present, compose files valid, storage directories ready). Until forward auth is set up in Authentik, the two lines about the sign-in are warnings.

---

## Quick Reference

```bash
# Authentik health
ssh kasemo@10.10.10.2 "curl -sf http://localhost:9080/-/health/live/ && echo OK"

# View Authentik logs
ssh kasemo@10.10.10.2 "docker logs -f authentik"

# Restart Authentik (does not apply docker/.env changes)
ssh kasemo@10.10.10.2 "docker compose -f ~/share/src/beta-workstation/docker/compose.auth.yml restart authentik authentik-worker"

# Connect to Authentik's Postgres DB
ssh kasemo@10.10.10.2 "docker exec -it authentik-postgres psql -U authentik -d authentik"

# UFW status
ssh kasemo@10.10.10.2 "sudo ufw status verbose"
```

**Secret rotation:** do not change `AUTHENTIK_SECRET_KEY`. Authentik must keep the key it was installed with, and the UI refuses to rotate it. Rotate `AUTHENTIK_PG_PASSWORD` and `AUTHENTIK_REDIS_PASSWORD` in the UI (Settings > Secrets), not by editing `docker/.env`; see [rotate-postgres-passwords.md](../../docs/runbooks/rotate-postgres-passwords.md).

---

## Troubleshooting

| Symptom | Check |
| ------- | ----- |
| Port conflict on `:9000` | Authentik host port is `9080` (MinIO S3 is on `9000`) — never map Authentik to `9000:9000` |
| Authentik returns 502 Bad Gateway | Worker not running — `docker ps \| grep authentik-worker` |
| `docker/.env not found` | Run from any directory: `deploy-phase13.sh` finds `docker/.env` in its own checkout. On a fresh install, create it with `scripts/init-secrets.sh` (see Step 1) |
| Database schema migration running | Authentik logs will say "Running migrations" — this is normal on first start; wait for it to complete (up to 2min) |
| Admin account already exists error | Initial setup already completed — log in at `http://10.10.10.2:9080/if/flow/initial-setup/` with existing credentials |
| Caddy forward auth not working | `deploy-phase13.sh` deploys `Caddyfile.security` and starts Caddy. Read its Caddy warnings, then `docker logs caddy`; see [authentik-https.md](../../docs/runbooks/authentik-https.md) |
