# Adapress catch-up upgrade (December 2026)

One-time runbook for the host `adapress`. It takes the host from its
`feat/huihui-fp8-loadout` checkout (`4b412eb`, before 0.2.0) to `af66888`
(0.3.0 plus later merges). The 0.2.0, 0.3.0 and Unreleased upgrade notes in
`CHANGELOG.md` are merged into one order here, so follow this page, not those.

Run everything by hand as `kasemo`, on the host. Run `git` and the repo scripts
**without** `sudo` unless a command shows it.

The commands were checked against the code at `af66888`. The host facts come from
an earlier read-only check and were not re-checked: step 0 does that. None of
the steps has been run on this host.

Read this file from GitHub or a copy: the checkout you move to does not contain it.

Flags on each step:

| Flag | Meaning |
|------|---------|
| `[DATA]` | changes or deletes service data |
| `[SECRETS]` | handles passwords, keys or tokens. Do not paste the output into chat or tickets |
| `[IRREVERSIBLE]` | going back needs a restore from the step 2 backup |

## Decide before the window

**D1. `WORKSTATION_HOST`.** The address clients use. It goes into n8n's webhook
URL, the SearXNG settings, script output and the Loadout Manager's allowed host
names. Both NICs are on DHCP (`eno1` 10 GbE `192.168.1.104`, `eth0` 1 GbE
`192.168.1.103`), so either:

- `kovati.home.arpa`, if **every client** resolves it (check with
  `getent hosts kovati.home.arpa` or `nslookup` on each), or
- `192.168.1.104`, with a DHCP reservation on the router.

Check the router for a reservation for **both** MAC addresses
(`ip -br link show eth0 eno1`). Without one, `.103` and `.104` can change under
the Authentik and SearXNG settings.

With the IP form, the Loadout Manager answers `400` to
`http://kovati.home.arpa:8800` unless you also set
`LOADOUT_ALLOWED_HOSTS=kovati.home.arpa`.

**D2. OpenHands model override.** OpenHands runs today from a second checkout,
`/home/claude/overseer-deploy`, with an uncommitted override that points it at the
coder model. `main` always configures `vllm-4gpu`.

- **Keep it** (recommended if you use OpenHands): step 2 saves the running
  `LLM_*` values, step 13 applies them from the main checkout.
- **Drop it**: skip step 13's override file.

The overseer checkout's extra code (the `openhands-overseer` service) is not on
`main`. If you use it, this upgrade does not carry it over.

**D3. Optional services.** Choose which should run. This runbook removes the old
containers in step 5 and creates only the ones you choose in step 14.

| Service | Notes |
|---------|-------|
| Dify | its database is empty. Needs a new admin and a model plugin |
| Langfuse | new public URL `https://langfuse.ai.local` |
| MCP servers | only if a client uses them. `mcp-code-exec` is a further opt-in |

**D4. Target commit.** `af66888`. Anything merged later is not covered by the
expected outputs below. To take a newer commit, read its upgrade notes first.

**D5. When to restart vLLM** (step 16). Models are unavailable while they reload.

## Window

Plan **1.5 to 2 hours**. The nightly backup runs at about 03:30 UTC, so do not
start between 02:00 and 04:00 UTC. Web apps restart several times. vLLM keeps
serving until step 16.

Work in `tmux`, with console access or a second SSH session open. Set these in
**every new shell**:

```bash
export REPO_ROOT=/home/kasemo/share/src/beta-workstation
export TARGET=af66888
export BK=/data/backups/pre-catchup-202612
cd "$REPO_ROOT"
```

Always use the `/home/kasemo/share/...` path, not `/srv/src/...`. Compose records
the path in each container, and mixing the two recreates containers for no reason.

---

## 0. Checks (read-only, any time before)

```bash
git status -sb | head -5
git rev-parse --short HEAD
git status --porcelain --untracked-files=no
find . -path ./.git -prune -o ! -user kasemo -print | head
node --version && npm --version
df -h /data /var/lib/docker
id -nG | tr ' ' '\n' | grep -x docker
ip -br -4 addr show eth0; ip -br -4 addr show eno1; getent hosts kovati.home.arpa
docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}'
docker network ls -q | xargs docker network inspect --format '{{.Name}} {{range .IPAM.Config}}{{.Subnet}} {{end}}'
grep -E '^([A-Z_]+_TAG|KOVATI_OS_MODE|LOADOUT_REQUIRE_AUTH|WHISPER_GPU|JUMPBOX_IP|LOADOUT_NET_SUBNET|LANGFUSE_URL)=' docker/.env
docker ps -a --format '{{.Names}}\t{{.Image}}\t{{.Label "com.docker.compose.project.working_dir"}}'
docker exec grafana grafana server -v; docker exec prometheus prometheus --version
docker exec alertmanager alertmanager --version; docker exec postgres postgres --version
stat -c '%u:%g %n' /data/n8n /data/n8n-files
systemctl is-enabled ai-workstation; systemctl is-active ai-workstation
curl -s http://localhost:8800/schedule
```

Expect:

- branch `feat/huihui-fp8-loadout`, `4b412eb`, no tracked changes;
- `find` lists at most `configs/searxng/settings.yml` (owned by uid 977, which is
  fine). `sudo chown -R kasemo: <path>` anything else;
- Node 18 or newer, `docker` in your groups, enough free disk for images and a
  second copy of the data;
- bridge gateway `172.17.0.1`. If not, set `OPENHANDS_SANDBOX_BIND_IP=<gateway>`
  in step 4;
- no network other than `ai-loadout` overlaps `172.29.250.0/24`;
- `ai-workstation` disabled and `inactive`. **If it is active, do not stop it:**
  its stop action runs `down` on every stack. Sort that out first;
- no scheduled loadout switch during the window (`/schedule`).

Versions: `main` pins Grafana `13.3.2`, Prometheus `v3.16.0`, Alertmanager
`v0.35.1`, Postgres `16.16`. If the host runs something **newer**, set
`GRAFANA_TAG` / `PROMETHEUS_TAG` / `ALERTMANAGER_TAG` in `docker/.env` to the
running version, and do not recreate Postgres in step 12.

**Optional, saves time in the window.** Pulling these does not touch running
containers or move the tags they use:

```bash
for i in caddy:2.11.9-alpine postgres:16.16-alpine postgres:15.20-alpine redis:7.4.12-alpine \
  ghcr.io/goauthentik/server:2025.2.4 ghcr.io/open-webui/open-webui:v0.13.5 \
  searxng/searxng:2026.11.28-d96f0ec9b n8nio/n8n:1.123.112 ghcr.io/all-hands-ai/openhands:0.59 \
  qdrant/qdrant:v1.19.2-unprivileged qdrant/qdrant:v1.20.2-unprivileged \
  grafana/grafana:13.3.2 prom/prometheus:v3.16.0 prom/alertmanager:v0.35.1 \
  prom/node-exporter:v1.13.1 gcr.io/cadvisor/cadvisor:v0.55.1 \
  ghcr.io/linuxserver/piper:2.5.4-ls141 python:3.12.16-slim \
  fedirz/faster-whisper-server:0.5.0-cuda; do docker pull "$i" || echo "FAILED $i"; done
# if you chose them in D3: langfuse/langfuse:2.95.11 langgenius/dify-api:1.20.0
# langgenius/dify-web:1.20.0 langgenius/dify-plugin-daemon:0.6.15-local langgenius/dify-sandbox:0.2.15
```

---

## 1. Open the window

```bash
sudo systemctl stop ai-workstation-backup.timer
sudo install -d -m 700 -o "$USER" -g "$(id -gn)" "$BK"
git rev-parse HEAD > "$BK/git-head"
docker ps -a --format '{{.Names}} {{.Image}} {{.Status}}' > "$BK/containers.txt"
docker inspect $(docker ps -aq) > "$BK/inspect.json"; chmod 600 "$BK/inspect.json"
systemctl is-active ai-workstation-backup.timer
```

`[SECRETS]` `inspect.json` holds every container's environment.

Expect: `inactive`, and three files in `$BK`.
Stop: `sudo systemctl start ai-workstation-backup.timer` undoes it.

## 2. Full backup `[SECRETS]` `[DATA]`

Nothing after this step is safe without it. It stops some apps.

**2a. Save the Loadout Manager state that lives inside its container.** It is
lost when the container is recreated:

```bash
docker exec loadout-manager sh -c '
  if [ -f /data/wireguard/private.key ] && [ ! -f /data/loadout-manager/wireguard/private.key ]; then
    install -D -m 600 /data/wireguard/private.key /data/loadout-manager/wireguard/private.key
    chmod 700 /data/loadout-manager/wireguard
  fi
  if [ -f /data/.kovati-setup-complete ]; then cp -n /data/.kovati-setup-complete /data/loadout-manager/; fi'
```

**2b. Run the current backup script**, with everything still up:

```bash
sudo bash scripts/backup.sh 2>&1 | tee "$BK/backup-old.log"
sudo ls -t /data/backups | head -3
```

Expect: exit 1 with **only** `label-studio` failed
([#381](https://github.com/kovati-project/beta-forge-workstation/issues/381)).
The other archives are complete, and 2c copies the Label Studio volumes.
**Stop if anything else failed.** This old script does not archive MinIO, Caddy,
Dify, the Loadout Manager state, OpenHands or `docker/.env`, which is what 2c adds.

**2c. Stop the writers and archive by hand.**

```bash
# the OpenHands model settings in use now, for step 13
{ printf 'services:\n  openhands:\n    environment:\n'
  docker inspect openhands --format '{{range .Config.Env}}{{println .}}{{end}}' \
    | grep '^LLM_' | grep -v '^LLM_API_KEY=' | sed 's/^/      - /'
} > "$BK/openhands.local-override.yml"
cat "$BK/openhands.local-override.yml"

docker exec dify-db pg_dumpall -U dify > "$BK/dify-db.sql"
docker stop n8n open-webui grafana openhands dify-api qdrant minio dify-db

# arch <volume-or-host-path> <name> [tar options]; refuses a source that does not exist
arch() {
  local src=$1 name=$2; shift 2
  case $src in
    /*) sudo test -d "$src" || { echo "MISSING $src"; return 1; } ;;
    *)  docker volume inspect "$src" >/dev/null || return 1 ;;
  esac
  docker run --rm -v "$src":/s:ro -v "$BK":/b alpine tar czf "/b/$name.tar.gz" "$@" -C /s .
}
# vol <container> <mount point> -> the volume mounted there
vol() { docker inspect "$1" --format "{{range .Mounts}}{{if eq .Destination \"$2\"}}{{.Name}}{{end}}{{end}}"; }

cp -p docker/.env "$BK/docker.env"
cp -p configs/searxng/settings.yml "$BK/searxng-settings.yml" 2>/dev/null \
  || sudo cp configs/searxng/settings.yml "$BK/searxng-settings.yml"
arch /data/n8n n8n
arch /data/n8n-files n8n-files
arch /data/caddy caddy
arch /data/openhands/state openhands-state
arch /data/loadout-manager loadout-manager
arch /data/minio minio --exclude=./backups --exclude=./models
arch "$(vol dify-db /var/lib/postgresql/data)" dify-db
arch "$(vol qdrant /qdrant/storage)" qdrant
arch "$(vol open-webui /app/backend/data)" open-webui
arch "$(vol grafana /var/lib/grafana)" grafana
arch docker_invokeai-db invokeai-db
for v in $(docker volume ls -q | grep label-studio-data); do arch "$v" "$v"; done

docker start dify-db qdrant minio n8n open-webui grafana openhands dify-api
```

**2d. Keep the images you are about to rebuild**, and the built UI:

```bash
docker tag loadout-manager:latest loadout-manager:pre-catchup
docker tag kovati/minio:RELEASE.2025-10-15T17-29-55Z kovati/minio:pre-catchup
tar czf "$BK/ui-static.tar.gz" -C loadout-manager static
```

**Check:**

```bash
ls -lh "$BK"
for f in "$BK"/*.tar.gz; do gzip -t "$f" || echo "BAD $f"; done
tail -n 3 "$BK/dify-db.sql"
```

Expect: no `MISSING`, `no such volume` or `BAD`, no near-empty archive for n8n, qdrant or
open-webui, and the dump ends with `database cluster dump complete`.
**Stop** if a check fails. To abort here, start the backup timer again. Never run
`docker image prune` or `docker volume prune` until you are satisfied with the
upgrade.

## 3. Move the code

The Loadout Manager and several containers bind-mount files from this checkout, so
the old processes see the new files at once. **From here, do not stop before step 9
is done, and do not use the Loadout UI.** If the host reboots or `loadout-manager`
restarts in between, continue from step 8.

```bash
git rev-parse HEAD > scripts/.last-applied-commit
git fetch origin
git merge-base --is-ancestor main "$TARGET" && git branch -f main "$TARGET" && git checkout main
git rev-parse --short HEAD; cat VERSION; git status --porcelain --untracked-files=no
```

Expect: `af66888`, `0.3.0`, no tracked changes. Git may say `main` is behind
`origin/main`: that is the pin, leave it. The `.last-applied-commit` file is what
makes `update.sh` (step 10) see the changes.

Rollback: `git checkout feat/huihui-fp8-loadout`.

## 4. `docker/.env` and rendered files `[SECRETS]`

Append to the file or edit it in place. Do not replace it (`mv`, `sed -i`): the
running Loadout Manager bind-mounts that one file. **Never run `init-secrets.sh`
without a flag**: that regenerates every secret.

```bash
addenv() { [ -z "$(tail -c1 docker/.env)" ] || echo >> docker/.env; printf '%s=%s\n' "$1" "$2" >> docker/.env; }

addenv WORKSTATION_HOST kovati.home.arpa          # or your D1 choice

# Langfuse: keep the salt the old container ran with, if it had one (API keys depend on it)
salt=$(docker inspect langfuse --format '{{range .Config.Env}}{{println .}}{{end}}' | sed -n 's/^SALT=//p')
if [ -n "$salt" ] && ! grep -q '^LANGFUSE_SALT=.' docker/.env; then addenv LANGFUSE_SALT "$salt"; fi
unset salt

for f in webhook-token langfuse-salt mcp-token dify-keys jupyter-token webui-admin; do
  bash "scripts/init-secrets.sh" "--ensure-$f" || echo "FAILED $f"
done

# The shared MCP token stops opening the MCP servers. Skip if a client still uses it.
addenv MCP_ACCEPT_LEGACY_TOKEN 0

test -f configs/postgres/init.sql || bash scripts/init-secrets.sh --render-postgres-init
bash scripts/init-secrets.sh --render-searxng
chmod 600 docker/.env
```

Also remove any `WHISPER_GPU=` line (`main` pins whisper to GPU 2), and if step 0
asked for it, add `OPENHANDS_SANDBOX_BIND_IP` or a `*_TAG` line. If `JUPYTER_TOKEN`
is `changeme`, replace it. Only if you will use Unsloth, add
`UNSLOTH_STUDIO_PASSWORD` and `UNSLOTH_JUPYTER_PASSWORD`
(`openssl rand -hex 16`; no script flag creates them).

`AUTHENTIK_TOKEN` and `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` come from
those apps' web pages later. `WANDB_API_KEY`, `AUTHENTIK_TAG`, `INVOKEAI_TAG` and
`JUMPBOX_IP` can stay unset.

Check (names only):

```bash
for k in WORKSTATION_HOST WEBUI_ADMIN_PASSWORD DIFY_INNER_API_KEY DIFY_PLUGIN_DAEMON_KEY \
  DIFY_SANDBOX_API_KEY DIFY_REDIS_PASSWORD DIFY_INIT_PASSWORD MCP_AUTH_TOKEN MCP_FILESYSTEM_TOKEN \
  MCP_BROWSER_TOKEN MCP_CODE_EXEC_TOKEN MCP_FETCH_TOKEN ALERTMANAGER_WEBHOOK_TOKEN LANGFUSE_SALT; do
  grep -q "^$k=." docker/.env || echo "missing $k"
done
```

Expect: no output. `--render-searxng` works although `settings.yml` belongs to
uid 977, because it replaces the file and you own the directory.

Rollback: `cp "$BK/docker.env" docker/.env`.

## 5. Remove stale containers `[DATA]`

`update.sh` starts every stopped container it finds and recreates the rest. Removing
these first means they come up only when you ask. Named volumes and `/data` stay.

```bash
for c in whisper langfuse mcp-filesystem mcp-fetch mcp-browser mcp-code-exec; do
  docker rm "$c" 2>/dev/null && echo "removed $c"
done
for c in openhands dify-api dify-worker dify-web dify-redis; do
  docker rm -f "$c" 2>/dev/null && echo "removed $c"
done
docker ps -aq --filter name=openhands-runtime- | xargs -r docker rm -f
```

The last line removes the OpenHands sandboxes: anything installed **inside** them is
lost. `/data/openhands/workspace` and the conversation history stay.

Rollback: recreate from the old checkout (see [Rollback](#rollback)).

## 6. Pre-flight check

```bash
bash scripts/predeploy-check.sh; echo "exit=$?"
```

Expect:

- `exit=1`, **because** of `RECREATE ... <-- vLLM would restart` on `vllm-embed`,
  `vllm-huihui-fp8` and `vllm-huihui-coder-fp8` (they gained healthchecks, or their
  recorded directory no longer exists). Nothing restarts them until step 16;
- `RECREATE` on most other containers;
- **no** `MISMATCH` line;
- `NOT-IN-REPO` only for an `openhands-overseer` container, if you have one;
- missing keys only for optional settings.

**Stop** on any `MISMATCH`, or an unexpected `NOT-IN-REPO`.

## 7. Validate the DCGM counters

`update.sh` recreates the GPU exporter with a new counter list, so try it first
([dcgm-counters.md](dcgm-counters.md)):

```bash
docker run -d --rm --name dcgm-exporter-test --gpus all --cap-add SYS_ADMIN \
  -p 127.0.0.1:9401:9400 \
  -e DCGM_EXPORTER_KUBERNETES=false \
  -e DCGM_EXPORTER_COLLECTORS=/etc/dcgm-exporter/counters.csv \
  -v "$PWD/configs/dcgm/counters.csv:/etc/dcgm-exporter/counters.csv:ro" \
  nvcr.io/nvidia/k8s/dcgm-exporter:3.3.6-3.4.2-ubuntu22.04
sleep 15; docker ps --filter name=dcgm-exporter-test
docker logs dcgm-exporter-test 2>&1 | tail -20
curl -s localhost:9401/metrics | grep '^DCGM_FI_DEV_THERMAL_VIOLATION'
curl -s localhost:9401/metrics | grep '^DCGM_FI_DEV_NVLINK_CRC_FLIT_ERROR_COUNT_TOTAL'
curl -s localhost:9401/metrics | grep '^DCGM_FI_DEV_ECC_DBE_VOL_TOTAL'
curl -s localhost:9401/metrics | grep -c '^DCGM_FI_DEV_GPU_TEMP'
docker rm -f dcgm-exporter-test
```

Expect: the container stays up, thermal violation lines exist, and the last count
is 4. NVLink or ECC lines can be absent on this hardware (see the runbook). **If the
container exits**, stop and fix `configs/dcgm/counters.csv` as that runbook says.

## 8. Build

Nothing running changes.

```bash
bash scripts/deploy-ui.sh --build-only
docker compose -f docker/compose.loadout.yml build loadout-manager
docker compose -f docker/compose.storage.yml build minio
# only if you chose MCP in D3:
docker compose -f docker/compose.agentic.yml --profile code-exec build mcp-filesystem mcp-fetch mcp-browser mcp-code-exec
```

Expect: all succeed. **Do not recreate `loadout-manager` without this build**: the
old image lacks dependencies the new code needs. On failure, fix or roll back
(step 3).

## 9. Network, Loadout Manager, Caddy

Docker cannot change a network's subnet in place. The UI and every Caddy-served
page are down for this step. vLLM and the direct ports keep working.

```bash
docker network inspect ai-loadout --format '{{range .Containers}}{{.Name}} {{end}}'
```

Expect only `caddy loadout-manager`. **Stop** if something else is attached.

```bash
docker stop caddy
docker compose -f docker/compose.loadout.yml down
docker network rm ai-loadout     # "not found" is fine: 'down' may have removed it
bash scripts/deploy-ui.sh --docker-only
docker network inspect ai-loadout --format '{{(index .IPAM.Config 0).Subnet}}'
curl -s http://localhost:8800/status | grep -o '"active_profile":"[^"]*"'
curl -s http://localhost:8800/api/version
```

Expect: `172.29.250.0/24`, `inference-huihui-fp8-dual`, version `0.3.0`.

Then the Caddyfile. Read the diff for local edits you want to keep:

```bash
sudo cp /data/caddy/Caddyfile "$BK/Caddyfile.live"
sudo diff /data/caddy/Caddyfile configs/caddy/Caddyfile.security
docker run --rm -v "$PWD/configs/caddy/Caddyfile.security:/etc/caddy/Caddyfile:ro" \
  caddy:2.11.9-alpine caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
sudo cp configs/caddy/Caddyfile.security /data/caddy/Caddyfile
sudo chmod 644 /data/caddy/Caddyfile
docker compose -f docker/compose.caddy.yml up -d caddy     # never add --no-deps here
ps -o uid=,cmd= -C caddy
curl -sk -o /dev/null -w '%{http_code}\n' --resolve ai.local:443:127.0.0.1 https://ai.local/.health
```

Expect: `Valid configuration`, caddy running as uid `10080`, `200`.

Rollback: `sudo cp "$BK/Caddyfile.live" /data/caddy/Caddyfile`, then see
[Rollback](#rollback) for the old containers.

## 10. `update.sh` `[DATA]` `[IRREVERSIBLE]`

This upgrades the apps and migrates their data **one way**: n8n, Open WebUI
(0.9.6 to 0.13.5), Grafana, Prometheus; MinIO's files change owner. It never
recreates the four databases or restarts GPU services.

`update.sh` runs `git pull`, which would take the newest `main`
([#384](https://github.com/kovati-project/beta-forge-workstation/issues/384)). Pin
it to the target with a temporary local upstream:

```bash
git branch -f deploy-pin "$TARGET"
git branch --set-upstream-to=deploy-pin main
bash scripts/update.sh 2>&1 | tee "$BK/update.log"; echo "exit=${PIPESTATUS[0]}"
```

Do not set `UPDATE_REACTIVATE_LOADOUT`.

Expect these warnings, all normal:

- `The last run did not finish cleanly; retrying everything since 4b412eb`;
- `leaving GPU services alone: ...` and `GPU stack files changed`;
- `not created, so not started here: ...` (Dify, MCP, OpenHands, Langfuse, others);
- `Manual update needed:` for `postgres`, `qdrant`, `authentik-postgres`, `dify-db`
  (step 12).

It ends with `Update complete` and `exit=0`. If it says `finished with errors`,
**leave the pin in place**, fix the cause and run the `update.sh` line again: it
retries the same changes. Once it succeeds, remove the pin:

```bash
git branch --set-upstream-to=origin/main main
git branch -d deploy-pin
git rev-parse --short HEAD                      # af66888
docker ps --format '{{.Names}}\t{{.Status}}'
docker logs n8n 2>&1 | grep -m1 'Editor is now accessible'
curl -s http://localhost:3000/api/config | head -c 300; echo
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:3001/api/health
```

n8n migrations can take a few minutes. Rollback for one app: restore its archive
and run the old image ([Rollback](#rollback)).

## 11. Authentik and client names

On every client, point these names at `192.168.1.104` (hosts file or local DNS):

```text
ai.local auth.ai.local webui.ai.local dify.ai.local openhands.ai.local
langfuse.ai.local comfyui.ai.local invokeai.ai.local kohya.ai.local unsloth.ai.local
```

In Authentik ([authentik-https.md](authentik-https.md)):

1. Confirm the `akadmin` account has a password you hold. If
   `http://192.168.1.104:9080/if/flow/initial-setup/` still offers setup, complete
   it now. `[SECRETS]`
2. Caddy proxy provider: *Forward auth (domain level)*, authentication URL
   `https://ai.local`, cookie domain `ai.local`.
3. Embedded outpost, Advanced settings: `authentik_host` = `https://auth.ai.local/`
   (it is `http://192.168.1.103:9080` now).
4. Confirm your user is in the `authentik Admins` group.

Check: `https://ai.local/loadout/` asks you to sign in, then **Settings > Secrets**
loads. Your browser warns about Caddy's internal certificate until you trust it.

Rollback: set `authentik_host` back.

## 12. Databases `[DATA]` `[IRREVERSIBLE]`

Recreating them moves them to pinned images with healthchecks. Do them one at a
time and check each.

```bash
docker compose -f docker/compose.storage.yml up -d --no-deps postgres
docker compose -f docker/compose.auth.yml    up -d --no-deps postgres
docker compose -f docker/compose.agentic.yml up -d --no-deps dify-db
sleep 30
docker inspect postgres authentik-postgres dify-db --format '{{.Name}} {{.Config.Image}} {{.State.Health.Status}}'
```

Expect: all `healthy`. Sign in to `https://ai.local/loadout/` again to check
Authentik. Skip `postgres` if step 0 showed a version newer than 16.16. If you
chose not to run Dify, `docker stop dify-db` afterwards (its volume stays).

**Qdrant**, one minor version at a time (1.18, 1.19, 1.20). `main` pins it as
`qdrant/qdrant:${QDRANT_TAG:-v1.20.2-unprivileged}`. Keep the `-unprivileged`
suffix. Do not put `QDRANT_TAG` in `docker/.env`.

```bash
curl -s localhost:6333/; echo; curl -s localhost:6333/collections; echo
QDRANT_TAG=v1.19.2-unprivileged docker compose -f docker/compose.storage.yml up -d qdrant
sleep 30
docker inspect qdrant --format '{{.Config.Image}} {{.State.Health.Status}}'
curl -s localhost:6333/; echo; curl -s localhost:6333/collections; echo
docker logs qdrant 2>&1 | grep -iE 'error|panic' | tail -5
```

Expect: 1.19.2, `healthy`, the same four collections. **Only then:**

```bash
docker compose -f docker/compose.storage.yml up -d qdrant
sleep 30
curl -s localhost:6333/; echo; curl -s localhost:6333/collections; echo
```

Expect: 1.20.2, same collections.

Rollback: `docker stop qdrant`, restore `qdrant.tar.gz` into its volume
([Rollback](#rollback)), then
`QDRANT_TAG=v1.18.2-unprivileged docker compose -f docker/compose.storage.yml up -d qdrant`.

## 13. OpenHands

With the override (D2 keep). Compose loads no override file when `-f` is given, so
pass both files. The name must not match `compose.*.yml`.

```bash
cp "$BK/openhands.local-override.yml" docker/openhands.local-override.yml
grep -qx 'docker/openhands.local-override.yml' .git/info/exclude \
  || echo 'docker/openhands.local-override.yml' >> .git/info/exclude
cat docker/openhands.local-override.yml
```

Check the values point at the coder model. Add
`      - LLM_NATIVE_TOOL_CALLING=true` if it is not listed: `main` does not set it
([#383](https://github.com/kovati-project/beta-forge-workstation/issues/383)).

```bash
docker compose -f docker/compose.codegen.yml -f docker/openhands.local-override.yml up -d openhands
docker exec openhands printenv LLM_BASE_URL LLM_MODEL LLM_NATIVE_TOOL_CALLING
sudo grep -oE '"llm_(model|base_url)": *"[^"]*"' /data/openhands/state/settings.json
docker port openhands
```

Expect: your coder values, and port `127.0.0.1:3003` only. In the UI
(`https://openhands.ai.local`), check the model under Settings and run a small task;
then `docker ps --filter name=openhands-runtime- --format '{{.Ports}}'` shows
`172.17.0.1` addresses only.

Without the override (D2 drop), run
`docker compose -f docker/compose.codegen.yml up -d openhands` and set the model in
the UI. It has no model to talk to unless `vllm-4gpu` is running.

**Re-run the two-file command** after any `update.sh`, `start-all.sh`, service boot
or OpenHands start from the Loadout UI: each passes only `compose.codegen.yml`. Do
not run `scripts/deploy-phase11.sh`, which rewrites the saved model settings.

## 14. Optional services (D3) `[DATA]` `[SECRETS]`

**Dify.** Its first start migrates the database.

```bash
docker compose -f docker/compose.agentic.yml up -d dify-api dify-worker dify-beat dify-web \
  dify-plugin-daemon dify-sandbox dify-ssrf-proxy
sleep 90; docker compose -f docker/compose.agentic.yml ps
curl -s http://127.0.0.1:5001/console/api/setup; echo
```

Expect: services up or healthy, and JSON, not an HTTP 500. Then create the admin
**right away** at `https://dify.ai.local/install`; it asks for
`DIFY_INIT_PASSWORD` from `docker/.env` first. Install the
**OpenAI-API-compatible** plugin and add your model with base URL
`http://vllm-huihui-coder-fp8:8000/v1` or `http://vllm-huihui-fp8:8000/v1`
(the model name is in `curl -s localhost:8005/v1/models` / `:8004`).

**Langfuse.**

```bash
docker compose -f docker/compose.storage.yml up -d --no-deps langfuse
```

Open `https://langfuse.ai.local` and create or check the admin account right away.
Sign-up is not disabled by the compose file.

**MCP** (built in step 8). None of the servers publishes a host port now; see
[mcp-client-access.md](mcp-client-access.md).

```bash
docker compose -f docker/compose.agentic.yml up -d mcp-filesystem mcp-fetch mcp-browser
# code execution, only if wanted:
docker compose -f docker/compose.agentic.yml --profile code-exec up -d mcp-code-exec
```

Rollback for any of them: `docker rm -f <container>`.

## 15. App accounts `[SECRETS]`

- **n8n:** `curl -s http://localhost:5678/rest/settings | grep -o '"showSetupOnFirstLoad":[a-z]*'`
  should print `false`, meaning an owner account exists. If it prints `true` or
  nothing, open `http://<host>:5678`: a setup form means there is no owner, so
  create it now. Sign in and open your workflows.
- **Open WebUI:** `curl -s http://localhost:3000/api/config` should not contain
  `"onboarding":true`. Sign in with your account. `WEBUI_ADMIN_PASSWORD` applies
  only if there was no user when it first started (then the login is
  `admin@kovati.local`; change the password under Settings > Account). Check
  **Admin Settings > Connections** lists the vLLM endpoints you expect.
- **Grafana:** sign in at `https://ai.local/grafana/`; confirm the password is not
  a default.

## 16. vLLM and whisper

At the time you chose (D5). The manager stops the stack, starts it again from the
new files, and rolls back if a start fails. This is simplest before step 17; after
it, add `-H "Authorization: Bearer $LOADOUT_API_KEY"` to the `POST`.

```bash
curl -s -X POST http://localhost:8800/activate/inference-huihui-fp8-dual; echo
sleep 30
until curl -s http://localhost:8800/status | grep -q '"switching":false'; do sleep 15; done
curl -s http://localhost:8800/status | grep -oE '"(active_profile|last_error)":(null|"[^"]*")'
for p in 8003 8004 8005 9099; do echo "$p $(curl -s -o /dev/null -w '%{http_code}' localhost:$p/health)"; done
nvidia-smi --query-gpu=index,memory.used,memory.free --format=csv
```

Expect: the same profile, `last_error` null or absent, `200` on 8003 to 8005 and on
9099 (whisper, which shares GPU 2; if only it fails, the models still serve).

## 17. Turn on API authentication `[SECRETS]`

With it off, anyone who reaches `:8800` controls the host. Do step 11's sign-in
check first. Full notes: [security-api-access.md](../security-api-access.md).

```bash
docker exec loadout-manager curl -sX POST 'http://127.0.0.1:8800/api/keys/bootstrap?name=admin'; echo
```

The key is shown **once**; store it in your password manager. A `409` means a key
already exists: use it, or create another on the API Keys page. Then:

```bash
read -rsp 'API key: ' K; echo
addenv() { [ -z "$(tail -c1 docker/.env)" ] || echo >> docker/.env; printf '%s=%s\n' "$1" "$2" >> docker/.env; }
addenv LOADOUT_API_KEY "$K"
addenv LOADOUT_REQUIRE_AUTH true
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8800/api/secrets
curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $K" http://localhost:8800/api/secrets
unset K
```

Expect: `401` then `200`. It is read per request, so no restart is needed. If step
0 or this file already had a `LOADOUT_REQUIRE_AUTH` line, check the **last** one
says `true`. In the browser, use `https://ai.local/loadout/`, not `:8800`.

Rollback: set the line to `false`.

## 18. Firewall

[ufw-setup.md](ufw-setup.md) has the details. UFW alone does not filter Docker's
published ports, hence `--docker-user`. Keep the second session open.

```bash
sudo ss -ltnup | grep -vE '127\.0\.0\.|docker-proxy'     # host services that need their own rule
bash scripts/setup-ufw.sh --allow-from 192.168.1.0/24 --docker-user
```

The second command is a dry run. The script has no rules for file sharing (SMB,
NFS) or other host services you see in the first: add those with `ufw allow` before
applying. `192.168.1.0/24` lets the whole LAN reach the listed ports; use a narrower
CIDR, or repeat `--allow-from`, to restrict them.

```bash
sudo bash scripts/setup-ufw.sh --allow-from 192.168.1.0/24 --docker-user --apply
sudo ufw status verbose
```

Check from **another machine**: a new SSH session opens, `https://ai.local/` loads.
Check on the host that Prometheus targets are up (`http://localhost:9091/targets`).

Rollback: `sudo ufw disable`, then `sudo iptables -F DOCKER-USER`.

## 19. Timers, boot, optional extras

Refresh the backup timer for the new script, which also restarts it:

```bash
sudo bash /home/kasemo/share/src/beta-workstation/scripts/install-backup-timer.sh
```

**Leave `ai-workstation.service` disabled.** Containers already restart by
themselves (`restart: unless-stopped`). The unit runs `start-all.sh`, which also
starts services you may not want and drops the OpenHands override
([#385](https://github.com/kovati-project/beta-forge-workstation/issues/385),
[#383](https://github.com/kovati-project/beta-forge-workstation/issues/383)), and
stopping it takes every stack down.

Optional:

- Health check timer: `sudo bash .../scripts/setup-systemd-service.sh` (writes the
  units without enabling the boot one), then
  `sudo systemctl enable --now ai-workstation-healthcheck.timer`.
- GPU persistence: `bash scripts/enable-gpu-persistence.sh` (dry run), then
  `sudo bash scripts/enable-gpu-persistence.sh --apply`, reboot later.
- `[DATA]` InvokeAI boards from the old volume, **before** InvokeAI first starts:

  ```bash
  docker volume create --label com.docker.compose.project=ai-studio \
    --label com.docker.compose.volume=invokeai-db ai-studio_invokeai-db
  docker run --rm -v docker_invokeai-db:/from:ro -v ai-studio_invokeai-db:/to alpine cp -a /from/. /to/
  ```

- Before activating a **pair** profile, point its model slots at the FP8 copies
  (see the 0.3.0 upgrade notes, #185).

## 20. Verify and close

```bash
K=$(grep '^LOADOUT_API_KEY=' docker/.env | tail -1 | cut -d= -f2-)
curl -s -H "Authorization: Bearer $K" http://localhost:8800/api/version; echo
LOADOUT_API_KEY="$K" bash scripts/healthcheck.sh; unset K
curl -s localhost:9400/metrics | grep -c '^DCGM_FI_DEV_THERMAL_VIOLATION'
bash scripts/predeploy-check.sh
sudo bash scripts/backup.sh
systemctl list-timers ai-workstation-backup.timer --no-pager
git status -sb | head -1
```

Expect:

- version `0.3.0`; GPU count 4;
- health check: no failures other than MCP Filesystem and Fetch if you chose not to
  run MCP ([#385](https://github.com/kovati-project/beta-forge-workstation/issues/385));
- pre-flight: no vLLM lines once step 16 is done. `openhands` shows `RECREATE` if
  you use the override;
- backup: `label-studio` still fails until its stale volumes are dealt with (below),
  and nothing else does;
- `## main...origin/main`, possibly `[behind N]`.

Also check `GPUThermalThrottling` appears at `http://localhost:9091/rules`, and the
Loadout Monitor page draws history.

**Label Studio volumes** `[DATA]` `[IRREVERSIBLE]`, optional. After confirming the
archives from 2c open, you can stop the nightly failure. Removing only the older
volume lets the script back up the other one; removing both makes it skip Label
Studio. `docker volume ls | grep label-studio`, then `docker volume rm <name>`.

Keep `$BK` until you have used n8n, Open WebUI and your agents for a while, then
delete it: it holds secrets.

---

## Rollback

Restore only what broke. A full return to the old state:

1. `git checkout feat/huihui-fp8-loadout`, then `cp "$BK/docker.env" docker/.env`,
   `sudo cp "$BK/searxng-settings.yml" configs/searxng/settings.yml` and, if step 9
   ran, `sudo cp "$BK/Caddyfile.live" /data/caddy/Caddyfile`.
2. `[DATA]` `[IRREVERSIBLE]` Restore migrated data. Stop the container first. This
   **erases** the target:

   ```bash
   # <target> is the volume name or host path, <name> the archive from step 2c
   docker run --rm -v <target>:/t -v "$BK":/b:ro alpine \
     sh -c 'tar tzf /b/<name>.tar.gz >/dev/null && find /t -mindepth 1 -delete && tar xzf /b/<name>.tar.gz -C /t'
   ```

   For Prometheus and Postgres use the archives from 2b and the steps that
   `backup.sh` prints. Do not extract the MinIO archive with the erase step: it
   leaves out `backups` and `models`.
3. The old Caddy and MinIO ran as root without permission to override file
   ownership, so give the files back:
   `sudo chown -R root:root /data/minio /data/caddy/certs /var/log/caddy` (and the
   `caddy-config` volume).
4. Old images:
   `docker tag loadout-manager:pre-catchup loadout-manager:latest` and
   `docker tag kovati/minio:pre-catchup kovati/minio:RELEASE.2025-10-15T17-29-55Z`,
   and `tar xzf "$BK/ui-static.tar.gz" -C loadout-manager`. Floating tags the old
   files use (`:main`, `:latest`) were not moved by this runbook;
   `$BK/inspect.json` records every old image ID.
5. `docker stop caddy loadout-manager && docker rm caddy loadout-manager && docker network rm ai-loadout`,
   then per stack `docker compose -f docker/compose.<stack>.yml up -d --no-build <services>`,
   naming the services in `$BK/containers.txt`. Do not restart vLLM unless it is
   the broken part. OpenHands came from the other checkout: bring it back with
   `sudo docker compose -f /home/claude/overseer-deploy/docker/compose.codegen.yml -f /home/claude/overseer-deploy/docker/compose.codegen.local.yml up -d openhands`.
6. `sudo systemctl start ai-workstation-backup.timer`.

## Known issues to fix in code

| Issue | Effect here |
|-------|-------------|
| [#381](https://github.com/kovati-project/beta-forge-workstation/issues/381) | `backup.sh` fails on `label-studio` when only stale volumes exist |
| [#382](https://github.com/kovati-project/beta-forge-workstation/issues/382) | `backup.sh` does not archive `invokeai-db`, `comfyui-custom-nodes` or `alertmanager-data` |
| [#383](https://github.com/kovati-project/beta-forge-workstation/issues/383) | a local OpenHands model choice is silently reverted; native tool calling is not set |
| [#384](https://github.com/kovati-project/beta-forge-workstation/issues/384) | `update.sh` cannot be pinned to a commit |
| [#385](https://github.com/kovati-project/beta-forge-workstation/issues/385) | `start-all.sh` and `healthcheck.sh` assume optional services are wanted |
| [#386](https://github.com/kovati-project/beta-forge-workstation/issues/386) | docs still name `.102`; a trusted-proxies log check prints nothing with authentication off |
