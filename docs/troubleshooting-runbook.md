# Phase 14 — Operations Runbook: Troubleshooting Guide

[← Security Hardening](../plan/steps/13-security-hardening.md) | [↑ Project Plan](../plan/PROJECT_PLAN.md)

---

## Quick Reference

**Before troubleshooting anything:**
1. Run `bash scripts/healthcheck.sh` to identify failing services
2. Run `sudo bash scripts/backup.sh` to preserve state before changes (`/data/backups` is root-only)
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

# Check specific compose file (--quiet: without it every secret is printed)
docker compose -f docker/compose.storage.yml config --quiet

# Keep the whole startup output. Do not use `bash -x`: the trace prints secrets
# from docker/.env
bash scripts/start-all.sh 2>&1 | tee /tmp/start-all.log
journalctl -u ai-workstation -n 100 --no-pager   # the start at boot
```

**Common Causes & Fixes:**

| Error | Cause | Fix |
|-------|-------|-----|
| `Docker is not running` | Docker daemon not running | `sudo systemctl start docker` |
| `file not found` | Compose file missing | Check `docker/` directory exists |
| `port already in use` | Service already running or port conflict | Find the holder: `docker ps --filter publish=<port>`, else `sudo ss -ltnp`; stop that one (`docker stop <name>`) |
| `image not found` | Image pull failed (network) | `docker pull <image>` manually; MinIO, the MCP servers and Loadout Manager are built here: `docker compose -f docker/compose.<stack>.yml build <service>` |
| `docker/.env is incomplete` (or `is missing`) | The file lacks settings that a database on this machine needs | [below](#start-allsh-says-dockerenv-is-incomplete) |

### `start-all.sh` says `docker/.env` is incomplete

**Symptom:** `ERROR: …/docker/.env is incomplete. It has no value for:` and the names of settings.
No stack is started and nothing is written; at boot, `ai-workstation.service` fails.

**Cause:** a database that is already on this machine needs these settings and the file gives
them no value: it was emptied or cut short, or lines were removed. `start-all.sh` looks for these
before anything else:

| Setting | Needed when there is |
|---|---|
| `POSTGRES_ADMIN_PASSWORD`, `LANGFUSE_DB_PASSWORD` (the latter not with `langfuse` in `DISABLED_SERVICES`) | the `postgres` container or the `ai-storage_postgres-data` volume |
| `AUTHENTIK_PG_PASSWORD`, `AUTHENTIK_SECRET_KEY` | the `authentik-postgres` container, or a database in `/data/authentik/postgres` |
| `DIFY_DB_PASSWORD` | the `dify-db` container or the `ai-agentic_dify-db-data` volume, with or without `DIFY_AT_BOOT` |

It asks Docker only when one of them has no value, and stops too if Docker cannot say what is
there. It checks that these have a value, not that the value is right, and no other setting.

A Dify you no longer use: put any value on its `DIFY_DB_PASSWORD` line, or remove its container
and volume (removing the volume deletes its data).

**Fix:** put the file back from a copy by writing into it. Do not replace it (`mv`, `cp` over a
removed file, an editor that saves to a new file): the Loadout Manager mounts that one file. A
backup run of mode `all` or `configs` keeps a copy as `docker-env`; take the newest run from
before the file was damaged, as a later one holds the damaged file. The copy holds secrets.

```bash
sudo ls /data/backups                                   # pick a run
B=/data/backups/<date-time>/docker-env
sudo test -f "$B" && sudo test -s "$B" && (umask 077
  { [ ! -f docker/.env ] || cp docker/.env "docker/.env.bak-before-restore-$(date +%Y%m%d-%H%M%S)"; } &&
  sudo cat "$B" > docker/.env)
bash scripts/start-all.sh                               # at boot: sudo systemctl start ai-workstation
```

If the last `sudo cat` fails, the `.bak-before-restore-` copy beside `docker/.env` has the old one.
Settings added since that run have to be added again. If `docker/.env` had been removed, or replaced
by another file, also run `docker restart loadout-manager`: it still holds the old one.

Without a copy, add the missing lines with the values the stacks were set up with. Do not run
`init-secrets.sh` without an option: it makes new passwords, which the existing databases refuse.

A lost `LANGFUSE_DB_PASSWORD` need not be the old one: put a new value of at least 16 letters and
digits on its line, start the `postgres` container if it is not running (`docker start postgres`),
and run `bash scripts/init-secrets.sh --sync-db-role-passwords`, which sets the database role to
that value. Then run `start-all.sh`.

### The Data Disk Marker

When `/data` is a disk of its own and is missing or mounted late, an empty folder stands in its
place: containers start on it, and a backup of it looks like any other. A marker on the disk
catches that. Only a disk of its own needs a marker: a folder on the system disk cannot go missing.

**Set it** once, while the disk is mounted, and again after you replace the disk:

```bash
findmnt /data                    # must show your disk
bash scripts/mark-data-disk.sh   # shows what is on it, asks, then marks it
```

It writes `/data/ai-workstation-data-disk` (an id) and records that id in `scripts/.data-disk`
in the checkout, which is not in git or in a backup. From then on, when `/data` does not hold
that marker:

| Script | What it does |
|--------|--------------|
| `start-all.sh` | stops before any stack; also when `/data` is mounted read-only |
| `backup.sh` | exits 2 before it writes or removes anything (a read-only disk that holds the marker is still backed up, to a `BACKUP_ROOT` elsewhere) |
| `healthcheck.sh` | fails; also when `/data` is read-only or does not answer |

`update.sh`, the deploy scripts, `sync-checkpoints.sh`, the Loadout Manager's own actions and
Docker do not look at it.

**When it fires:** mount the disk (`findmnt /data`, `/etc/fstab`). Containers that Docker started
while it was away still see the empty folder: restart them (`docker restart $(docker ps -q)`), then
run `bash scripts/start-all.sh`. If Docker's own files are on that disk
(`docker info --format '{{.DockerRootDir}}'`), run `sudo systemctl restart docker` instead. What was
written meanwhile is on the system disk, hidden under the mount. `cannot read` or `cannot open` in
the message is a warning about permissions, with the command that fixes them; nothing is stopped for
it.

- A new clone of the repo has no record: nothing is checked until you run the command again (it
  keeps the marker that is on the disk).
- A copy of the whole checkout takes the record with it: on another machine, delete
  `scripts/.data-disk` or mark that machine's disk.
- To stop checking: `rm scripts/.data-disk`.
- Without a marker everything works as before. Where the storage root has a disk of its own (mounted
  there, or named in `/etc/fstab`), the three scripts say in one line how to set one.

**Docker starts containers by itself.** At boot it starts every container with a restart policy,
before any script of ours. To make Docker wait for the disk, add this yourself, and only when `/data`
is a disk of its own with a line in `/etc/fstab` (`findmnt --fstab /data` shows it). The price:
while the disk is missing, Docker does not start at all, so no container runs, not even the
dashboard.

```bash
sudo mkdir -p /etc/systemd/system/docker.service.d
printf '[Unit]\nRequiresMountsFor=/data\n' | sudo tee /etc/systemd/system/docker.service.d/wait-for-data.conf
sudo systemctl daemon-reload
```

It counts from the next start of Docker. If the checkout lies on a disk other than `/`, add its
path after `/data`: containers mount files from it too. To remove it:
`sudo rm /etc/systemd/system/docker.service.d/wait-for-data.conf && sudo systemctl daemon-reload`.

### Dify Is Down After a Reboot

**Symptom:** after a reboot or a restart of `ai-workstation.service`, n8n and the MCP servers
run but Dify does not.

**Cause:** the unit's stop step stops Dify, and `start-all.sh` starts it again only with
`DIFY_AT_BOOT=true` in `docker/.env` (see the README's start order before turning that on).

**Fix:** start it by hand, from the checkout, with the command `deploy-phase08.sh` prints plus
`--no-recreate`, so `dify-db` and `dify-redis` are not recreated if the compose file or `docker/.env`
changed since the last deploy:

```bash
docker compose -f docker/compose.agentic.yml up -d --no-recreate dify-api dify-worker dify-beat dify-web dify-plugin-daemon dify-sandbox dify-ssrf-proxy dify-db dify-redis
```

### A Loadout Switch Was Interrupted

**Symptom:** after a restart, a power cut or a crash of the Loadout Manager, the
[SwitchInterrupted](runbooks/alerts.md#switchinterrupted) alert is firing, and no
loadout is active or the active one is only partly running. The Dashboard says that
a switch or a Stop was interrupted, until the manager restarts once more; the
Activity feed keeps it.

**Cause:** the switch was cut off half way. At its start the Loadout Manager only
records what is running; it does not finish or undo the switch.

**Fix:** press **Stop All**, then activate the loadout you want. Until the manager
has checked what was left (up to 2 minutes after its start), activating is refused.

### A Custom Loadout Is Missing

**Symptom:** a loadout you made is gone, or the Loadout page says `About the custom
loadouts file:`, or `Left out, cannot be used:` with `(custom loadouts file)`.

**Cause:** the custom loadouts file, `/data/loadout-manager/custom-profiles.yaml`,
was edited by hand or damaged: it was emptied or removed, it has a name or a
`loadouts:` block twice (only the last one counts), or it has entries outside
`loadouts:`. A save writes back only what was read, so before the first save that
would lose something the Loadout Manager keeps the file that still holds it as
`custom-profiles.yaml.damaged` (then `.damaged-2`, `.damaged-3`): the file itself,
or for an emptied or removed file the previous version, `custom-profiles.yaml.bak`.
With all three names taken, saves are refused until you move a copy away.

**Fix:** look at the file the page names (`sudo cat`, in `/data/loadout-manager/`)
and create the missing loadouts again on the Loadout page, or repair
`custom-profiles.yaml` by hand. Then remove the `.damaged` copy: the page stops
naming it.

### Services Start But Don't Respond

**Symptom:** Container running but HTTP checks timeout

Right after a loadout switch this is normal: a model server can take about half an
hour to load. `GET /status` `health` names what is not healthy yet, and the
Activity feed says [how the start ended](security-api-access.md#how-a-switch-or-stop-ended).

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
docker logs --tail 50 authentik

# Look for:
# - "OperationalError" → PostgreSQL not running
# - "Connection refused" → Redis not running
# - Migration errors → delete nothing: /data/authentik/postgres holds every
#   account. Restore it from a backup: see "Docker Volume Corruption" below

# Fix: start what is not running (--no-recreate leaves the database container as
# it is; authentik waits for PostgreSQL and Redis to be healthy)
docker compose -f docker/compose.auth.yml up -d --no-recreate
```

**Authentik cannot save uploads or read custom templates:**
```bash
docker exec authentik id -u                 # the uid it runs as: 1000 for the pinned image
sudo ls -ldn /data/authentik/media /data/authentik/media/public /data/authentik/custom-templates

# deploy-phase13.sh re-owns media and custom-templates only while they are empty. If one
# has files and another owner, give it to that uid (not /data/authentik itself: the
# database directories below it belong to other users):
sudo chown 1000:1000 /data/authentik/media
sudo test -d /data/authentik/media/public && sudo chown -R 1000:1000 /data/authentik/media/public
sudo chown 1000:1000 /data/authentik/custom-templates
```

**Loadout Manager won't start:**
```bash
docker logs --tail 50 loadout-manager

# Look for:
# - "Docker unavailable" → no access to the Docker socket, or the daemon does not answer
#   (the API runs all the same, and tries Docker again on a later request)
# - Compose refuses to create it while docker/.env is missing (scripts/init-secrets.sh)

# Fix: the container runs as root and gets the socket from compose.loadout.yml
# (your user's groups do not matter to it). Check the mount and recreate it
docker inspect loadout-manager | grep docker.sock
docker compose -f docker/compose.loadout.yml up -d --force-recreate loadout-manager
```

**Open WebUI shows 502 Bad Gateway:**
```bash
docker logs --tail 50 open-webui

# A 502 on https://webui.ai.local/ means Caddy cannot reach Open WebUI: check that
# it runs (a first start takes a while)
docker ps | grep open-webui

# No models to choose from is something else: no vLLM server is running
# (docker ps | grep vllm). Activate a loadout. The GPU services sit behind
# compose profiles (#156), so a bare `up -d` on compose.inference.yml starts nothing:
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

**"has no role langfuse"**, or Phase 9 warns that PostgreSQL lacks the role or database of an app:
the volume was initialised without `init.sql`, for example because its first start was cut short.
PostgreSQL never runs that file again, and no script repairs this. Create the role and its
database in `docker exec -it postgres psql -U admin -d postgres` (the same for `n8n` / `dify`), then
run the sync again to give the role its password:

```sql
CREATE ROLE langfuse LOGIN;
CREATE DATABASE langfuse OWNER langfuse;
GRANT CREATE ON DATABASE langfuse TO langfuse;
```

To replace the passwords themselves (not just re-align them), use
[rotate-postgres-passwords.md](runbooks/rotate-postgres-passwords.md).

**A first start that did not finish.** If the volume was made but is still empty (after a busy port,
for example), run `bash scripts/deploy-phase09.sh` again: it does the first start over. If it cannot
look into the volume, it says so and leaves `init.sql` closed. It also leaves it closed when the
volume holds files but no `PG_VERSION`, or an empty one: PostgreSQL cannot start from that, and no
script repairs or deletes it. It can be a half-made database, or a real one that lost the file in a
power fault, so do not remove it on that sign alone. Only for a new install, where the volume never
held your data: check its date with `docker volume inspect -f '{{.CreatedAt}}'
ai-storage_postgres-data`, then run
`docker compose --env-file docker/.env -f docker/compose.storage.yml rm -sf postgres`,
`docker volume rm ai-storage_postgres-data` (this deletes the database) and
`bash scripts/deploy-phase09.sh`. If it held data, keep the volume and restore from a backup
([restore-new-machine.md](runbooks/restore-new-machine.md)).

### An App Has No Owner, or the API Needs No Key

`healthcheck.sh` and `predeploy-check.sh` warn about this. The first person to open such an app
can become its owner, so do these at once:

| Reported | Fix |
|---|---|
| n8n | Open `https://ai.local/n8n/` and create the owner account |
| Open WebUI | Open `https://webui.ai.local` and create the admin account, or run `bash scripts/init-secrets.sh --ensure-webui-admin` and recreate `open-webui` |
| Dify | Open `https://dify.ai.local/install` and create the admin account. If `DIFY_INIT_PASSWORD` was set in `docker/.env` when `dify-api` started, the page asks for that password first |
| Loadout Manager API | [Create the first key](security-api-access.md#first-key-and-lockout-safety), store it, then set `LOADOUT_REQUIRE_AUTH=true` in `docker/.env`. No restart is needed |

**Authentik:** both scripts also check that it has an owner account, and `healthcheck.sh` fails
while it has none. Open `http://<WORKSTATION_HOST>:9080/if/flow/initial-setup/` (Authentik 2026.5
or newer: `http://<WORKSTATION_HOST>:9080/setup`) and create the admin account.

If that page refuses you (access denied, or it leads to a sign-in instead) while the check still
reports no owner, create a one-time sign-in link for `akadmin` on the workstation. The number is
how long the link stays valid, and its unit depends on the version (`AUTHENTIK_TAG`):

| Authentik | Command | Valid for |
|---|---|---|
| 2025.2 to 2025.8 | `docker exec authentik ak create_recovery_key 1 akadmin` | 1 year |
| 2025.10 and newer | `docker exec authentik ak create_recovery_key 10 akadmin` | 10 minutes |

It prints a path that starts with `/recovery/use-token/`. Use it at once: open
`http://<WORKSTATION_HOST>:9080` followed by that path, which signs you in as `akadmin`, then set a
password at `http://<WORKSTATION_HOST>:9080/if/flow/default-password-change/`. Anyone who has the
link can sign in with it, so do not paste it anywhere.

**"cannot tell":** the app answered with something else, for example while it starts. Run the check
again after a minute. If it stays, open the app and look: an update may have changed its answer.
Authentik is asked through its database (`authentik-postgres`) instead. It also stays "cannot
tell" when no active admin has a password and the check cannot rule out an owner who signs in
another way, for example with another account or through another sign-in service.

---

### A `docker/.env` Write Did Not Finish

The UI shows a banner, actions answer `409 env_write_pending`, and the host scripts refuse to start
anything. Backups that copy `docker/.env` (`backup.sh` with no mode, `all` or `configs`) end as
failed if taken meanwhile, with `docker-env` under `## FAILED` in their `MANIFEST.txt`; run one
again once this is resolved. The `volumes` and `models` modes do not copy the file. For the restore
or remove steps, run in the repository directory on the host:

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

1. **Identify which service caused OOM** (before stopping anything: stopping
   removes the containers, and their logs with them)
   ```bash
   docker logs <service> 2>&1 | grep -i "cuda\|out of memory" | tail -10
   ```

2. **Stop all GPU-using services**
   ```bash
   curl -s http://localhost:8800/status | jq -r .active_profile   # note it: /stop clears it
   # Stops the inference, training and studio stacks (label-studio too; it is back with
   # `docker compose -f docker/compose.training.yml up -d label-studio`)
   curl -X POST http://localhost:8800/stop
   # The stop runs in the background: repeat until "switching" is false and
   # "last_error" is null
   curl -s http://localhost:8800/status | jq '{switching, last_error}'
   ```

3. **Verify VRAM is released**
   ```bash
   nvidia-smi --query-gpu=memory.used --format=csv,noheader
   # Should show <1000 MB on all GPUs
   ```

4. **Fix and restart**

   **If a single service OOM'd:** (often just needs the loadout re-activated,
   which recreates every service of the profile and reloads its models)
   ```bash
   curl -X POST http://localhost:8800/activate/<active-profile>   # the one noted in step 2
   ```

   **If vLLM OOM:** Model too large for GPU pair
   ```bash
   # Option A: Use smaller model
   # Pick a smaller model for the slot, then re-activate the loadout:
   curl -X POST http://localhost:8800/activate/<active-profile>

   # Option B: Reduce GPU memory utilization
   # Edit docker/compose.inference.yml, lower the service's flag, for example:
   # --gpu-memory-utilization 0.92  →  --gpu-memory-utilization 0.85
   # (the loadout VRAM gate reads this value from the compose file too; less memory
   # also means less KV cache, so --max-model-len may have to come down with it),
   # then recreate through the loadout so the profile is applied:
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

A wrong `WHISPER_MODEL` in `docker/.env` or a full GPU needs fixing first. After a
changed `docker/.env`, recreate the container, while the active loadout includes
whisper (`docker restart` keeps the old values):
`docker compose -f docker/compose.inference.yml up -d whisper`. After only freeing
the GPU, `docker restart whisper` is enough. loadout-manager restarts whisper by itself only to free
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
# Check NVLink status: active links on every GPU (exit 0 when all 4 of each are up)
bash scripts/check-nvlink.sh
nvidia-smi nvlink --status -i 0

# Check for link errors
nvidia-smi nvlink --errorcounters -i 0

# Check which GPUs a running vLLM service sees (torch is in the images, not on the host)
docker exec <vllm-container> python3 -c "
import torch
print(f'GPUs: {torch.cuda.device_count()}')
for i in range(torch.cuda.device_count()):
    print(f'GPU {i}: {torch.cuda.get_device_name(i)}')
"
```

**Common Causes:**

| Symptom | Cause | Fix |
|---------|-------|-----|
| `NCCL operation timed out` | NVLink disabled in BIOS | Check motherboard BIOS: NVLink Settings = Enabled |
| `NCCL backend not available` | NCCL comes with the image, not from the host | Check for an image tag override in `docker/.env` (`VLLM_TAG`, `AXOLOTL_TAG`, `UNSLOTH_TAG`) |
| `Link 0: Down` | Hardware failure or power issue | Power cycle: unplug PSU for 30s, reconnect |
| `Link CRC errors` | Thermal throttling | Check for throttling (see GPU Temperature Issues below) |

**Nuclear option (if NVLink completely broken):**
```bash
# Keep NCCL off NVLink: no peer-to-peer, traffic goes through host memory (much
# slower). Add `- NCCL_P2P_DISABLE=1` to the `environment:` of the service(s) in the
# active profile (docker/compose.inference.yml; docker/compose.training.yml for
# axolotl and unsloth). Changing the NCCL_P2P_LEVEL=NVL set there to PIX would not
# do it: PIX still allows NVLink. An `export` in your shell does not reach
# containers. Then re-activate the loadout:
curl -X POST http://localhost:8800/activate/<active-profile>
```

### GPU Temperature Issues

**Symptom:** `nvidia-smi` shows >85°C or thermal throttling messages

**Diagnosis:**
```bash
# Check temperatures
nvidia-smi --query-gpu=index,temperature.gpu --format=csv,noheader

# Check for throttling ("Active" = clocks cut because of heat)
nvidia-smi --query-gpu=index,clocks_throttle_reasons.sw_thermal_slowdown,clocks_throttle_reasons.hw_thermal_slowdown --format=csv,noheader

# Check fan speeds (A5500 has active cooling)
nvidia-smi --query-gpu=index,fan.speed --format=csv,noheader
```

**Fixes:**

1. **Ease the load, least disruptive step first**

   a. If the temperature holds below 90 °C, improve airflow and room temperature
      (step 3) and let a planned job finish.

   b. Stop only the service on the hot card. `/status` names it per GPU:
      ```bash
      curl -s http://localhost:8800/status | jq '.gpus[] | {index, temp_c, active_service}'
      # Stop that one service: Tools page → its card's on/off switch, or
      curl -X POST http://localhost:8800/api/services/<service>/stop
      ```
      This stops only that container; whatever else the loadout runs keeps running.
      It helps when the hot card has a service of its own (for example
      `comfyui` on GPU 0 in `image-studio`, `vllm-embed` on GPU 1). In the 4-GPU
      loadouts one vLLM server spans all four cards, so stopping it idles them all.
      If that service is the training engine (`axolotl`, `unsloth`, `kohya`),
      stopping it ends the training run as well. Start it again later with the same
      switch or `POST /api/services/<service>/start`.

   c. Only if the card keeps heating, stop the whole loadout.

      > **Warning:** `/stop` (Dashboard → Stop All) takes down **every** GPU
      > stack on all cards: inference, training and studio. **A training run
      > ends**, and the containers are removed together with their logs. First
      > note the active loadout and save the logs you need, as in
      > [Before you stop or re-activate a loadout](runbooks/alerts.md#before-you-stop-or-re-activate-a-loadout).

      ```bash
      curl -s http://localhost:8800/status | jq -r .active_profile   # note it: /stop clears it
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
   # Wait 30 minutes with system off (step 2 shut it down)
   # Power on manually and verify temps <70°C idle
   bash scripts/start-all.sh
   # A stopped loadout (1c) stays stopped until you activate it again: use the
   # profile you noted. A single service stopped in 1b: start it from its Tools card.
   curl -X POST http://localhost:8800/activate/<profile>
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

**Quick Fixes:**

```bash
# Nothing in use is removed: the Docker build cache, and untagged images (among
# them the previous images a stack update can be rolled back to)
docker builder prune -f
docker image prune -f

# Intermediate training checkpoints (checkpoint-<step> directories) not changed for
# 30 days. A run that never finished has nothing else. List them first
sudo find /data/checkpoints -type d -name 'checkpoint-*' -prune -mtime +30 -print
```

These delete for good. Run one only after you have read the list above, or copied the images
you want to keep:

```bash
# The checkpoints listed above (sudo: training containers write as root)
sudo find /data/checkpoints -type d -name 'checkpoint-*' -prune -mtime +30 -exec rm -rf {} +
```

```bash
# All images ComfyUI generated (delete InvokeAI images in its UI: its database lists them)
rm -rf /data/outputs/comfyui/*
```

Do not run `docker system prune`: it also removes stopped containers, the stopped
databases included, and unused networks, `docker_default` among them (see "Services Can't
Communicate"). `docker image prune -a` removes every image without a
container, among them those of the loadouts that are not active (many GB to pull
again).

**Medium-term Fixes:**

```bash
# vLLM model directories you no longer use. Delete only what you can download or
# rebuild again, and nothing that a slot link (current, current-b, large),
# docker/compose.inference.yml or configs/axolotl/ points to
du -sh /data/models/vllm/*
ls -l /data/models/vllm
# (copying models into MinIO frees nothing: it keeps its data in /data/minio)
```

```bash
# Delete one of them for good
MODEL=<unused-model>
sudo rm -rf "/data/models/vllm/${MODEL:?}"
```

```bash
# Remove single Docker images you no longer need
docker image ls
docker rmi <image>:<tag>

# LoRA adapters not changed for 90 days. These are your adapters, and old does not
# mean unused: list them, then delete by name
find /data/models/comfyui/loras -type f -mtime +90
```

**Long-term (Hardware):**
- Add external NVMe storage (USB 3.1 Gen 2 adapter)
- Move `/data/models` to secondary SSD
- Set up network storage (NFS from jump box)

### Docker Volume Corruption

**Symptom:** Volume operations fail or PostgreSQL won't start

**Diagnosis:**
```bash
# Check volume integrity (names carry the compose project: ai-storage_postgres-data,
# ai-webui_open-webui-data, ...)
docker volume ls
docker volume inspect <volume-name>

# Try to inspect the actual files
docker run --rm -v <volume-name>:/data:ro alpine ls -la /data | head -20

# Check filesystem: a volume is a directory on the host's disk, so look for disk
# errors in the kernel log (never fsck a mounted filesystem)
sudo dmesg | grep -iE "i/o error|ext4-fs error|xfs.*corrupt|nvme"
```

If a deploy script sent you here because a new container would not use an old one's volume: `V` is
the new volume, and the run to restore is the one you made before removing the old container, not
the last good run of step 3, which may hold the new, empty volume.

**Fix (if corrupted):** restore it from a backup (onto a new machine:
[Restore onto a new machine](runbooks/restore-new-machine.md)). This block only looks and copies:

```bash
# The volume, with the full name that docker volume ls shows
V=<volume-name>

# 1. Stop every container that uses it. Several can: init containers, API and worker
docker ps -a --filter volume="${V:?}"
docker ps -q --filter volume="${V:?}" | xargs -r docker stop

# 2. Keep a copy of the volume as it is (it holds the data: root only)
docker volume inspect "${V:?}" >/dev/null &&
  docker run --rm -e V="$V" -v "$V":/source:ro -v /data/backups:/backup alpine \
    sh -c 'umask 077; tar czf "/backup/corrupted-$V-$(date +%Y%m%d-%H%M%S).tar.gz" -C /source .' &&
  echo copied

# 3. Find the last good run that has the archive of this volume (open-webui.tar.gz,
#    qdrant.tar.gz, ...)
sudo sh -c 'ls -l /data/backups/*/*.tar.gz'
```

```bash
# The folder name of the run, and the archive name without .tar.gz. Check that it reads
RUN=<run>
ARCHIVE=<archive>
docker run --rm -v "/data/backups/${RUN:?}":/source:ro alpine \
  tar tzf "/source/${ARCHIVE:?}.tar.gz" >/dev/null && echo readable
```

Go on, in the same terminal, only if you saw `copied` and `readable`. Step 4 destroys the data in
the volume. It stops at the first command that fails:

```bash
# 4. Remove the containers that hold the volume, then replace the volume
: "${V:?}" "${RUN:?}" "${ARCHIVE:?}" &&
  docker ps -aq --filter volume="$V" | xargs -r docker rm &&
  { ! docker volume inspect "$V" >/dev/null 2>&1 || docker volume rm "$V"; } &&
  docker volume create "$V" &&
  docker run --rm -v "$V":/target -v "/data/backups/$RUN":/source:ro alpine \
    tar xzf "/source/$ARCHIVE.tar.gz" -C /target &&
  echo restored
```

Only if you saw `restored`, start the services again (otherwise fix the cause and repeat step 4).
Name the ones that step 1 listed, without the `...-init-permissions` ones: a bare `up -d` can also
start services that are off on purpose.

```bash
# 5. For a GPU service (vLLM, Kohya, ComfyUI, InvokeAI, trainers) re-activate its loadout
#    instead: curl -X POST http://localhost:8800/activate/<active-profile>
docker compose -f docker/compose.<stack>.yml up -d --no-recreate <service> <service>
```

**Without a usable archive:** after steps 1 and 2, this replaces step 4 and leaves the volume
empty. Everything in it is gone except for the copy from step 2. Go on with step 5 only if you saw
`emptied`:

```bash
: "${V:?}" &&
  docker ps -aq --filter volume="$V" | xargs -r docker rm &&
  docker volume rm "$V" &&
  docker volume create "$V" &&
  echo emptied
```

#### PostgreSQL volumes

The archive of `postgres-data` or `dify-db-data` is a copy of a running database, and such a copy
does not always start. If it doesn't, load the `.sql.gz` dump of the same run into an empty
volume. All blocks below run in the repo folder, in one terminal. In a new terminal, run step 1
again first.

**1. Name the database.** For the shared postgres:

```bash
# as you. RUN = the folder name of the run
RUN=<run>
V=ai-storage_postgres-data; DUMP=postgres-dump; C=postgres; U=admin; F=docker/compose.storage.yml
```

For Dify, instead:

```bash
RUN=<run>
V=ai-agentic_dify-db-data; DUMP=dify-db-dump; C=dify-db; U=dify; F=docker/compose.agentic.yml
```

**2. Check the dump.** Go on only if it prints `database cluster dump complete`:

```bash
sudo gunzip -c "/data/backups/${RUN:?}/${DUMP:?}.sql.gz" | tail -n 20 | grep 'database cluster dump complete'
```

**3. Stop what uses the database, and keep a copy of the volume as it is.** First stop the
services that use it. Run only the block for your database.

Shared postgres only:

```bash
docker compose -f docker/compose.storage.yml stop langfuse
```

Dify only:

```bash
docker compose -f docker/compose.agentic.yml stop dify-api dify-worker dify-beat dify-plugin-daemon
```

Then, for both. Go on only if it says `copied`:

```bash
docker ps -q --filter volume="${V:?}" | xargs -r docker stop
docker volume inspect "${V:?}" >/dev/null &&
  docker run --rm -e V="$V" -v "$V":/source:ro -v /data/backups:/backup alpine \
    sh -c 'umask 077; tar czf "/backup/corrupted-$V-$(date +%Y%m%d-%H%M%S).tar.gz" -C /source .' &&
  echo copied
```

**4. Empty the volume.** **DANGER: deletes what is in it.** The block does nothing unless the dump
of `RUN` is there and complete, and a copy of this volume from the last 24 hours reads to the end.
Go on only if it prints `emptied`:

```bash
: "${V:?}" &&
  { sudo gunzip -c "/data/backups/${RUN:?}/${DUMP:?}.sql.gz" | tail -n 20 | grep -q 'database cluster dump complete' ||
    { echo "STOP: no complete dump for this RUN. Nothing was changed"; false; }; } &&
  COPY=$(sudo find /data/backups -maxdepth 1 -name "corrupted-$V-*.tar.gz" -mmin -1440 | sort | tail -n 1) &&
  sudo tar tzf "${COPY:?no copy from the last 24 hours. Nothing was changed}" >/dev/null &&
  docker ps -aq --filter volume="$V" | xargs -r docker rm &&
  docker volume rm "$V" &&
  docker volume create "$V" &&
  echo emptied
```

**5. Start only the database.** The shared postgres reads `configs/postgres/init.sql` at its first
start on an empty volume, as a user that may not read the file as it is kept (mode 600). So the
block opens it for that start and closes it after. For Dify it leaves the file alone.

```bash
# as you
if [ "${C:?}" = postgres ]; then
  test -f configs/postgres/init.sql || bash scripts/init-secrets.sh --render-postgres-init
  chmod 644 configs/postgres/init.sql
fi
docker compose --env-file docker/.env -f "${F:?}" up -d "${C:?}"
until docker exec "${C:?}" pg_isready -h 127.0.0.1 -U "${U:?}"; do sleep 3; done
if [ "$C" = postgres ]; then chmod 600 configs/postgres/init.sql; fi
```

It ends with `accepting connections`. If it goes on for minutes: Ctrl-C, then `docker logs "$C"`,
and for the shared postgres `chmod 600 configs/postgres/init.sql`.

**6. Load the dump.** A dump loads into every database it holds. So the block loads only a complete
dump, and only while no database of that server has tables; a database that is not there yet is
created by the load:

```bash
# as you
busy=
if ! sudo gunzip -c "/data/backups/${RUN:?}/${DUMP:?}.sql.gz" | tail -n 20 | grep -q 'database cluster dump complete'
then
  echo "STOP: no complete dump for this RUN. Nothing was loaded"
elif dbs=$(docker exec "${C:?}" psql -U "${U:?}" -d postgres -Atc "select datname from pg_database where datallowconn order by datname") &&
  [ -n "$dbs" ] &&
  busy=$(printf '%s\n' "$dbs" | while IFS= read -r db; do
    [ "$(docker exec -e PGDATABASE="$db" "$C" psql -U "$U" -Atc "select count(*) from pg_tables where schemaname not in ('pg_catalog','information_schema')")" = 0 ] || printf ' %s' "$db"
  done) && [ -z "$busy" ]
then
  if ( umask 077; sudo gunzip -c "/data/backups/$RUN/$DUMP.sql.gz" |
         docker exec -i "$C" psql -U "$U" -d postgres > ~/"$DUMP".log 2>&1 )
  then
    echo loaded
    grep -E '(ERROR|FATAL|PANIC):|invalid command' ~/"$DUMP".log | grep -v 'already exists' || echo "no errors"
  else
    echo "STOP: psql failed, see ~/$DUMP.log"
  fi
else
  echo "STOP: nothing was loaded. $C cannot be asked, or has databases with tables, or that cannot be read${busy:+:$busy}"
fi
```

Expect `loaded` and `no errors`. Otherwise do not start the services and delete nothing: fix the
cause and start again at step 3 (it stops the database and copies the volume), then 4, 5 and 6.

After `loaded` and `no errors`, delete the log, which holds password hashes (`rm ~/"$DUMP".log`),
and start what you stopped in step 3.

Shared postgres only:

```bash
docker compose -f docker/compose.storage.yml up -d --no-recreate langfuse
```

Dify only:

```bash
docker compose -f docker/compose.agentic.yml up -d --no-recreate dify-api dify-worker dify-beat dify-plugin-daemon
```

**The volume was already emptied and postgres started without step 5's `chmod`?**
`docker logs postgres` then shows `init.sql: Permission denied`, the container has restarted
with a database that lacks `langfuse`, and the load command in an older run's `MANIFEST.txt` says
`database "langfuse" does not exist`. Delete nothing. The dump creates the databases and their
users itself: set the variables of step 1, check the dump (step 2), stop Langfuse (the shared
postgres block of step 3), run step 5 (it is safe on a database that runs), and run step 6.

**Directories under `/data`** (Authentik's database, n8n and others are not volumes): stop the
containers that use the directory and move it aside (`sudo mv /data/<dir> /data/<dir>.damaged`)
before you run the restore command from `MANIFEST.txt` (of an older run, first see
[which commands not to use](runbooks/restore-new-machine.md#commands-in-an-older-manifesttxt)). Unpacking over the damaged files mixes
the two. The `minio` archive leaves out the `backups` and `models` buckets: move those two back
from `/data/minio.damaged`.

### Restore One File

One file was deleted or damaged, and the rest is fine. Take only that file from a run made before
the damage. Do not do this with files inside a database folder or a database volume.

```bash
# as you
sudo ls /data/backups                        # a run is named YYYYmmdd-HHMMSS
RUN=<run>
ARCHIVE=<archive>                            # the archive name without .tar.gz, for example n8n
sudo tar tzf "/data/backups/$RUN/$ARCHIVE.tar.gz" | grep -i '<part of the file name>'
```

Where the files of an archive live:

| Archive | Listed path | The file |
|---|---|---|
| `n8n`, `n8n-files`, `authentik`, `loadout-manager`, `caddy`, `notebooks`, `minio`, `datasets` | `./<path>` | `/data/<archive>/<path>` |
| `openhands-state` | `./<path>` | `/data/openhands/state/<path>` |
| a volume with plain files (`comfyui-custom-nodes`, `dify-storage`, the `uploads` of `open-webui`; not a database file in it) | `./<path>` | `<path>` under `sudo docker volume inspect -f '{{.Mountpoint}}' <volume>` |
| `project-configs` | `configs/<path>` | `configs/<path>` in the repo folder |
| `lora-adapters` | `loras/<path>` | `/data/models/comfyui/loras/<path>` |
| `vllm-models` | `vllm/<path>` | `/data/models/vllm/<path>` |
| `recent-checkpoints` | `data/checkpoints/<path>` | `/data/checkpoints/<path>` |
| `training-configs` | `configs/<path>` | `/data/configs/<path>` (not the repo's `configs`) |

Stop the service that uses the file (`docker stop <container>`). Then fetch the file into your
home folder and look at it:

```bash
# FILE: the path exactly as listed. TARGET: where it belongs, from the table
FILE='./x'
TARGET='/data/<folder>/x'
rm -f ~/restored-file
( umask 077; sudo tar xzOf "/data/backups/${RUN:?}/${ARCHIVE:?}.tar.gz" "${FILE:?}" > ~/restored-file )
ls -l ~/restored-file                        # is this the file you expect?
```

If it is, keep what is there now and copy it into place. The chain stops if nothing was fetched:

```bash
test -s ~/restored-file &&
  { ! sudo test -e "$TARGET" || sudo cp -p "$TARGET" "$TARGET.before-restore-$(date +%F-%H%M%S)"; } &&
  sudo cp ~/restored-file "$TARGET" &&
  rm ~/restored-file && echo restored
```

`cp` onto a file that exists keeps its owner and mode. A file that was gone now belongs to `root`:
read the owner and mode in the archive
(`sudo tar tzvf "/data/backups/$RUN/$ARCHIVE.tar.gz" --numeric-owner "$FILE"`), and set them with
`sudo chown UID:GID "$TARGET"` and `sudo chmod MODE "$TARGET"` (`-rw-------` is 600, `-rw-r--r--`
is 644).

In every case, start the service you stopped again: `docker start <container>`.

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

# Test connectivity from another container. The services share the ai-workstation
# network (ai-inference, ai-storage, ... are compose project names, not networks);
# the exceptions are listed under "Service not on correct network" below
docker run --net ai-workstation --rm alpine ping -c 3 <service-name>

# Check DNS resolution
docker run --net ai-workstation --rm alpine nslookup <service-name>
```

**Fixes:**

1. **Service not on correct network**
   ```bash
   # Check docker-compose file has correct networks:
   grep -A 4 "networks:" docker/compose.*.yml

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

   # Containers left on docker_default, stopped ones too: report them. Without --check it
   # moves this project's, with their aliases; containers of others and services that
   # compose keeps off ai-workstation are named and left where they are.
   bash scripts/migrate-network.sh --check
   ```

   A container that was created on `docker_default`
   (`docker inspect --format '{{.HostConfig.NetworkMode}}' <name>`) looks for that network at
   every start, also after it was moved. Keep the network until such containers have been
   recreated: `docker network prune` and `docker system prune` remove it, as nothing is
   attached to it any more. If it is gone, `migrate-network.sh --check` names the containers;
   `docker network create docker_default`, run the script, then `docker start <name>` for those
   you need (run models with a loadout switch).

   **Recreating such a container** is only needed to get rid of `docker_default`. Keeping the
   network is safe. Leave a database (`postgres`, `authentik-postgres`, `dify-db`, Qdrant) as
   it is. Before you recreate:

   - **Named volumes** (`docker inspect --format '{{range .Mounts}}{{.Name}} {{end}}' <name>`):
     back up first (`sudo bash scripts/backup.sh`). The image version may change to the one in
     today's file. The volumes belong to the container's old project: keeping `-p` keeps them.
     Deploy scripts expect the project named in the compose file: at a container of another
     project that has a named volume they stop, and say how to back it up and restore it.
   - **Stopped now, or a model or GPU tool** (inference, training, studio): use
     `up --no-start` in place of `up -d`, so that nothing starts. Run models with a loadout
     switch as usual.
   - **More than one compose file** in the label below: give each as its own `-f docker/<file>`.
   - **An init service** hands these their files (Qdrant: only if you recreate it after all).
     Run it first, with the same command ending
     in `up --no-deps <init service>` (if its name is in use, `docker rm` that one-shot):
     - `alertmanager`: `alertmanager-init-permissions`
     - `caddy`: `caddy-init-permissions`
     - `dify-api`: `dify-init-permissions`
     - `dify-plugin-daemon`: `dify-init-permissions`
     - `minio`: `minio-init-permissions`
     - `qdrant`: `qdrant-init-permissions`

   The project, service and compose files of a container:

   ```bash
   docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}
   {{index .Config.Labels "com.docker.compose.service"}}
   {{index .Config.Labels "com.docker.compose.project.config_files"}}' <name>
   ```

   Then, as you, in the repository folder. `<file>` is only the file name from the label: the
   path in front of it can be the loadout manager's (`/compose/`) or another checkout's.

   <!-- recreate-command: test-migrate-network-docker.sh runs the line below -->
   ```bash
   docker compose -p <project> --env-file docker/.env -f docker/<file> up -d --force-recreate --no-deps <service>
   ```

2. **Ports not exposed correctly**
   ```bash
   # Check ports section
   docker port <service-name>

   # Containers reach each other without a published port. For the host, add to
   # compose, on loopback unless the LAN really needs it (many services have no login):
   services:
     my-service:
       ports:
         - "127.0.0.1:8000:8000"  # host:container
   ```

3. **Firewall blocking (unlikely in Docker network)**
   ```bash
   # Check host firewall (read-only)
   sudo ufw show added
   sudo bash scripts/setup-ufw.sh --check

   # Change rules with that script, not by hand: it allows the Docker subnets by
   # default and is a dry run without --apply (docs/runbooks/ufw-setup.md)
   bash scripts/setup-ufw.sh --allow-from <management CIDR> --docker-user
   ```

### Can't Reach Services from Host/Jumpbox

**Symptom:** `curl http://localhost:3000` works but `curl -k https://webui.ai.local/` fails

**Diagnosis:**
```bash
# Check if service is listening
docker port <service-name>

# Check if the name resolves (reads /etc/hosts too, which nslookup and dig skip)
getent hosts webui.ai.local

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

   # Check Caddyfile is mounted (from /data/caddy/Caddyfile)
   docker inspect caddy | grep Caddyfile

   # After a change in configs/caddy/Caddyfile.security: compare. Lines only in
   # /data/caddy/Caddyfile are local edits, which the next block replaces
   diff configs/caddy/Caddyfile.security /data/caddy/Caddyfile
   ```

   ```bash
   # Validate, keep the old file, copy (cp keeps the mounted file) and reload.
   # Needs a running Caddy; if it keeps restarting, see docker logs caddy first
   docker exec -i caddy caddy validate --adapter caddyfile --config /dev/stdin \
       < configs/caddy/Caddyfile.security &&
     sudo cp -p /data/caddy/Caddyfile "/data/caddy/Caddyfile.bak.$(date +%Y%m%d-%H%M%S)" &&
     sudo cp configs/caddy/Caddyfile.security /data/caddy/Caddyfile &&
     docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
   ```

   If the reload fails, do not restart Caddy with the new file.
   [Changing the Caddyfile](runbooks/caddy-subpaths.md#changing-the-caddyfile) says how to go
   back, and how to check a file while Caddy is not running.

2. **DNS resolution failing**
   ```bash
   # Add to /etc/hosts on the client (auth.ai.local serves the Authentik login,
   # see docs/runbooks/authentik-https.md)
   echo "<workstation-ip>  ai.local auth.ai.local webui.ai.local dify.ai.local openhands.ai.local langfuse.ai.local comfyui.ai.local invokeai.ai.local kohya.ai.local unsloth.ai.local overseer.ai.local" | sudo tee -a /etc/hosts

   # Or configure DNS server if available
   nslookup ai.local <dns-server>
   ```

3. **Port not exposed on host**
   ```bash
   # If using a reverse proxy, check that port (80 and 443)
   docker port caddy
   sudo ss -ltnp | grep -E ':(80|443) '   # who holds them (docker-proxy = a container)

   # Start it if it is not running
   docker compose -f docker/compose.caddy.yml up -d
   ```

---

## Agentic Services Issues

### n8n Workflows Not Executing

**Symptom:** Workflows stuck or not triggering

**Diagnosis:**
```bash
# Check n8n logs
docker logs --tail 50 n8n

# Check webhook endpoints (/webhook/ for an active workflow, /webhook-test/ while
# testing in the editor)
curl -i http://localhost:5678/webhook/<path>

# Verify database connectivity (n8n uses SQLite in /data/n8n)
docker exec n8n wget -qO- http://127.0.0.1:5678/healthz/readiness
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
   curl -X POST http://localhost:5678/webhook/<path>

   # From another machine or an outside service it cannot work: port 5678 is loopback
   # only and https://ai.local/n8n/webhook/... is behind Authentik (#474, see
   # docs/runbooks/caddy-subpaths.md "n8n webhooks")
   ```

3. **Missing credentials**
   ```bash
   # Verify credentials are configured in n8n UI
   # n8n (https://ai.local/n8n/) → Credentials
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
   after a switch). A 502 `upstream_closed` means vLLM took the request and then closed the
   connection (it stopped, or failed on that request): check `docker logs` of the vLLM
   service before sending it again. A credential still on `http://vllm-4gpu:8000/v1` works only while an
   `inference-4gpu` loadout is active: re-point it.

```bash
# From inside the n8n container (with LLM_PROXY_API_KEY set the answer is 401
# Unauthorized, which still shows that the address is reachable)
docker exec n8n wget -qO- http://loadout-manager:8801/v1/models
```

### n8n after an upgrade

n8n migrates its SQLite database (`/data/n8n/database.sqlite`) on the first start of a newer
image, one way. Back up first (`sudo bash scripts/backup.sh` archives `/data/n8n`); to roll back,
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

# Check it from inside the container
docker exec openhands ls -l /var/run/docker.sock
docker logs --tail 50 openhands
```

**Fix:**
```bash
# The container opens the mounted socket with its own user: your shell's groups do
# not reach it. Recreate it
docker compose -f docker/compose.codegen.yml up -d --force-recreate openhands

# "permission denied" from docker commands in your own shell is something else:
# add your user to the docker group (one-time), then start a new session
sudo usermod -aG docker $USER
newgrp docker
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
docker logs --tail 100 axolotl 2>&1 | grep -i "memory\|cuda\|oom"

# Check VRAM usage during training
nvidia-smi -l 1  # Refresh every 1s
```

**Fixes:**

The settings are in `configs/axolotl/qlora_4gpu.yml` (or the file that
`AXOLOTL_CONFIG` in `docker/.env` names).

1. **Reduce batch size**
   ```bash
   # micro_batch_size: 2  →  micro_batch_size: 1
   # (gradient_accumulation_steps does not change the peak VRAM; raising it keeps
   # the effective batch size)
   # The trainers are profiled (#156): start them through a training loadout,
   # not a bare `up -d`:
   curl -X POST http://localhost:8800/stop
   curl -s http://localhost:8800/status | jq .switching   # wait for false
   curl -X POST http://localhost:8800/activate/training-lora-text
   ```

2. **Shorten the sequences**
   ```bash
   # sequence_len: 8192  →  sequence_len: 4096
   ```

3. **Use smaller model**
   ```bash
   # base_model: points to a directory under /data/models/vllm, seen by the
   # container as /workspace/models/<name>
   ```

4. **Keep activation checkpointing on** (slower but saves memory)
   ```yaml
   activation_checkpointing:
     enabled: true
   ```

### Training Checkpoint Corruption

**Symptom:** Can't resume training or checkpoint won't load

**Diagnosis:**
```bash
# List checkpoints (Axolotl: one checkpoint-<step> directory per save)
ls -lh /data/checkpoints/

# Check checkpoint integrity: an interrupted save shows as missing or much smaller
# files than in the one before
ls -l /data/checkpoints/axolotl/qlora-run-001/checkpoint-*/
docker logs --tail 50 axolotl
```

**Fix:**

```bash
# Set the corrupted checkpoint aside (sudo: the container writes as root)
sudo mv /data/checkpoints/axolotl/qlora-run-001/checkpoint-<step> \
  /data/checkpoints/axolotl/qlora-run-001/corrupted-checkpoint-<step>

# In configs/axolotl/qlora_4gpu.yml name the last good one:
# resume_from_checkpoint: /workspace/outputs/qlora-run-001/checkpoint-<step>

# Restart training from previous checkpoint or base model, through the loadout
# (if another loadout is active, /stop it first)
curl -X POST http://localhost:8800/activate/training-lora-text
```

---

## Authentication Issues

### Can't Log into Open WebUI

**Symptom:** "Invalid username/password" or "Database error"

**Diagnosis:**
```bash
# Check Open WebUI logs
docker logs --tail 50 open-webui

# Check database (SQLite in the open-webui-data volume, opened read-only)
docker exec open-webui python3 -c '
import sqlite3
db = sqlite3.connect("file:/app/backend/data/webui.db?mode=ro", uri=True)
print(db.execute("PRAGMA integrity_check").fetchone())
print(db.execute("SELECT email, role FROM user LIMIT 5").fetchall())
'
```

**Fixes:**

1. **Reset password** (another admin can do it in the Admin Panel under Users)
   ```bash
   # Via docker exec; it asks for both, so the password is not in your shell history
   docker exec -it open-webui python3 -c '
   import bcrypt, getpass, sqlite3
   email = input("Email: ")
   password = getpass.getpass("New password: ").encode()
   db = sqlite3.connect("/app/backend/data/webui.db")
   hashed = bcrypt.hashpw(password, bcrypt.gensalt()).decode()
   print(db.execute("UPDATE auth SET password = ? WHERE email = ?", (hashed, email)).rowcount, "account(s) changed")
   db.commit()
   '
   ```

2. **Database corrupted**
   ```bash
   # The volume holds every account and chat. Restore it as under "Docker Volume
   # Corruption" above: stack webui, service open-webui, volume
   # ai-webui_open-webui-data, archive open-webui.tar.gz.
   # Only without any backup start empty: steps 1 and 2 there first (a damaged
   # database can often still be read), then "Without a usable archive". Open
   # WebUI then creates the admin from WEBUI_ADMIN_EMAIL and WEBUI_ADMIN_PASSWORD
   # in docker/.env
   ```

### Authentik Login Not Working

**Symptom:** Login redirects loop or "provider not found"

**Diagnosis:**
```bash
# Check Authentik logs
docker logs --tail 50 authentik

# Check Authentik UI
curl -i http://localhost:9080/-/health/live/   # Authentik is on 9080 (9000 is MinIO)
```

**Fixes:**

1. **Provider not configured**
   ```bash
   # Caddy guards the apps with forward auth, so Authentik needs one proxy provider,
   # not a provider per app. In Authentik UI (https://auth.ai.local/if/admin/):
   # Applications → Providers → the proxy provider: "Forward auth (domain level)",
   # Authentication URL https://ai.local, cookie domain ai.local. It belongs to an
   # application and is selected in the embedded outpost (Applications → Outposts).
   # See runbooks/caddy-subpaths.md and, for redirect loops, runbooks/authentik-https.md
   ```

2. **Database issue**
   ```bash
   # Restart Authentik PostgreSQL (service `postgres`, container authentik-postgres)
   docker compose -f docker/compose.auth.yml restart postgres
   sleep 10
   docker compose -f docker/compose.auth.yml restart authentik authentik-worker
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
it: the previous result stands until the run ends. A run with no complete `MANIFEST.txt` counts
as failed once it has written nothing for 6 hours and `backup.sh` no longer holds it. Any
successful run counts, a manual `backup.sh configs` included.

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
   # The scrape config is configs/prometheus/prometheus.yml: container names and
   # container ports, not published ones. Ask from Prometheus itself:
   docker exec prometheus wget -qO- http://<service>:<port>/metrics | head
   # After editing the file, reload it
   docker kill -s HUP prometheus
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
   # In Grafana UI (https://ai.local/grafana/)
   # Connections → Data sources → Prometheus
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

If the machine or its disk is lost, use
[Restore onto a new machine](runbooks/restore-new-machine.md) instead.

```bash
# 1. Don't panic, backup current state
sudo bash scripts/backup.sh volumes

# 2. Identify the problem
bash scripts/healthcheck.sh > /tmp/health.txt
cat /tmp/health.txt

# 3. Check logs, before step 4: `down` removes containers and their logs with them
docker logs <failing-service> > /tmp/logs.txt 2>&1
cat /tmp/logs.txt
```

```bash
# 4. Stop everything (one compose project per file, so one command per stack;
#    --profile '*' includes the profiled GPU services). Stack names are the
#    compose.<stack>.yml files; the systemd unit stops them all the same way.
#    THIS IS A FULL OUTAGE: it also stops loadout-manager (8800), Caddy and
#    Authentik, so every `curl localhost:8800` below fails until it is back.
#    Bring everything back with `bash scripts/start-all.sh` (it re-activates the
#    loadout that was active), or just the manager with
#    `docker compose -f docker/compose.loadout.yml up -d`.
#    The stacks with a database are only stopped: `down` would remove the database
#    containers and the next start would recreate them, without a backup.
#    Let the stops finish: once their containers have been recreated with this
#    change, databases and other services that save state on shutdown have up to
#    60 s (stop_grace_period in the compose files). Do not pass a shorter
#    -t / --timeout. Recreating a database (postgres, qdrant, authentik-postgres,
#    dify-db) by hand: back up first, then `docker stop -t 60 <container>` before
#    the `up -d`, to give it the full time on this first recreate. If that `up -d`
#    fails, the database stays down: `docker start <container>` brings the old
#    container back. If compose had already created the new container, this starts
#    that one: check `docker logs <container>`. If it was the old one, fix the
#    error and redo the recreate. If there is no such container, it was removed,
#    or `docker ps -a` shows it as `<hash>_<container>` (its data is kept outside
#    it): fix the error and run the `up -d` again.
for stack in webui codegen voice training studio inference loadout caddy monitoring; do
  docker compose -f docker/compose.$stack.yml --profile '*' down
done
for stack in agentic auth storage; do
  docker compose -f docker/compose.$stack.yml --profile '*' stop
done
```

```bash
# 5. Try to restart just the failing service (a GPU service: re-activate its
#    loadout instead, curl -X POST http://localhost:8800/activate/<profile>;
#    start loadout-manager first if step 4 stopped it)
docker compose -f docker/compose.<tier>.yml up -d <service>
```

```bash
# 6. If that fails, restart the entire tier (GPU tiers: inference, training,
#    studio start nothing on a bare `up -d`; use /activate). For agentic, auth and
#    storage, back up first (step 1): their `up -d` can recreate the database.
docker compose -f docker/compose.<tier>.yml --profile '*' stop
docker compose -f docker/compose.<tier>.yml up -d
```

```bash
# 7. If that fails, consider restore from backup
# Each run in /data/backups/ has its restore commands in MANIFEST.txt
sudo ls /data/backups
sudo cat /data/backups/<run>/MANIFEST.txt

# 8. Last resort: contact support with (logs can hold secrets: read them first):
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
