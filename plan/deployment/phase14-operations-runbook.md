# Phase 14 — Operations Runbook

**Purpose:** Auto-start on boot, scheduled backups, recurring health checks, operational tooling  
**No new services deployed.** This phase installs systemd units and validates the full stack.  
**Scripts:** `setup-systemd-service.sh`, `start-all.sh`, `healthcheck.sh`, `backup.sh`  
**Unit template:** `configs/systemd/ai-workstation.service.in` (rendered by `setup-systemd-service.sh`)

---

## Prerequisites

The `ssh ... sudo` commands here assume passwordless sudo, as [phase 02](phase02-host-baseline.md) does (`deploy-phase02.sh` requires it). If your sudo asks for a password, add `-t` to `ssh`.

- [ ] All previous phases deployed (03–13)
- [ ] The workstation checkout `~/share/src/beta-workstation` is up to date (`git pull --ff-only`)

---

## Step 1 — Install Systemd Units

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && sudo bash scripts/setup-systemd-service.sh"
```

The script installs 5 units into `/etc/systemd/system/`:

| Unit | Type | Purpose |
| ---- | ---- | ------- |
| `ai-workstation.service` | oneshot + RemainAfterExit | Starts all services on boot via `start-all.sh` |
| `ai-workstation-backup.service` | oneshot | Runs `backup.sh` |
| `ai-workstation-backup.timer` | timer | Fires backup daily at 03:30 (`BACKUP_ONCALENDAR`) |
| `ai-workstation-healthcheck.service` | oneshot | Runs `healthcheck.sh` |
| `ai-workstation-healthcheck.timer` | timer | Fires 5min after boot, then every 6h (enabled by the script) |

The service unit is rendered from `configs/systemd/ai-workstation.service.in`: the script fills in the repository path (`@PROJECT_DIR@`) and the user who ran `sudo` (`@USER@`), so the installed unit has literal paths (systemd does no shell variable expansion). It has `RequiresMountsFor=/data`. Re-run the script after a change to the template.

**ExecStop** shuts down all compose stacks:
```
compose.webui.yml, compose.agentic.yml, compose.codegen.yml,
compose.voice.yml, compose.training.yml, compose.studio.yml, compose.inference.yml,
compose.loadout.yml, compose.caddy.yml, compose.auth.yml, compose.monitoring.yml, compose.storage.yml
```

The stacks that hold a database (`agentic`, `auth`, `storage`) are only stopped (`stop`); the others are removed (`down`). `start-all.sh` creates a missing database container and starts a stopped one, but never recreates it, so a new database image or definition is only applied by hand, after a backup.

---

## Step 2 — Enable Auto-Start on Boot

```bash
ssh kasemo@10.10.10.2 "sudo systemctl enable ai-workstation"
```

Verify it's enabled:
```bash
ssh kasemo@10.10.10.2 "sudo systemctl is-enabled ai-workstation"
# Expected: enabled
```

The script already enables both timers (backup and health check). To check:
```bash
ssh kasemo@10.10.10.2 "systemctl is-enabled ai-workstation-backup.timer ai-workstation-healthcheck.timer"
```

---

## Step 3 — Test Manual Startup

Stop all running services first, then test the service:
```bash
# Stop all services (optional — skip if testing on a fresh boot)
ssh kasemo@10.10.10.2 "sudo systemctl stop ai-workstation"

# Start via systemd
ssh kasemo@10.10.10.2 "sudo systemctl start ai-workstation"

# Follow the startup log
ssh kasemo@10.10.10.2 "journalctl -u ai-workstation -f"
```

`start-all.sh` starts services in dependency order:
1. Storage (MinIO, Qdrant, Postgres, Langfuse)
2. Monitoring
3. Authentik, waiting until it is healthy
4. Loadout Manager, waiting for `:8800/health`
5. Caddy, if `/data/caddy/Caddyfile` exists and Caddy is not disabled
6. The GPU loadout that was active before, through the Loadout Manager (none if there was none)
7. Label Studio, Open WebUI and SearXNG
8. Agentic (n8n, MCP servers), then OpenHands
9. Voice (Piper; Whisper comes with its loadout)

Full cold-start takes approximately 2–4 minutes. The timeout is `TimeoutStartSec=600`.

---

## Step 4 — Test Health Check

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/healthcheck.sh"
```

The script checks the service endpoints and prints a summary. It also prints GPU status (temperature, utilisation, memory), active Loadout profile, and `/data` disk usage.

Health check results are written to the systemd journal:
```bash
ssh kasemo@10.10.10.2 "journalctl -u ai-workstation-healthcheck.service --since '1 hour ago'"
```

---

## Step 5 — Test Backup

Run a manual backup to verify it works before the timer fires:
```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && sudo bash scripts/backup.sh"
```

`sudo` is needed: `/data/backups` and some volumes are root-only.

Backups are written to `/data/backups/YYYYMMDD-HHMMSS/`. Each run creates a timestamped subdirectory containing:
- One archive per source
- `MANIFEST.txt`

Verify:
```bash
ssh kasemo@10.10.10.2 "ls -lh /data/backups/"
```

`backup.sh` also copies each backup to the MinIO bucket `local/backups` when the `minio` container exists. It saves the container's `mc` alias again if it was lost; a copy that cannot be made fails the run (`minio-sync`). The bucket is created by `scripts/setup-minio-buckets.sh`.

---

## Step 6 — Verify Timer Schedules

```bash
ssh kasemo@10.10.10.2 "systemctl list-timers --all | grep ai-workstation"
```

Expected:
```
...  ai-workstation-backup.timer       (daily, 03:30)
...  ai-workstation-healthcheck.timer  (every 6h)
```

---

## Step 7 — Full System Validate

Run all phase validate scripts to confirm nothing regressed:
```bash
ssh kasemo@10.10.10.2 "for phase in 03 04 05 06 07 08 09 10 11 12 13; do
  echo '=== Phase '\$phase' ==='
  cd ~/share/src/beta-workstation && bash scripts/validate-phase\${phase}.sh 2>&1 | tail -5
done"
```

---

## Quick Reference

```bash
# Start / stop all services
ssh kasemo@10.10.10.2 "sudo systemctl start ai-workstation"
ssh kasemo@10.10.10.2 "sudo systemctl stop ai-workstation"

# Service status
ssh kasemo@10.10.10.2 "sudo systemctl status ai-workstation"

# View startup log
ssh kasemo@10.10.10.2 "journalctl -u ai-workstation -b --no-pager"

# Run health check now
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/healthcheck.sh"

# Run backup now
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && sudo bash scripts/backup.sh"

# Run backup for just configs (fast)
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && sudo bash scripts/backup.sh configs"

# Timer status
ssh kasemo@10.10.10.2 "systemctl list-timers --all | grep ai-workstation"

# View backup journal
ssh kasemo@10.10.10.2 "journalctl -u ai-workstation-backup.service --since today"

# Reload systemd after unit file changes
ssh kasemo@10.10.10.2 "sudo systemctl daemon-reload"
```

---

## Systemd Unit Reference

The unit is kept in one place, the template `configs/systemd/ai-workstation.service.in`. It has `@PROJECT_DIR@` and `@USER@` placeholders and cannot be copied into `/etc/systemd/system` as is: install it with `sudo bash scripts/setup-systemd-service.sh`, which renders it for the repository it runs from and the user who ran `sudo`, and re-run the script after the template changes.

---

## Troubleshooting

| Symptom | Check |
| ------- | ----- |
| `systemctl start` hangs > 10min | `start-all.sh` blocked on a health poll — check `journalctl -u ai-workstation -f` for which step |
| Loadout Manager health check fails | Container not running — `docker ps \| grep loadout`; check `docker logs loadout-manager` |
| The loadout is not restored | See the `GPU loadout:` line in the log; `curl http://localhost:8800/loadouts` lists the loadouts |
| `start-all.sh` exits with "Code generation services failed" | compose.codegen.yml error is non-fatal (`\|\| echo "…"`) — check `docker logs openhands` |
| Backup script fails with permission errors | Run it with `sudo`, as the timer does; leave the owner of `/data/backups` as it is |
| Timers not firing | `systemctl list-timers` shows timers but `ACTIVATES` column empty — `sudo systemctl daemon-reload && sudo systemctl restart ai-workstation-backup.timer` |
| `$USER` not expanded in unit | Correct by design — `setup-systemd-service.sh` writes the literal user and path into the unit; systemd does not expand `$USER` in ExecStart/ExecStop |
