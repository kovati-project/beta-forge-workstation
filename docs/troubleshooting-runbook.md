# Phase 14 — Operations Runbook: Troubleshooting Guide

[← Security Hardening](../plan/steps/13-security-hardening.md) | [↑ Project Plan](../plan/PROJECT_PLAN.md)

---

## Quick Reference

**Before troubleshooting anything:**
1. Run `bash scripts/healthcheck.sh` to identify failing services
2. Run `bash scripts/backup.sh` to preserve state before changes
3. Check Grafana dashboards for temperature/performance anomalies
4. Review `docker logs <container>` for error messages

---

## Service Startup Failures

### AI Workstation Won't Start (`start-all.sh` fails)

**Symptom:** Script exits partway through with an error

**Diagnosis:**
```bash
# Check Docker is running
docker info

# Check specific compose file
docker compose -f docker/compose.storage.yml config

# Watch startup in detail (remove 'set -e' from start-all.sh temporarily)
bash -x scripts/start-all.sh 2>&1 | head -100
```

**Common Causes & Fixes:**

| Error | Cause | Fix |
|-------|-------|-----|
| `Cannot connect to Docker` | Docker daemon not running | `sudo systemctl start docker` |
| `file not found` | Compose file missing | Check `docker/` directory exists |
| `port already in use` | Service already running or port conflict | `docker ps -a` and `docker rm <id>` |
| `image not found` | Image pull failed (network) | `docker pull <image>` manually |

### Services Start But Don't Respond

**Symptom:** Container running but HTTP checks timeout

**Diagnosis:**
```bash
# Check container logs
docker logs <service-name>

# Check if container is actually running
docker ps | grep <service-name>

# Check port mappings
docker port <service-name>

# Test connectivity
curl -v http://localhost:<port>
```

**Examples:**

**Authentik stuck on startup:**
```bash
docker logs authentik | tail -50

# Look for:
# - "psycopg2.OperationalError" → PostgreSQL not running
# - "Connection refused" → Redis not running
# - "Schema migration failed" → Database corruption (nuclear option: delete volume)

# Fix: Start dependencies first
docker compose -f docker/compose.auth.yml up -d postgres redis
sleep 10
docker compose -f docker/compose.auth.yml up -d
```

**Loadout Manager won't start:**
```bash
docker logs loadout-manager | tail -50

# Look for:
# - "Docker socket not found" → Docker socket not mounted
# - "Permission denied" → User doesn't have Docker access

# Fix: Check user is in docker group
groups $USER | grep docker
# If not: sudo usermod -aG docker $USER && newgrp docker
```

**Open WebUI shows 502 Bad Gateway:**
```bash
docker logs open-webui | tail -50

# Likely cause: Cannot reach backend services (vLLM, Loadout Manager)
# Check they're running: docker ps | grep -E 'vllm|loadout'

# If no vLLM container is running, activate a loadout. The GPU services sit
# behind compose profiles (#156), so a bare `up -d` on compose.inference.yml
# starts nothing:
curl -X POST http://localhost:8800/activate/inference-4gpu
# (with LOADOUT_REQUIRE_AUTH=true add -H "Authorization: Bearer $LOADOUT_API_KEY"
#  (-H "X-API-Key: ..." works too) to every /activate and /stop call below; the key
#  must not be read-only, i.e. scope `admin`)
```

---

### Langfuse Crash-Loops with Prisma P1000 (Postgres Rejects the Password)

**Symptom:** `langfuse` restarts over and over and its database has no tables. `docker logs langfuse` shows:

```text
Error: P1000: Authentication failed against database server at `postgres`, the provided database
credentials for `langfuse` are not valid.
```

`pg_isready` still passes. The same drift can affect the `n8n` and `dify` roles of the shared
`postgres`, and the `dify` role of `dify-db` (Dify then logs `password authentication failed`).

**Cause:** `configs/postgres/init.sql` (and `POSTGRES_PASSWORD`) are applied only when a data
directory is first created. A later change of `LANGFUSE_DB_PASSWORD`, `N8N_DB_PASSWORD` or
`DIFY_DB_PASSWORD` in `docker/.env`, or a volume created before `init-secrets.sh` ran, leaves the
role with another password.

**Diagnosis:** both log in with the value from `docker/.env` and print key names, never values:

```bash
bash scripts/healthcheck.sh        # "DB role langfuse (postgres): ... does not authenticate"
bash scripts/predeploy-check.sh    # "STALE   postgres/langfuse: ..."
```

Do not test by hand with `docker exec postgres psql -h 127.0.0.1` or the local socket: the image's
`pg_hba.conf` trusts both, so any password "works". Only the container's network address (or
another container) asks for one.

**Fix:** `docker/.env` is what the services are started with, so the roles are set to it. If it is
`docker/.env` that is wrong, correct it first. Run as the user who owns `docker/.env`:

```bash
bash scripts/init-secrets.sh --sync-db-role-passwords
docker compose --env-file docker/.env -f docker/compose.storage.yml up -d --no-deps langfuse
bash scripts/healthcheck.sh
```

The sync changes only roles that reject their value, sends passwords on stdin, and first saves the
old password hashes to `docker/postgres-roles.bak-<time>-<container>-*.sql` (mode 600, gitignored).
It does not touch `docker/.env` or any container; it prints the `up -d` command for the services
that use a changed role (a service that was started with an older value needs it). Delete the saved
files once the services are healthy.

**Roll back** (the file name says which container; `dify-db` uses `-U dify`):

```bash
docker exec -i postgres psql -U admin -d postgres -v ON_ERROR_STOP=1 < docker/postgres-roles.bak-<time>-postgres-<suffix>.sql
```

**"has no role langfuse":** the volume was initialised without `init.sql`. Create the role and its
database in `docker exec -it postgres psql -U admin -d postgres` (the same for `n8n` / `dify`), then
run the sync again to give the role its password:

```sql
CREATE ROLE langfuse LOGIN;
CREATE DATABASE langfuse OWNER langfuse;
GRANT CREATE ON DATABASE langfuse TO langfuse;
```

To replace the passwords themselves (not just re-align them), use
[rotate-postgres-passwords.md](runbooks/rotate-postgres-passwords.md).

### An App Has No Owner, or the API Needs No Key

`healthcheck.sh` and `predeploy-check.sh` warn about this. The first person to open such an app
becomes its owner, so do these at once:

| Reported | Fix |
|---|---|
| n8n | Open `https://ai.local/n8n/` and create the owner account |
| Open WebUI | Open `https://webui.ai.local` and create the admin account, or run `bash scripts/init-secrets.sh --ensure-webui-admin` and recreate `open-webui` |
| Dify | Open `https://dify.ai.local/install` and create the admin account |
| Loadout Manager API | [Create the first key](security-api-access.md#first-key-and-lockout-safety), store it, then set `LOADOUT_REQUIRE_AUTH=true` in `docker/.env`. No restart is needed |

**"cannot tell":** the app answered with something else, for example while it starts. Run the check
again after a minute. If it stays, open the app and look: an update may have changed its answer.

---

### A `docker/.env` Write Did Not Finish

The UI shows a banner, actions answer `409 env_write_pending`, and the host scripts refuse to start
anything. Backups taken meanwhile end as failed, with `docker-env` under `## FAILED` in their
`MANIFEST.txt`; run one again once this is resolved. For the restore or remove steps, run in the
repository directory on the host:

```bash
bash -c 'source scripts/lib/env-file.sh; env_file_complete docker/.env'
```

The command it prints writes `docker/.env` in place, which loadout-manager sees at once. If you
repair the file yourself, edit it in place too. `sed -i` and many editors instead replace it with a
new file, and loadout-manager mounts that one file
(`docker/compose.loadout.yml`): it can then keep reading the old content, or read the new one but no
longer be able to write it (Secrets, Settings and the setup wizard fail). After such a repair, or
when unsure, recreate it:

```bash
docker compose -f docker/compose.loadout.yml up -d --no-build --force-recreate loadout-manager
```

## GPU & CUDA Issues

### GPU Out of Memory (CUDA OOM)

**Symptom:** `RuntimeError: CUDA out of memory` or service suddenly crashes

**Diagnosis:**
```bash
# Check current GPU memory usage
nvidia-smi

# See what processes are using VRAM
nvidia-smi --query-compute-apps=pid,used_memory,name --format=csv,noheader

# Check loadout state
curl http://localhost:8800/status | jq '.running_services'
```

**Recovery Steps:**

1. **Stop all GPU-using services**
   ```bash
   curl -X POST http://localhost:8800/stop  # Stop all loadout services
   sleep 5
   # Stop training if running (--profile '*': the trainers are profiled, a plain
   # `down` would skip them; this also stops label-studio)
   docker compose -f docker/compose.training.yml --profile '*' down
   ```

2. **Verify VRAM is released**
   ```bash
   nvidia-smi --query-gpu=memory.used --format=csv,noheader
   # Should show <1000 MB on all GPUs
   ```

3. **Identify which service caused OOM**
   ```bash
   docker logs <service> | grep -i "cuda\|out of memory" | tail -10
   ```

4. **Fix and restart**

   **If a single service OOM'd:** (often just needs the loadout re-activated,
   which recreates every service of the active profile and reloads its models)
   ```bash
   curl -X POST http://localhost:8800/stop
   sleep 10
   curl -X POST http://localhost:8800/activate/<active-profile>   # see GET /status
   ```

   **If vLLM OOM:** Model too large for GPU pair
   ```bash
   # Option A: Use smaller model
   # Pick a smaller model for the slot, then re-activate the loadout:
   curl -X POST http://localhost:8800/activate/<active-profile>

   # Option B: Reduce GPU memory utilization
   # Edit docker/compose.inference.yml, change the service's flag:
   # --gpu-memory-utilization 0.92  →  --gpu-memory-utilization 0.75
   # (the loadout VRAM gate reads this value from the compose file too), then
   # recreate through the loadout so the profile is applied:
   curl -X POST http://localhost:8800/stop
   curl -X POST http://localhost:8800/activate/<active-profile>
   ```

### Speech-to-text fails or whisper shows "degraded"

The `LoadoutServiceDegraded` alert, or `degraded` on the Dashboard, means whisper
does not answer (a crash loop, or a hang), or it answers `/health` but its model
failed to load. Look for the reason, then check what is on GPU 2:

```bash
docker logs --since 1h whisper 2>&1 | grep -iE "error|cuda|memory"
docker exec whisper nvidia-smi --query-compute-apps=used_memory --format=csv,noheader
curl -s http://localhost:9099/api/ps
```

`/api/ps` does not show that a model is loaded: it lists a model while it loads or
downloads, and still after the load failed (read from the server's source). Only a
transcription that works shows that.

A wrong `WHISPER_MODEL` in `docker/.env` or a full GPU needs fixing first; then
`docker restart whisper`. loadout-manager restarts whisper by itself only to free
GPU memory that stays held for two minutes after a failed load, or with nothing
listed (at most hourly, three times a day, never during a loadout switch, a secret
rotation or maintenance). It does not restart while its own check transcription is
still waiting, and asks once more right before: a load that another request has
under way makes that check wait. A load that a request starts just after that
check's answer can still be cut off; send the request again. It also leaves whisper
alone while `/api/ps` lists more than one model.

While another service of the loadout is starting (Docker reports it `starting` or
`restarting`) the restart waits, because memory freed during a vLLM start can
abort that start. It waits at most 15 minutes, counted across the retries of a
crash loop, since the memory whisper holds can be why vLLM cannot start. A vLLM
container created before it had a healthcheck cannot be seen starting. When the
restart is held back for the limits, maintenance, a second model or another
service, the log says why (`degraded but not restarted: ...`).

A model that worked and then answers with errors is restarted too, once its last
success is more than 10 minutes old: `/api/ps` and the memory look the same as
after a failed load, and a restart is what clears a broken CUDA state. If the cause was passing, e.g.
`out of memory` during a long transcription, the restart loses a transcription that
is still running; run it again. The loadout-manager log then says `Restarting
whisper: its model worked earlier and now fails`, instead of `... left by a failed
model load`; `docker logs whisper` has the error. If this keeps happening, make room
on GPU 2 or set `LOADOUT_WHISPER_AUTORESTART=false`.

`LOADOUT_WHISPER_AUTORESTART=false` in `docker/.env` turns the restart off. If it
reports degraded although transcriptions work, the second command shows what an
idle whisper holds: set `LOADOUT_WHISPER_LEAK_GB` above that.

A whisper that hangs (`/api/ps` times out) is not restarted: run
`docker restart whisper`. It is reported after 5 minutes of silence, by the alert
5 minutes later, and only if it was healthy since its container started; the
Dashboard can still show it as running. Two warnings in the loadout-manager log
cover what raises no alert: `has not answered /api/ps` and `load check has not
finished` (after 10 minutes: the model may never load).

### A vLLM service or piper shows "degraded"

loadout-manager also checks that vLLM and Piper do their job, not only that their
containers run (#467); the same `LoadoutServiceDegraded` alert fires, with
`service` = the container name. Nothing is restarted: this only reports. The
Dashboard's `status_detail` says what failed:

- **vLLM** (each vLLM service of the active loadout, once its Docker healthcheck has
  left `starting`): `GET /v1/models` every 30 s. Degraded after two failed checks in a
  row: no answer, an error, no model, or a model list without the
  `--served-model-name` that `docker/compose.inference.yml` gives the service. Check
  with `curl -s http://localhost:<port>/v1/models` (the vLLM ports answer on the
  workstation only, #213) and `docker logs --since 1h <service>`.
  `LOADOUT_VLLM_COMPLETION_PROBE=true` in `docker/.env` adds a 1-token completion
  (every 10 minutes, 2 minutes after a failure); it costs GPU time, so it is off by
  default.
- **piper**: synthesises "ok" through `piper-openai` every 10 minutes (2 minutes after
  a failure) and expects a WAV with audio. Degraded after two failures in a row. Check
  `docker logs piper-openai` and `docker logs piper`; the Wyoming server and the
  adapter are separate containers.

Neither is probed during a loadout switch, a secret rotation or other maintenance.

### NVLink Issues

**Symptom:** vLLM fails to start with `NCCL` errors or poor multi-GPU performance

**Diagnosis:**
```bash
# Check NVLink status
nvidia-smi nvlink --status -i 0

# Check for link errors
nvidia-smi nvlink --get-counters -i 0 | grep -i error

# Test NCCL connectivity
python3 -c "
import torch
from torch.distributed import init_process_group
print(f'GPUs: {torch.cuda.device_count()}')
for i in range(torch.cuda.device_count()):
    print(f'GPU {i}: {torch.cuda.get_device_name(i)}')
"
```

**Common Causes:**

| Symptom | Cause | Fix |
|---------|-------|-----|
| `NCCL operation timed out` | NVLink disabled in BIOS | Check motherboard BIOS: NVLink Settings = Enabled |
| `NCCL backend not available` | NCCL library missing | `apt install libnccl2` (requires NVIDIA repos) |
| `Link 0: Down` | Hardware failure or power issue | Power cycle: unplug PSU for 30s, reconnect |
| `Link CRC errors` | Thermal throttling | Check temperatures: `nvidia-smi` should show <80°C |

**Nuclear option (if NVLink completely broken):**
```bash
# Disable NVLink, use PCIe P2P instead (much slower).
# The compose files already set `NCCL_P2P_LEVEL=NVL` in each GPU service's
# environment (docker/compose.inference.yml, and docker/compose.training.yml for
# axolotl and unsloth). Change that existing line from NVL to PIX for the
# service(s) in the active profile (an `export` in your shell does not reach
# containers), then re-activate the loadout:
curl -X POST http://localhost:8800/stop
curl -X POST http://localhost:8800/activate/<active-profile>
```

### GPU Temperature Issues

**Symptom:** `nvidia-smi` shows >85°C or thermal throttling messages

**Diagnosis:**
```bash
# Check temperatures
nvidia-smi --query-gpu=index,temperature.gpu --format=csv,noheader

# Check for throttling
nvidia-smi --query-gpu=index,clocks_throttle_reasons.all --format=csv,noheader

# Check fan speeds (A5500 has active cooling)
nvidia-smi --query-gpu=index,fan.speed --format=csv,noheader
```

**Fixes:**

1. **Stop heavy workloads**
   ```bash
   curl -X POST http://localhost:8800/stop
   ```

2. **Clean GPU heatsinks** (A5500 has passive/active cooling)
   ```bash
   # Check fan is spinning
   # Shut down if overheating persists
   sudo shutdown now
   # After shutdown: check for dust/blockage in cooling paths
   ```

3. **Check ambient temperature**
   - If room is >30°C, add AC or move workstation
   - A5500 designed for <25°C ambient

4. **Resume when cool**
   ```bash
   # Wait 30 minutes with system off
   # Power on and verify temps <70°C idle
   sudo poweroff
   # (power on manually)
   bash scripts/start-all.sh
   ```

---

## Storage Issues

### Disk Full

**Symptom:** `No space left on device` or operations mysteriously fail

**Diagnosis:**
```bash
# Check usage
df -h /data

# Find what's consuming space
du -sh /data/* | sort -rh | head -10

# Check specific categories
du -sh /data/models/
du -sh /data/outputs/
du -sh /data/checkpoints/
```

**Quick Fixes (safe, reversible):**

```bash
# Remove old Docker build caches
docker system prune -f --all

# Clear image generation outputs (safest, most storage)
rm -rf /data/outputs/comfyui/*
rm -rf /data/outputs/inference/*

# Remove old training checkpoints (>30 days)
find /data/checkpoints -name "*.bin" -o -name "*.pt" | xargs -I {} ls -l {} | awk '{print $6, $7, $8, $9}' | awk '$1 < "'$(date -d '30 days ago' +%s)'" {print $4}' | xargs rm
```

**Medium-term Fixes:**

```bash
# Move old models to MinIO for long-term storage
mc cp /data/models/vllm/old-model/ local/models/archive/

# Clean up unused Docker images
docker image prune -a -f

# Delete local LoRA adapters not used in 90 days
find /data/models/comfyui/loras -mtime +90 -delete
```

**Long-term (Hardware):**
- Add external NVMe storage (USB 3.1 Gen 2 adapter)
- Move `/data/models` to secondary SSD
- Set up network storage (NFS from jump box)

### Docker Volume Corruption

**Symptom:** Volume operations fail or PostgreSQL won't start

**Diagnosis:**
```bash
# Check volume integrity
docker volume inspect <volume-name>

# Try to inspect the actual files
docker run --rm -v <volume-name>:/data alpine ls -la /data | head -20

# Check filesystem
docker run --rm -v <volume-name>:/data alpine fsck -n /dev/mapper/docker-...
```

**Fix (if corrupted):**

```bash
# Backup the volume first
docker run --rm -v <volume-name>:/source -v /data/backups:/backup \
  alpine tar czf /backup/corrupted-volume.tar.gz -C /source .

# Delete the volume
docker volume rm <volume-name>

# Recreate it
docker volume create <volume-name>

# Restart the service (name the stack's compose file and the service; for a GPU
# service (vLLM, Kohya, ComfyUI, trainers) re-activate its loadout instead:
# curl -X POST http://localhost:8800/activate/<active-profile>)
docker compose -f docker/compose.<stack>.yml up -d --force-recreate <service>
```

---

## Network & Connectivity Issues

### Services Can't Communicate

**Symptom:** "Connection refused" between containers or services timeout

**Diagnosis:**
```bash
# Check network connectivity
docker network ls

# Verify service is on required networks
docker inspect <container> | grep -A 5 '"Networks"'

# Test connectivity from another container
docker run --net ai-workstation --rm alpine ping <service-name>

# Check DNS resolution
docker run --net ai-workstation --rm alpine nslookup <service-name>
```

**Fixes:**

1. **Service not on correct network**
   ```bash
   # Check docker-compose file has correct networks:
   grep -A 3 "networks:" docker/compose.*.yml

   # The shared network is the external `ai-workstation`. Most compose files
   # make it their default network:
   networks:
     default:
       name: ai-workstation
       external: true

   # Caddy and loadout-manager name it in their own `networks:` list instead
   # (a service with such a list is only on what it names). Not every service is
   # on it: nothing in compose.auth.yml is (to reach the Authentik database or
   # Redis, use `--net ai-auth-backend`), and some others are kept off on
   # purpose, such as the Dify database and Redis.
   ```

2. **Ports not exposed correctly**
   ```bash
   # Check ports section
   docker port <service-name>

   # If missing, add to compose:
   services:
     my-service:
       ports:
         - "8000:8000"  # host:container
   ```

3. **Firewall blocking (unlikely in Docker network)**
   ```bash
   # Check host firewall
   sudo ufw show added

   # If too restrictive, allow container subnet
   sudo ufw allow from 172.17.0.0/16  # Docker default
   ```

### Can't Reach Services from Host/Jumpbox

**Symptom:** `curl http://localhost:3000` works but `curl -k https://webui.ai.local/` fails

**Diagnosis:**
```bash
# Check if service is listening
docker port <service-name>

# Check if DNS resolves
nslookup webui.ai.local
dig webui.ai.local

# Test the host directly (WORKSTATION_HOST from docker/.env)
curl http://<WORKSTATION_HOST>:3000

# Test via Caddy proxy (if set up)
curl -k https://webui.ai.local/   # Open WebUI has its own hostname (runbooks/caddy-subpaths.md)
```

**Fixes:**

1. **Caddy not configured**
   ```bash
   # Verify Caddy is running
   docker ps | grep caddy

   # Check Caddyfile is mounted
   docker inspect <caddy-container> | grep Caddyfile

   # Reload configuration
   docker exec <caddy-container> caddy reload
   ```

2. **DNS resolution failing**
   ```bash
   # Add to /etc/hosts on the client (auth.ai.local serves the Authentik login,
   # see docs/runbooks/authentik-https.md)
   echo "<workstation-ip>  ai.local auth.ai.local webui.ai.local dify.ai.local openhands.ai.local langfuse.ai.local comfyui.ai.local invokeai.ai.local kohya.ai.local unsloth.ai.local" | sudo tee -a /etc/hosts

   # Or configure DNS server if available
   nslookup ai.local <dns-server>
   ```

3. **Port not exposed on host**
   ```bash
   # If using a reverse proxy, check that port
   netstat -tlnp | grep LISTEN | grep caddy

   # Expose different port if needed
   docker compose -f docker/compose.caddy.yml down
   # Edit: ports: ["80:80", "443:443"]
   docker compose -f docker/compose.caddy.yml up -d
   ```

---

## Agentic Services Issues

### n8n Workflows Not Executing

**Symptom:** Workflows stuck or not triggering

**Diagnosis:**
```bash
# Check n8n logs
docker logs n8n | tail -50

# Check webhook endpoints
curl -i http://localhost:5678/hook/test

# Verify database connectivity
docker exec n8n npm run start
```

**Fixes:**

1. **Database connection issue**
   ```bash
   # Restart with fresh connection
   docker compose -f docker/compose.agentic.yml restart n8n
   ```

2. **Webhook not triggering**
   ```bash
   # Check webhook URL is accessible
   curl -X POST http://localhost:5678/hook/my-webhook-id

   # From another machine or an outside service it cannot work: port 5678 is loopback
   # only and https://ai.local/n8n/webhook/... is behind Authentik (#474, see
   # docs/runbooks/caddy-subpaths.md "n8n webhooks")
   # If external: verify DNS and firewall
   nslookup ai.local
   telnet ai.local 443
   ```

3. **Missing credentials**
   ```bash
   # Verify credentials are configured in n8n UI
   # Open WebUI → Settings → Credentials
   # Re-save any that show errors
   ```

### n8n LLM nodes can't reach vLLM

n8n reads no environment variable for an LLM endpoint (the old `N8N_AI_OPENAI_*` lines in
`compose.agentic.yml` were never read and were removed in #271). Workflows reach the LLM through a
credential pointing at loadout-manager's stable address (#290,
[runbooks/stable-llm-endpoint.md](runbooks/stable-llm-endpoint.md)):

1. In n8n, **Credentials → New → OpenAI**: API key `LLM_PROXY_API_KEY` from `docker/.env`, or any
   non-empty string while that is unset, **Base URL** `http://loadout-manager:8801/v1`.
2. Use it in an **OpenAI Chat Model** node (or the OpenAI node) with model `kovati-chat`, which is
   always the active loadout's chat model.
3. A loadout with a vLLM chat server must be active. The error says which case applies:
   `loadout_switching`, `no_active_model` or `model_not_ready` (503; vLLM is still loading
   after a switch). A credential still on `http://vllm-4gpu:8000/v1` works only while an
   `inference-4gpu` loadout is active: re-point it.

```bash
# From inside the n8n container
docker exec n8n wget -qO- http://loadout-manager:8801/v1/models
```

### n8n after an upgrade

n8n migrates its SQLite database (`/data/n8n/database.sqlite`) on the first start of a newer
image, one way. Back up first (`bash scripts/backup.sh` archives `/data/n8n`); to roll back,
restore that archive with the old image tag. `docker logs n8n` should show the migrations and
then `Editor is now accessible`. Since #271 the Code node runs in a task runner
(`N8N_RUNNERS_ENABLED=true`), a separate process inside the container. If a Code node that
worked before now fails, check its error in the execution and n8n's task-runner docs
(https://docs.n8n.io/hosting/configuration/task-runners/); setting the variable to `false` in
`docker/compose.agentic.yml` and recreating n8n goes back to the old behaviour.

### OpenHands Can't Access Docker

**Symptom:** `docker: permission denied while trying to connect` or container creation fails

**Diagnosis:**
```bash
# Check Docker socket is mounted
docker inspect openhands | grep docker.sock

# Check user permissions
id $USER
groups $USER

# Test Docker access
docker ps
```

**Fix:**
```bash
# Add user to docker group (one-time)
sudo usermod -aG docker $USER

# Apply group changes
newgrp docker

# Or restart the session
# Then restart OpenHands
docker restart openhands
```

### OpenHands Conversation Never Starts Its Sandbox

**Symptom:** the runtime fails to start with `cannot assign requested address`, or
stays "starting" until it times out.

**Cause:** sandbox ports are bound to the Docker bridge gateway, 172.17.0.1 (#217,
`docs/security/access-model.md`). The host's default bridge uses another address.

**Diagnosis:**
```bash
docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}'
docker logs openhands 2>&1 | grep -i runtime | tail -20
```

**Fix:** set `OPENHANDS_SANDBOX_BIND_IP=<that gateway>` in `docker/.env`, then
`docker compose -f docker/compose.codegen.yml up -d openhands`.

---

## Training Pipeline Issues

### Out of VRAM During Training

**Symptom:** Training starts then crashes with CUDA OOM after N steps

**Diagnosis:**
```bash
# Check training logs
docker logs axolotl | tail -100 | grep -i "memory\|cuda\|oom"

# Check VRAM usage during training
nvidia-smi -l 1  # Refresh every 1s
```

**Fixes:**

1. **Reduce batch size**
   ```bash
   # Edit /data/configs/training.yml or training compose file
   # batch_size: 16  →  batch_size: 8
   # The trainers are profiled (#156): start them through a training loadout,
   # not a bare `up -d`:
   curl -X POST http://localhost:8800/stop
   curl -X POST http://localhost:8800/activate/training-lora-text
   ```

2. **Reduce gradient accumulation**
   ```bash
   # gradient_accumulation_steps: 4  →  gradient_accumulation_steps: 2
   ```

3. **Use smaller model**
   ```bash
   # model: meta-llama/Llama-2-70b  →  model: meta-llama/Llama-2-7b
   ```

4. **Enable gradient checkpointing** (slower but saves memory)
   ```yaml
   # In training config:
   gradient_checkpointing: true
   ```

### Training Checkpoint Corruption

**Symptom:** Can't resume training or checkpoint won't load

**Diagnosis:**
```bash
# List checkpoints
ls -lh /data/checkpoints/

# Check checkpoint integrity
python3 -c "
import torch
ckpt = torch.load('/data/checkpoints/latest.pt', map_location='cpu')
print('Keys:', list(ckpt.keys())[:5])
"
```

**Fix:**

```bash
# Backup corrupted checkpoint
mv /data/checkpoints/latest.pt /data/checkpoints/latest.pt.corrupted

# Remove it from training config
# model_name_or_path: /data/checkpoints/latest  →  model_name_or_path: original-model

# Restart training from previous checkpoint or base model
docker compose -f docker/compose.training.yml restart axolotl
```

---

## Authentication Issues

### Can't Log into Open WebUI

**Symptom:** "Invalid username/password" or "Database error"

**Diagnosis:**
```bash
# Check Open WebUI logs
docker logs open-webui | tail -50

# Check database
docker exec postgres psql -U webui_user -d open_webui_db -c "SELECT id, email FROM auth_user LIMIT 5;"
```

**Fixes:**

1. **Reset password**
   ```bash
   # Via docker exec
   docker exec open-webui python3 -c "
   from apps.web.models import User
   user = User.find_by_email('your@email.com')
   user.set_password('newpassword')
   user.save()
   print('Password reset')
   "
   ```

2. **Database corrupted**
   ```bash
   # Backup then reset database
   docker compose -f docker/compose.webui.yml down
   docker volume rm open-webui-data
   docker volume create open-webui-data
   docker compose -f docker/compose.webui.yml up -d
   # Create new account (default admin)
   ```

### Authentik Login Not Working

**Symptom:** Login redirects loop or "provider not found"

**Diagnosis:**
```bash
# Check Authentik logs
docker logs authentik | tail -50

# Check Authentik UI
curl -i http://localhost:9080/-/health/live/   # Authentik is on 9080 (9000 is MinIO)
```

**Fixes:**

1. **Provider not configured**
   ```bash
   # In Authentik UI (http://localhost:9080, or https://auth.ai.local)
   # Admin → Providers → Create new OAuth2 provider
   # Set the redirect URI the app expects (Open WebUI: https://webui.ai.local/oauth/oidc/callback)
   # Copy Client ID and Client Secret
   # Then add to application
   ```

2. **Database issue**
   ```bash
   # Restart Authentik PostgreSQL
   docker compose -f docker/compose.auth.yml restart authentik-postgres
   sleep 10
   docker compose -f docker/compose.auth.yml up -d
   ```

---

## Monitoring & Observability

### Backup alerts: failed, overdue or no data

| Alert | Fires when |
|---|---|
| `BackupLastRunFailed` | the last finished run has a `## FAILED` section in its `MANIFEST.txt`, or stopped without completing the manifest |
| `BackupOverdue` | no run has succeeded for more than 26 hours, or none of the runs on disk ever did |
| `BackupNoData` | there is no finished run to read under `/data/backups` (never ran, or unreadable), or loadout-manager is up but reports no backup metrics (an older build: recreate it) |

The same verdict is on Settings → Backups, and `bash scripts/healthcheck.sh` (no root needed)
also says whether `ai-workstation-backup.timer` is active. A run in progress does not change
it: the previous result stands until the run ends, and a run that has written nothing for 6
hours counts as failed. Any successful run counts, a manual `backup.sh configs` included.

**Diagnosis:**
```bash
systemctl list-timers ai-workstation-backup.timer --no-pager   # no line: stopped or not installed
journalctl -u ai-workstation-backup -n 50 --no-pager           # why the last nightly run failed
curl -s http://localhost:8800/metrics | grep '^loadout_backup' # what the alerts see
sudo ls -lt /data/backups | head                               # runs are root-only
```

**Fixes:**

1. **Timer stopped** (e.g. left stopped after a maintenance window):
   `sudo systemctl start ai-workstation-backup.timer`. Not installed:
   `sudo bash scripts/install-backup-timer.sh`.
2. **A run failed:** its `MANIFEST.txt` lists what failed under `## FAILED`. A run that stopped
   before making a directory (too little free space, docker not reachable) leaves no
   manifest; only the journal says why, and `BackupOverdue` is what reports it.
3. **Clear the alert:** fix the cause, then `sudo systemctl start ai-workstation-backup.service`.

### Prometheus Not Scraping Targets

**Symptom:** Prometheus shows "DOWN" for some targets

**Diagnosis:**
```bash
# Check Prometheus targets
curl http://localhost:9091/api/v1/targets | jq '.data.activeTargets[] | select(.health=="down")'

# Check what it's trying to reach
curl http://localhost:9091/api/v1/query?query=up | jq '.data.result[] | select(.value[1]=="0")'
```

**Fixes:**

1. **Target service not running**
   ```bash
   # Check if service is running
   docker ps | grep <service-name>

   # Start it (GPU services sit behind compose profiles and belong to a
   # loadout: curl -X POST http://localhost:8800/activate/<profile>)
   docker compose -f docker/compose.<stack>.yml up -d <service-name>
   ```

2. **Metrics endpoint changed**
   ```bash
   # Update prometheus config (if you have scrape config)
   # Check service port: docker port <service> | grep <expected-port>
   ```

### Grafana Dashboards Blank

**Symptom:** Grafana dashboard shows "No data"

**Diagnosis:**
```bash
# Check Prometheus can be reached from Grafana
# Inside the Docker network Prometheus listens on 9090 (9091 is the host's loopback port)
docker exec grafana wget -qO- http://prometheus:9090/-/healthy

# Check if data exists in Prometheus
curl 'http://localhost:9091/api/v1/query?query=node_cpu_seconds_total' | jq '.status'
```

**Fixes:**

1. **Prometheus datasource not configured**
   ```bash
   # In Grafana UI (http://localhost:3001)
   # Admin → Configuration → Data Sources → Prometheus
   # Set URL: http://prometheus:9090 (provisioned: configs/grafana/provisioning/datasources/prometheus.yml)
   # Test connection
   ```

2. **Metrics not being scraped**
   ```bash
   # Verify targets in Prometheus
   curl -s http://localhost:9091/api/v1/targets | jq '.data.activeTargets[] | {job: .labels.job, health}'
   ```

---

## Quick Recovery Playbook

**When everything breaks:**

```bash
# 1. Don't panic, backup current state
bash scripts/backup.sh volumes

# 2. Identify the problem
bash scripts/healthcheck.sh > /tmp/health.txt
cat /tmp/health.txt

# 3. Stop everything (one compose project per file, so one command per stack;
#    --profile '*' includes the profiled GPU services). Stack names are the
#    compose.<stack>.yml files, the systemd unit stops them all in this order.
#    THIS IS A FULL OUTAGE: it also stops loadout-manager (8800), Caddy and
#    Authentik, so every `curl localhost:8800` below fails until it is back.
#    Bring everything back with `bash scripts/start-all.sh` (it re-activates the
#    loadout that was active), or just the manager with
#    `docker compose -f docker/compose.loadout.yml up -d`.
#    The stacks with a database are only stopped: `down` would remove the database
#    containers and the next start would recreate them, without a backup.
for stack in webui codegen voice training studio inference loadout caddy monitoring; do
  docker compose -f docker/compose.$stack.yml --profile '*' down
done
for stack in agentic auth storage; do
  docker compose -f docker/compose.$stack.yml --profile '*' stop
done

# 4. Check logs
docker logs <failing-service> > /tmp/logs.txt
cat /tmp/logs.txt

# 5. Try to restart just the failing service (a GPU service: re-activate its
#    loadout instead, curl -X POST http://localhost:8800/activate/<profile>;
#    start loadout-manager first if step 3 stopped it)
docker compose -f docker/compose.<tier>.yml up -d <service>

# 6. If that fails, restart the entire tier (GPU tiers: inference, training,
#    studio start nothing on a bare `up -d`; use /activate). For agentic, auth and
#    storage, back up first (step 1): their `up -d` can recreate the database.
docker compose -f docker/compose.<tier>.yml --profile '*' stop
docker compose -f docker/compose.<tier>.yml up -d

# 7. If that fails, consider restore from backup
# Restore scripts are in /data/backups/

# 8. Last resort: contact support with:
# - /tmp/health.txt
# - /tmp/logs.txt
# - Output of: nvidia-smi, df -h, docker ps -a
```

---

## When to Escalate

Contact support if:
- NVLink status shows persistent errors despite power cycle
- Multiple GPU ECC errors detected
- Disk corruption suspected (fsck errors)
- Network isolation rules blocking legitimate traffic
- Authentik PostgreSQL won't start (likely data corruption)

Provide:
- Output of `bash scripts/healthcheck.sh`
- Last 100 lines of relevant service logs
- Hardware status (nvidia-smi, temp, clocks)
- Disk space status (df -h, du -sh)
