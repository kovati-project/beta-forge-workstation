# Adapress catch-up upgrade (December 2026)

One-time runbook for the host `adapress`. It takes the host from its
`feat/huihui-fp8-loadout` checkout (`4b412eb`, before 0.2.0) to `5ab203c`
(0.3.0 plus later merges). The 0.2.0, 0.3.0 and Unreleased upgrade notes in
`CHANGELOG.md` are merged into one order here, so follow this page, not those.

Run everything by hand as `kasemo`, on the host. Run `git` and the repo scripts
**without** `sudo` unless a command shows it.

The commands were checked against the code at `5ab203c`. The host facts come from
an earlier read-only check and were not re-checked: step 0 does that.

**Steps 0 to 14 are done on this host: do not run them again.** A
[read-only host check on 2026-12-25 at 16:30 UTC](https://github.com/kovati-project/beta-forge-workstation/issues/75#issuecomment-8071143693)
found it at `5ab203c`, with the browser account checks still open and steps 16 to 20
not run.

**After step 14**, continue with [the next deploy](adapress-next-deploy.md): it combines
steps 15 to 20 with the update to current `main`.

Read this file from `main` on GitHub, or a copy of that. The checkout you move to
holds an older version of it.

Flags on each step:

| Flag | Meaning |
|------|---------|
| `[DATA]` | changes or deletes service data |
| `[SECRETS]` | handles passwords, keys or tokens. Do not paste the output into chat or tickets |
| `[IRREVERSIBLE]` | going back needs a restore from the step 2 backup |

## Decide before the window

**D1. `WORKSTATION_HOST`.** The address clients use. It goes into the SearXNG
settings, script output and the Loadout Manager's allowed host names (not into
n8n's webhook URLs, which are `https://ai.local/n8n/` since #474). Both NICs are on DHCP (`eno1` 10 GbE `192.168.1.104`, `eth0` 1 GbE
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
coder model. `5ab203c` always configures `vllm-4gpu`. Later `main` reads the model
settings from `OPENHANDS_LLM_*` in `docker/.env` (#383); step 13 covers both.

- **Keep it** (recommended if you use OpenHands): step 2 saves the running
  `LLM_*` values, step 13 applies them from the main checkout.
- **Drop it**: skip step 13's `.env` keys or override file.

The overseer checkout's extra code (the `openhands-overseer` service) is not in
the target commit of this runbook (it came to `main` later, with #276). If you use it, this upgrade does not carry it over.

**D3. Optional services.** Choose which should run. This runbook removes the old
containers in step 5 and creates only the ones you choose in step 14.

| Service | Notes |
|---------|-------|
| Dify | its database is empty. Needs a new admin and a model plugin |
| Langfuse | new public URL `https://langfuse.ai.local` |
| MCP servers | only if a client uses them. `mcp-code-exec` is a further opt-in |

**D4. Target commit.** `5ab203c`. It differs from `af66888`, where this runbook
was first written, only in the web UI, one input check on the Config page (a masked
secret is no longer accepted as a new value), tests and docs: no compose file,
script, config or dependency changed. Anything merged later is not covered by the
expected outputs below. To take a newer commit, read its upgrade notes first.

**D5. When to restart vLLM** (step 16). Models are unavailable while they reload.

## Window

Plan **1.5 to 2 hours**. The nightly backup starts between 03:30 and about 03:40 in the
host's time zone (03:30 plus up to 10 minutes of random delay; read it as UTC here), so do not
start between 02:00 and 04:00 UTC. Web apps restart several times. vLLM keeps
serving until step 16.

Work in `tmux`, with console access or a second SSH session open. Set these in
**every new shell**:

```bash
export REPO_ROOT=/home/kasemo/share/src/beta-workstation
export TARGET=5ab203c
export BK=/data/backups/pre-catchup-202612
cd "$REPO_ROOT"
```

Always use the `/home/kasemo/share/...` path, not `/srv/src/...`. Compose records
the path in each container, and mixing the two recreates containers for no reason.

---

## 0. Checks (any time before)

The commands only read. The one exception is marked below: it appends to
`docker/.env` if a setting has to be switched off.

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
curl -s localhost:6333/ | grep -o '"version":"[^"]*"'; echo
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
- no scheduled loadout switch during the window (`/schedule`);
- Qdrant `"version":"1.18.x"`. The old compose file uses `qdrant/qdrant:latest`, so
  it could be anything. **STOP if it is not 1.18**: step 12 assumes it, and another
  version needs a different path (older needs more hops, newer than 1.20 would be a
  downgrade);
- from the `.env` grep: no `QDRANT_TAG`; no `KOVATI_OS_MODE` line, or
  `workstation`; no `LOADOUT_REQUIRE_AUTH` line, or `false`.

**STOP if `KOVATI_OS_MODE=appliance` or `LOADOUT_REQUIRE_AUTH=true`.** The new
Loadout Manager would require API keys from its first start (#284), before any key
exists, and steps 9 and 16 would be refused. Switch it off for the window by
appending a line (the last line wins; the old code ignores it), and put it back in
step 17, after the admin key exists:

```bash
# only for the setting that is on
printf '\nKOVATI_OS_MODE=workstation\n' >> docker/.env
printf '\nLOADOUT_REQUIRE_AUTH=false\n' >> docker/.env
```

Versions: `main` pins Grafana `13.3.2`, Prometheus `v3.16.0`, Alertmanager
`v0.35.1`, Postgres `16.16`. If the host runs something **newer**, set
`GRAFANA_TAG` / `PROMETHEUS_TAG` / `ALERTMANAGER_TAG` in `docker/.env` to the
running version, and do not recreate Postgres in step 12.

**Optional, saves time in the window.** Pulling these does not touch running
containers or move the tags they use:

```bash
for i in caddy:2.11.9-alpine postgres:16.16-alpine postgres:15.20-alpine redis:7.4.12-alpine \
  beryju/authentik:2025.2.4 ghcr.io/open-webui/open-webui:v0.13.5 \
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

Run steps 1 and 2 **once** per attempt, and never again after step 3: a second run
would overwrite the backup with upgraded state. For a new attempt after an abort,
use a new `BK` directory.

```bash
sudo systemctl stop ai-workstation-backup.timer
sudo install -d -m 700 -o "$USER" -g "$(id -gn)" "$BK"
git rev-parse HEAD > "$BK/git-head"
docker ps -a --format '{{.Names}} {{.Image}} {{.Status}}' > "$BK/containers.txt"
docker inspect $(docker ps -aq) > "$BK/inspect.json"; chmod 600 "$BK/inspect.json"
curl -s localhost:6333/ | grep -o '"version":"[^"]*"' | cut -d'"' -f4 > "$BK/qdrant-version"
cat "$BK/qdrant-version"
curl -s localhost:6333/collections > "$BK/qdrant-collections.json"
docker pull "qdrant/qdrant:v$(cat "$BK/qdrant-version")-unprivileged"   # the rollback image
systemctl is-active ai-workstation-backup.timer
```

`[SECRETS]` `inspect.json` holds every container's environment.

Expect: a `1.18.x` version, a successful pull, `inactive`, and the files in `$BK`.
**STOP** otherwise.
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

**2b. Run the current backup script**, with everything still up, and copy what a
database rollback needs into `$BK` (the script deletes its own runs after 30 days):

```bash
sudo bash scripts/backup.sh 2>&1 | tee "$BK/backup-old.log"
awk '/^Location:/ {print $2}' "$BK/backup-old.log" > "$BK/run2b-dir"
RUN2B=$(cat "$BK/run2b-dir"); echo "run directory: $RUN2B"
install -d -m 700 "$BK/run2b"
for f in MANIFEST.txt postgres-dump.sql.gz authentik-db-dump.sql.gz authentik.tar.gz; do
  sudo install -m 600 -o "$USER" "$RUN2B/$f" "$BK/run2b/$f" || echo "STOP: $f is not in the backup"
done
```

The script exits 1 because `label-studio` fails
([#381](https://github.com/kovati-project/beta-forge-workstation/issues/381)). A
stopped database or a missing volume is **not** a failure to this old script, only a
"skipped" line, so check both:

```bash
for f in postgres-dump authentik-db-dump; do
  gunzip -c "$BK/run2b/$f.sql.gz" | tail -n 10 | grep -c 'database cluster dump complete' >/dev/null \
    && echo "ok $f" || echo "STOP: $f is missing or incomplete"
done
[ -s "$BK/run2b/authentik.tar.gz" ] && gzip -t "$BK/run2b/authentik.tar.gz" \
  && echo "ok authentik" || echo "STOP: authentik.tar.gz"
sed -n '/^## Skipped/,/^$/p; /^## FAILED/,/^$/p' "$BK/run2b/MANIFEST.txt"
```

Expect: three `ok` lines; `FAILED` lists only `label-studio` (or nothing); and there is no
`Skipped` list, or it names only `label-studio`, `lora-adapters`,
`training-configs` or `recent-checkpoints` (no such data to copy).
**STOP** if any `STOP:` line appears, or `n8n`, `authentik`, `postgres`,
`postgres-dump`, `authentik-db-dump`, `qdrant`, `open-webui`, `grafana` or
`prometheus` is skipped or failed.

This old script does not archive MinIO, Caddy, Dify, the Loadout Manager state,
OpenHands or `docker/.env`, which is what 2c adds.

**2c. Stop the writers and archive by hand.**

```bash
# the OpenHands model settings in use now, for step 13
{ printf 'services:\n  openhands:\n    environment:\n'
  docker inspect openhands --format '{{range .Config.Env}}{{println .}}{{end}}' \
    | grep '^LLM_' | grep -v '^LLM_API_KEY=' | sed 's/^/      - /'
} > "$BK/openhands.local-override.yml"
cat "$BK/openhands.local-override.yml"

docker exec dify-db pg_dumpall -U dify > "$BK/dify-db.sql"

# tables per database, to verify a database restore
counts() {  # counts <container> <user>
  local db
  for db in $(docker exec "$1" psql -U "$2" -d postgres -Atc 'select datname from pg_database where not datistemplate order by 1'); do
    echo "$db $(docker exec "$1" psql -U "$2" -d "$db" -Atc "select count(*) from information_schema.tables where table_schema='public'")"
  done
}
counts postgres admin > "$BK/postgres-counts.txt"
counts authentik-postgres authentik > "$BK/authentik-counts.txt"
cat "$BK/postgres-counts.txt" "$BK/authentik-counts.txt"

docker stop n8n open-webui grafana openhands dify-api qdrant minio dify-db

# arch <volume-or-host-path> <name> [tar options]; refuses a source that does not exist
arch() {
  local src=$1 name=$2; shift 2
  case $src in
    /*) sudo test -d "$src" || { echo "MISSING $src"; return 1; } ;;
    *)  docker volume inspect "$src" >/dev/null || return 1 ;;
  esac
  docker run --rm -v "$src":/s:ro -v "$BK":/b alpine tar czf "/b/$name.tar.gz" "$@" -C /s . \
    && echo "$name $src" >> "$BK/targets.txt"   # where a restore puts it back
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
if docker volume inspect ai-studio_invokeai-db >/dev/null 2>&1; then
  arch ai-studio_invokeai-db invokeai-db-target   # already exists: step 19 must not copy over it
fi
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
tail -n 10 "$BK/dify-db.sql"
cat "$BK/targets.txt"
```

Expect: no `MISSING`, `no such volume` or `BAD`, no near-empty archive for n8n, qdrant or
open-webui, and the dump ends with `database cluster dump complete`.
**Stop** if a check fails. To abort here, start the backup timer again. Never run
`docker image prune` or `docker volume prune` until you are satisfied with the
upgrade.

## If you stop between steps 3 and 9

"**Stop**" in steps 3 to 9 means: do not go on. Either fix the cause and continue
now, or run this block to return to the old checkout. Do not leave the host in
between. Lines for steps you have not reached do no harm.

```bash
docker rm -f dcgm-exporter-test 2>/dev/null                        # step 7
git checkout feat/huihui-fp8-loadout                               # step 3
cp "$BK/docker.env" docker/.env                                    # step 4
sudo cp "$BK/searxng-settings.yml" configs/searxng/settings.yml    # step 4
docker tag loadout-manager:pre-catchup loadout-manager:latest      # step 8
docker tag kovati/minio:pre-catchup kovati/minio:RELEASE.2025-10-15T17-29-55Z
tar xzf "$BK/ui-static.tar.gz" -C loadout-manager
docker compose -f docker/compose.loadout.yml up -d --no-build --force-recreate loadout-manager
# the old code reads these from inside the container
docker exec loadout-manager sh -c 'd=/data/loadout-manager
  [ -f $d/wireguard/private.key ] && install -D -m 600 $d/wireguard/private.key /data/wireguard/private.key
  [ -f $d/.kovati-setup-complete ] && cp -n $d/.kovati-setup-complete /data/
  true'
sudo systemctl start ai-workstation-backup.timer
```

After step 5, also bring back what you removed and `$BK/containers.txt` shows as
`Up`. Run only the lines for those; containers that were `Exited` can stay away.

```bash
# openhands
sudo docker compose -f /home/claude/overseer-deploy/docker/compose.codegen.yml \
  -f /home/claude/overseer-deploy/docker/compose.codegen.local.yml up -d openhands
# dify-api, dify-web, dify-redis
docker compose -f docker/compose.agentic.yml up -d --no-deps --no-build dify-redis dify-api dify-web
# mcp-filesystem, mcp-fetch, mcp-browser
docker compose -f docker/compose.agentic.yml up -d --no-deps --no-build mcp-filesystem mcp-fetch mcp-browser
# mcp-code-exec
docker compose -f docker/compose.agentic.yml --profile code-exec up -d --no-deps --no-build mcp-code-exec
# langfuse
docker compose -f docker/compose.storage.yml up -d --no-deps langfuse
# whisper
docker compose -f docker/compose.voice.yml up -d --no-deps whisper
```

The old compose files have no `dify-worker`. If `containers.txt` shows one, its
definition is in `$BK/inspect.json`.

**If step 9 had already started**, run this **before** the block above, because the
old files cannot reuse the new network:

```bash
docker rm -f caddy loadout-manager
docker network rm ai-loadout
sudo test -f "$BK/Caddyfile.live" && sudo cp "$BK/Caddyfile.live" /data/caddy/Caddyfile
sudo chown -R root:root /data/caddy/certs /var/log/caddy
docker volume inspect ai-caddy_caddy-config >/dev/null \
  && docker run --rm -v ai-caddy_caddy-config:/t alpine chown -R 0:0 /t
```

and after the block, `docker compose -f docker/compose.caddy.yml up -d --no-build caddy`.

## 3. Move the code

The Loadout Manager and several containers bind-mount files from this checkout, so
the old processes see the new files at once. **From here until step 9 is done, either
finish or [abort](#if-you-stop-between-steps-3-and-9), and do not use the Loadout
UI.** If the host reboots or `loadout-manager` restarts in between, continue from
step 8.

```bash
[ -s scripts/.last-applied-commit ] || git rev-parse 4b412eb > scripts/.last-applied-commit
cat scripts/.last-applied-commit      # starts with 4b412eb
git fetch origin
git merge-base --is-ancestor main "$TARGET" && git branch -f main "$TARGET" && git checkout main
git rev-parse --short HEAD; cat VERSION; git status --porcelain --untracked-files=no
```

Expect: `5ab203c`, `0.3.0`, no tracked changes. Git may say `main` is behind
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

Do **not** add `MCP_ACCEPT_LEGACY_TOKEN=0` here (it is in `.env.example`): that
comes after the clients have their own tokens, in step 15b.

Rollback: `cp "$BK/docker.env" docker/.env`. To give up:
[abort](#if-you-stop-between-steps-3-and-9).

## 5. Remove stale containers `[DATA]` `[IRREVERSIBLE]`

`update.sh` starts every stopped container it finds and recreates the rest. Removing
these first means they come up only when you ask. Named volumes and `/data` stay.

```bash
for c in whisper langfuse mcp-filesystem mcp-fetch mcp-browser mcp-code-exec \
  openhands dify-api dify-worker dify-web dify-redis; do
  if docker container inspect "$c" >/dev/null 2>&1; then docker rm -f "$c" && echo "removed $c"; fi
done
docker ps -a --format '{{.Names}}' \
  | grep -xE 'whisper|langfuse|mcp-(filesystem|fetch|browser|code-exec)|openhands|dify-(api|worker|web|redis)'
docker ps -aq --filter name=openhands-runtime- | xargs -r docker rm -f
docker ps -aq --filter name=openhands-invariant-server | xargs -r docker rm -f
```

Expect: the `grep` prints nothing. A leftover `whisper` would show as `MISMATCH` in
step 6. If whisper was running, speech-to-text is off until step 16.

The last line removes the OpenHands sandboxes: anything installed **inside** them is
lost for good. `/data/openhands/workspace` and the conversation history stay.

Rollback for the other containers:
[abort](#if-you-stop-between-steps-3-and-9).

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
- `NOT-IN-REPO` only for an `openhands-overseer` container, if you have one. Rows that say
  `not ours` are other apps' containers that only share a service name with ours: leave them;
- missing keys only for optional settings.

**Stop** on any `MISMATCH`, `NOT-CHECKED` (an older script prints
`warning: ... does not render` instead) or unexpected `NOT-IN-REPO`. A `MISMATCH` is fixed
by `docker rm -f <container>` if you know what it is; then run the check again.
Otherwise [abort](#if-you-stop-between-steps-3-and-9).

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
# The first metrics take about 45 s (30 s collect interval): wait up to 90 s for 4 GPUs.
for _ in $(seq 18); do
  [ "$(curl -s localhost:9401/metrics | grep -c '^DCGM_FI_DEV_GPU_TEMP')" = 4 ] && break
  sleep 5
done
docker ps --filter name=dcgm-exporter-test
docker logs dcgm-exporter-test 2>&1 | tail -20
curl -s localhost:9401/metrics | grep '^DCGM_FI_DEV_THERMAL_VIOLATION'
curl -s localhost:9401/metrics | grep '^DCGM_FI_DEV_NVLINK_CRC_FLIT_ERROR_COUNT_TOTAL'
curl -s localhost:9401/metrics | grep '^DCGM_FI_DEV_ECC_DBE_VOL_TOTAL'
curl -s localhost:9401/metrics | grep -c '^DCGM_FI_DEV_GPU_TEMP'
docker rm -f dcgm-exporter-test
```

Expect: the container stays up, thermal violation lines exist, and the last count
is 4. NVLink or ECC lines can be absent on this hardware (see the runbook). **Stop if
the container exits** or the counts are wrong: run `docker rm -f dcgm-exporter-test`,
then [abort](#if-you-stop-between-steps-3-and-9). Fix
`configs/dcgm/counters.csv` as that runbook says, in the repository, before a new
attempt.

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
old image lacks dependencies the new code needs. On failure, fix it or
[abort](#if-you-stop-between-steps-3-and-9).

## 9. Network, Loadout Manager, Caddy `[DATA]`

Caddy's init container changes the owner of `/data/caddy/certs`, `/var/log/caddy`
and the `ai-caddy_caddy-config` volume to uid 10080.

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
sudo cp -n /data/caddy/Caddyfile "$BK/Caddyfile.live"   # -n: a re-run keeps the first copy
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

If any part of this step fails and you cannot fix it now, follow
[abort](#if-you-stop-between-steps-3-and-9), including its step 9 part.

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
git rev-parse --short HEAD                      # 5ab203c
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
time and check each. Each one is stopped first with 60 s to shut down cleanly: the
old containers have only 10 s.

If a recreate fails after its `docker stop` (wrong directory, a missing variable, a failed
pull), that service stays down. `docker start <container>` brings the old container back, or
starts the new one if compose had already made it (check `docker logs <container>`). If it
was the old one, the container has not been recreated yet: fix the error and run the line again. If
there is no such container, it was removed, or `docker ps -a` shows it as `<hash>_<container>`;
its data is kept outside it. Fix the error, then run only the part of the line after `&&`,
with any variable set there (`QDRANT_TAG=...` below). **Not after the Qdrant rollback at the
end of this step**, which has its own advice.

```bash
docker stop -t 60 postgres && docker compose -f docker/compose.storage.yml up -d --no-deps postgres
docker stop -t 60 authentik-postgres && docker compose -f docker/compose.auth.yml up -d --no-deps postgres
docker stop -t 60 dify-db && docker compose -f docker/compose.agentic.yml up -d --no-deps dify-db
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
old=$(cat "$BK/qdrant-version")
now=$(curl -s localhost:6333/ | grep -o '"version":"[^"]*"' | cut -d'"' -f4)
echo "recorded=$old running=$now"; curl -s localhost:6333/collections; echo
```

Expect: both `1.18.x` and equal, and the collections from
`$BK/qdrant-collections.json`. **STOP otherwise**, and leave Qdrant as it is.

```bash
if [[ $now == 1.18.* ]]; then
  docker stop -t 60 qdrant && QDRANT_TAG=v1.19.2-unprivileged docker compose -f docker/compose.storage.yml up -d qdrant
else
  echo "STOP: Qdrant is $now"
fi
sleep 30
docker inspect qdrant --format '{{.Config.Image}} {{.State.Health.Status}}'
curl -s localhost:6333/; echo; curl -s localhost:6333/collections; echo
docker logs qdrant 2>&1 | grep -iE 'error|panic' | tail -5
```

Expect: 1.19.2, `healthy`, the same four collections. **Only then:**

```bash
docker stop -t 60 qdrant && docker compose -f docker/compose.storage.yml up -d qdrant
sleep 30
curl -s localhost:6333/; echo; curl -s localhost:6333/collections; echo
```

Expect: 1.20.2, same collections.

Rollback, to the version you recorded. `restore` must be defined in the current
shell: paste its definition from [Rollback](#rollback), step 2, first (again in
every new shell). The commands are chained, so Qdrant starts only if the restore
worked. If a step fails, **do not `docker start qdrant`**: the old container runs the newer
version, which may upgrade the restored data one-way, or find the volume incomplete if the
restore failed halfway. Fix the error, then repeat the step that failed: the whole block if
it was the restore, only from `QDRANT_TAG=` on if it was the `up -d`.

```bash
docker stop -t 60 qdrant && restore qdrant \
  && QDRANT_TAG="v$(cat "$BK/qdrant-version")-unprivileged" \
     docker compose -f docker/compose.storage.yml up -d qdrant
```

## 13. OpenHands `[SECRETS]` `[DATA]`

How the model is set depends on the checkout. See which you have:

```bash
grep -q 'OPENHANDS_LLM_MODEL' docker/compose.codegen.yml && echo "use 13a" || echo "use 13b"
```

`main` since #383 reads it from `docker/.env` (13a). The pinned target `5ab203c` is
older and ignores those keys, so it still needs an override file (13b). Use 13a also
after any later update of a host that was set up with 13b.

### 13a. Settings in `docker/.env`

**Compare** the old override with what `docker/.env` already has. `$BK` holds the
values step 2c read from the running container; a host that ran 13b also has
`docker/openhands.local-override.yml`:

```bash
for f in "$BK/openhands.local-override.yml" docker/openhands.local-override.yml; do
  [ -f "$f" ] && { echo "== $f"; grep 'LLM_' "$f" | grep -v 'API_KEY'; }
done
grep '^OPENHANDS_' docker/.env
```

**Move** the values you want to keep into `docker/.env`. Edit the file in place or
append to it, as in step 4; the last line for a key wins.

| In the override | Key in `docker/.env` | If unset |
|---|---|---|
| `LLM_MODEL` | `OPENHANDS_LLM_MODEL` (keep the `openai/` prefix) | `openai/kovati-chat` |
| `LLM_BASE_URL` | `OPENHANDS_LLM_BASE_URL` | `http://loadout-manager:8801/v1` |
| `LLM_MAX_INPUT_TOKENS` | `OPENHANDS_LLM_MAX_INPUT_TOKENS` | `229376` |
| `LLM_MAX_OUTPUT_TOKENS` | `OPENHANDS_LLM_MAX_OUTPUT_TOKENS` | `32768` |
| `LLM_NATIVE_TOOL_CALLING` | `OPENHANDS_LLM_NATIVE_TOOL_CALLING` | OpenHands decides from the model name |

- The stable address (`loadout-manager:8801`, see
  [stable-llm-endpoint.md](stable-llm-endpoint.md)) also takes a served model name, so
  for a model of the active loadout `OPENHANDS_LLM_MODEL=openai/<served name>` is
  enough. Leave the base URL unset then. With D2 drop, set neither.
- Input plus output tokens must fit the model's window.
- For the coder model, set `OPENHANDS_LLM_NATIVE_TOOL_CALLING=true`.
- `LLM_TIMEOUT` and `LLM_API_KEY` have no `OPENHANDS_*` key. The compose file sets the
  timeout, and takes the API key from `LLM_PROXY_API_KEY` when the endpoint requires
  one.

**Stop using the override:** pass only `compose.codegen.yml` from now on. Keep the
file as a backup. `$BK` is deleted in the end, so keep a copy in the checkout,
outside git:

```bash
[ ! -f "$BK/openhands.local-override.yml" ] \
  || cp -n "$BK/openhands.local-override.yml" docker/openhands.local-override.yml
grep -qx 'docker/openhands.local-override.yml' .git/info/exclude \
  || echo 'docker/openhands.local-override.yml' >> .git/info/exclude

docker compose -f docker/compose.codegen.yml up -d openhands
bash scripts/deploy-phase11.sh   # writes model and base URL into OpenHands' saved settings
```

OpenHands' saved settings win over the environment for the model and base URL, and
`deploy-phase11.sh` overwrites them, including a choice made on its Settings page.

- If the script cannot read `GET /api/settings` after its wait, it skips the sync
  with a warning (older versions: without a message). If the `settings.json` check
  below shows old values, run `bash scripts/deploy-phase11.sh` again.
- With `openhands` in `DISABLED_SERVICES`, the script does not start OpenHands and
  skips the sync entirely.

`[SECRETS]` When `LLM_PROXY_API_KEY` is set, also enter that key once in OpenHands
under **Settings > LLM > API key**. `deploy-phase11.sh` syncs only the model and base
URL and keeps the stored key, so without this, agent tasks get `401` although the
`curl` check below passes (it uses the container's environment).

**Verify:**

```bash
docker exec openhands printenv LLM_BASE_URL LLM_MODEL LLM_NATIVE_TOOL_CALLING
sudo grep -oE '"llm_(model|base_url)": *"[^"]*"' /data/openhands/state/settings.json
docker port openhands
docker exec openhands sh -c 'printf "header = \"Authorization: Bearer %s\"\n" "$LLM_API_KEY" \
  | curl -sS -m 10 -K - "$LLM_BASE_URL/models"'; echo
```

Expect: your values (or the defaults) in both the container and the saved settings,
port `127.0.0.1:3003` only, and a model list that includes the name after `openai/`.

### 13b. Override file (checkout without `OPENHANDS_LLM_*`)

With the override (D2 keep). Compose loads no override file when `-f` is given, so
pass both files. The name must not match `compose.*.yml`.

```bash
cp "$BK/openhands.local-override.yml" docker/openhands.local-override.yml
grep -qx 'docker/openhands.local-override.yml' .git/info/exclude \
  || echo 'docker/openhands.local-override.yml' >> .git/info/exclude
cat docker/openhands.local-override.yml
```

Check the values point at the coder model. Add
`      - LLM_NATIVE_TOOL_CALLING=true` if it is not listed: `5ab203c` does not set it
([#383](https://github.com/kovati-project/beta-forge-workstation/issues/383)).

```bash
docker compose -f docker/compose.codegen.yml -f docker/openhands.local-override.yml up -d openhands
docker exec openhands printenv LLM_BASE_URL LLM_MODEL LLM_NATIVE_TOOL_CALLING
sudo grep -oE '"llm_(model|base_url)": *"[^"]*"' /data/openhands/state/settings.json
docker port openhands
```

Expect: your coder values, and port `127.0.0.1:3003` only.

Without the override (D2 drop), run
`docker compose -f docker/compose.codegen.yml up -d openhands` and set the model in
the UI. It has no model to talk to unless `vllm-4gpu` is running.

**With the override, re-run the two-file command** after any `update.sh`,
`start-all.sh`, service boot or OpenHands start from the Loadout UI: each passes only
`compose.codegen.yml`. Do not run `scripts/deploy-phase11.sh`, which rewrites the saved model settings.

### After 13a or 13b

In the UI (`https://openhands.ai.local`), check the model under Settings and run a
small task; then `docker ps --filter name=openhands-runtime- --format '{{.Ports}}'`
shows `172.17.0.1` addresses only.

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
The checkout this runbook uses has no stable LLM address yet. After a later
update that includes #410, re-point this provider to `http://loadout-manager:8801/v1`,
model `kovati-chat`, which follows the active loadout
([stable-llm-endpoint.md](stable-llm-endpoint.md), CHANGELOG upgrade notes for #290).

**Langfuse.**

```bash
docker compose -f docker/compose.storage.yml up -d --no-deps langfuse
```

Open `https://langfuse.ai.local` and create or check the admin account right away.
Sign-up is disabled by default (#474); to create the first account see
[caddy-subpaths.md](caddy-subpaths.md#langfuse-accounts).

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
  nothing, open `https://ai.local/n8n/`: a setup form means there is no owner, so
  create it now. Sign in and open your workflows.
- **Open WebUI:** `curl -s http://localhost:3000/api/config` should not contain
  `"onboarding":true`. Sign in with your account. `WEBUI_ADMIN_PASSWORD` applies
  only if there was no user when it first started (then the login is
  `admin@kovati.local`; change the password under Settings > Account). Check
  **Admin Settings > Connections** lists the vLLM endpoints you expect.
- **Grafana:** sign in at `https://ai.local/grafana/`; confirm the password is not
  a default.

### 15b. Retire the shared MCP token `[SECRETS]`

Only if you run MCP, and not necessarily today. Until this is done the shared
`MCP_AUTH_TOKEN` still opens all four servers. Setting it early cuts off every
client that still uses that token
([mcp-client-access.md](mcp-client-access.md), 0.3.0 upgrade notes, #215).

1. In Open WebUI, paste the current `configs/open-webui/mcp-pipe.py` over the
   installed pipe, and under **Admin Settings > External Tools** put each server's
   own token in its connection. Give every other client its server's token.
2. Each server warns only the first time it sees a client since it started, and its
   log still holds the warnings from before the move. Restart the servers, noting
   the time (leave out `mcp-code-exec` if you do not run it):

   ```bash
   since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
   docker restart mcp-filesystem mcp-browser mcp-fetch mcp-code-exec
   ```

   Now use **every** server from **every** client once. Then, in the same shell,
   look for shared-token warnings since the restart:

   ```bash
   for s in mcp-filesystem mcp-browser mcp-code-exec mcp-fetch; do
     echo "== $s"; docker logs --since "$since" "$s" 2>&1 | grep "shared MCP_AUTH_TOKEN"
   done
   ```

   A client you did not exercise does not show up, so no output proves nothing about
   it.

3. Only when no client shows up:

   ```bash
   printf '\nMCP_ACCEPT_LEGACY_TOKEN=0\n' >> docker/.env
   docker compose -f docker/compose.agentic.yml up -d mcp-filesystem mcp-browser mcp-fetch
   # only if you run code execution:
   docker compose -f docker/compose.agentic.yml --profile code-exec up -d mcp-code-exec
   ```

Rollback: set the line to `1` and recreate the same servers.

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

The models load for minutes after `switching` turns false: repeat the `for` line until it
settles, `000` just means not ready yet.

Expect: the same profile, `last_error` null or absent, and in the end `200` on 8003 to 8005 and on
9099 (whisper, which shares GPU 2; if only it fails, the models still serve).

## 17. Turn on API authentication `[SECRETS]`

With it off, anyone who reaches `:8800` controls the host. Do step 11's sign-in
check first. Full notes: [security-api-access.md](../security-api-access.md).

```bash
docker exec loadout-manager curl -sX POST 'http://127.0.0.1:8800/api/keys/bootstrap?name=admin'; echo
```

The key is shown **once**; store it in your password manager. A `409` means an
admin key already exists (use it, or create another on the API Keys page), that
the name `admin` is taken, or that the key file cannot be read; the message says
which. Then:

```bash
read -rsp 'API key: ' K; echo
addenv() { [ -z "$(tail -c1 docker/.env)" ] || echo >> docker/.env; printf '%s=%s\n' "$1" "$2" >> docker/.env; }
addenv LOADOUT_API_KEY "$K"
addenv LOADOUT_REQUIRE_AUTH true
# only if you switched off KOVATI_OS_MODE=appliance in step 0, uncomment:
# addenv KOVATI_OS_MODE appliance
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
Check on the host that `http://localhost:9091/targets` is unchanged: vLLM services that are
not in the active loadout are always down there.

Rollback: `sudo ufw disable`, then `sudo iptables -F DOCKER-USER`.

## 19. Timers, boot, optional extras

Refresh the backup timer for the new script, which also restarts it:

```bash
sudo bash /home/kasemo/share/src/beta-workstation/scripts/install-backup-timer.sh
```

**Leave `ai-workstation.service` disabled.** Containers already restart by
themselves (`restart: unless-stopped`). The unit runs `start-all.sh`, which also
starts services you may not want and, on `5ab203c`, drops the OpenHands override
(13b)
([#385](https://github.com/kovati-project/beta-forge-workstation/issues/385),
[#383](https://github.com/kovati-project/beta-forge-workstation/issues/383)), and
stopping it takes every stack down.

Optional:

- Health check timer: `sudo bash .../scripts/setup-systemd-service.sh` (writes the
  units without enabling the boot one), then
  `sudo systemctl enable --now ai-workstation-healthcheck.timer`.
- GPU persistence: `bash scripts/enable-gpu-persistence.sh` (dry run), then
  `sudo bash scripts/enable-gpu-persistence.sh --apply`, reboot later.
- `[DATA]` InvokeAI boards from the old volume, **before** InvokeAI first starts.
  It refuses if the new volume already exists, because that may hold a live
  database:

  ```bash
  if docker volume inspect ai-studio_invokeai-db >/dev/null 2>&1; then
    echo "STOP: ai-studio_invokeai-db already exists; nothing copied"
  elif docker volume inspect docker_invokeai-db >/dev/null; then
    docker volume create --label com.docker.compose.project=ai-studio \
      --label com.docker.compose.volume=invokeai-db ai-studio_invokeai-db
    docker run --rm -v docker_invokeai-db:/from:ro -v ai-studio_invokeai-db:/to alpine cp -a /from/. /to/
  fi
  ```

  On `STOP`, compare the two databases before doing anything by hand.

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
  you use the override (13b);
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

Restore only what broke. Before step 9, use
[the abort block](#if-you-stop-between-steps-3-and-9) instead. A full return to the
old state:

1. `git checkout feat/huihui-fp8-loadout`, then `cp "$BK/docker.env" docker/.env`,
   `sudo cp "$BK/searxng-settings.yml" configs/searxng/settings.yml` and, if step 9
   ran, `sudo cp "$BK/Caddyfile.live" /data/caddy/Caddyfile`.
2. `[DATA]` `[IRREVERSIBLE]` Restore migrated data. **Stop the container first.**
   This **erases** the target and unpacks the step 2c archive into it:

   ```bash
   restore() {  # restore <archive name>; the target comes from $BK/targets.txt
     local name=$1 target
     [ "$name" != minio ] || { echo "STOP: minio is restored without erasing, see below"; return 1; }
     target=$(awk -v n="$name" '$1==n {t=$2} END {print t}' "$BK/targets.txt")
     [ -n "$target" ] || { echo "STOP: no target recorded for $name"; return 1; }
     case $target in
       /*) sudo test -d "$target" || { echo "STOP: $target does not exist"; return 1; } ;;
       *)  docker volume inspect "$target" >/dev/null || return 1 ;;   # never let a typo create a volume
     esac
     echo "restoring $name.tar.gz into $target"
     docker run --rm -v "$target":/t -v "$BK":/b:ro alpine \
       sh -c "tar tzf /b/$name.tar.gz >/dev/null && find /t -mindepth 1 -delete && tar xzf /b/$name.tar.gz -C /t"
   }
   ```

   | `restore` name | Target (expected; `targets.txt` is what was archived) | Stop first |
   |---|---|---|
   | `n8n` | `/data/n8n` | `n8n` |
   | `n8n-files` | `/data/n8n-files` | `n8n` |
   | `caddy` | `/data/caddy` | `caddy` |
   | `openhands-state` | `/data/openhands/state` | `openhands` |
   | `loadout-manager` | `/data/loadout-manager` | `loadout-manager` |
   | `dify-db` | volume `ai-agentic_dify-db-data` | `dify-api`, `dify-worker`, `dify-db` |
   | `qdrant` | volume `ai-storage_qdrant-data` | `qdrant` |
   | `open-webui` | volume `ai-webui_open-webui-data` | `open-webui` |
   | `grafana` | volume `ai-monitoring_grafana-data` | `grafana` |
   | `invokeai-db` | volume `docker_invokeai-db` | `invokeai` |
   | `invokeai-db-target` | volume `ai-studio_invokeai-db`, only if it existed | `invokeai` |
   | `<label-studio volume>` | the volume of the same name | `label-studio` |

   MinIO's archive leaves out `backups` and `models`, so unpack it **over** the
   directory: `docker stop minio; docker run --rm -v /data/minio:/t -v "$BK":/b:ro alpine tar xzf /b/minio.tar.gz -C /t`.

   Prometheus is only in the step 2b run (`prometheus.tar.gz` in the directory named
   in `$BK/run2b-dir`, deleted by the backup retention after 30 days):

   ```bash
   RUN2B=$(cat "$BK/run2b-dir")
   sudo test -s "$RUN2B/prometheus.tar.gz" && docker volume inspect ai-monitoring_prometheus-data >/dev/null \
     && docker stop prometheus && docker run --rm -v ai-monitoring_prometheus-data:/t -v "$RUN2B":/b:ro alpine \
       sh -c 'tar tzf /b/prometheus.tar.gz >/dev/null && find /t -mindepth 1 -delete && tar xzf /b/prometheus.tar.gz -C /t'
   ```

   The two Postgres servers are restored from dumps: see
   [Restore a database](#restore-a-database).
3. The old Caddy, MinIO and Qdrant ran as root without permission to override file
   ownership. Stop the new containers, then give the files back:

   ```bash
   docker stop caddy minio qdrant
   sudo chown -R root:root /data/minio /data/caddy/certs /var/log/caddy
   docker volume inspect ai-caddy_caddy-config >/dev/null \
     && docker run --rm -v ai-caddy_caddy-config:/t alpine chown -R 0:0 /t
   docker volume inspect ai-storage_qdrant-data >/dev/null \
     && docker run --rm -v ai-storage_qdrant-data:/t alpine chown -R 0:0 /t
   ```

   If step 12 upgraded Qdrant, run `restore qdrant` as well: the old version cannot
   be expected to read 1.20 data.
4. Old images:
   `docker tag loadout-manager:pre-catchup loadout-manager:latest` and
   `docker tag kovati/minio:pre-catchup kovati/minio:RELEASE.2025-10-15T17-29-55Z`,
   and `tar xzf "$BK/ui-static.tar.gz" -C loadout-manager`. Floating tags the old
   files use (`:main`, `:latest`) were not moved by this runbook;
   `$BK/inspect.json` records every old image ID.
5. `docker stop caddy loadout-manager && docker rm caddy loadout-manager && docker network rm ai-loadout`,
   then per stack `docker compose -f docker/compose.<stack>.yml up -d --no-build <services>`,
   naming the services in `$BK/containers.txt`. Do not restart vLLM unless it is
   the broken part. Then run the `docker exec loadout-manager` command from
   [the abort block](#if-you-stop-between-steps-3-and-9). OpenHands came from the
   other checkout: bring it back with the command there.
6. `sudo systemctl start ai-workstation-backup.timer`.

### Restore a database

`[DATA]` `[IRREVERSIBLE]` These bring back the data as of step 2b; later writes are
lost. Each block stops at the first failure, before anything is removed if the dump
is bad. Redefine `counts` from step 2c first. If the server never becomes ready,
press Ctrl-C and read `docker logs <container>`.

**Shared Postgres** (Langfuse and the other app databases). The old volume is
archived first. On a second attempt the block stops because that archive exists:
move it to another name (it is the only copy of the data from before the first
attempt), do not delete it. A fresh volume runs `init.sql`, which the database user must be able
to read, hence the `chmod`:

```bash
(
  set -euo pipefail
  dump="$BK/run2b/postgres-dump.sql.gz"
  gunzip -c "$dump" | tail -n 10 | grep -c 'database cluster dump complete' >/dev/null
  test -f configs/postgres/init.sql
  docker volume inspect ai-storage_postgres-data >/dev/null
  test ! -e "$BK/postgres-before-restore.tar.gz"   # never overwrite an earlier copy
  docker stop langfuse 2>/dev/null || true
  docker stop -t 60 postgres
  docker run --rm -v ai-storage_postgres-data:/s:ro -v "$BK":/b alpine tar czf /b/postgres-before-restore.tar.gz -C /s .
  docker rm postgres
  docker volume rm ai-storage_postgres-data
  mode=$(stat -c %a configs/postgres/init.sql); chmod 644 configs/postgres/init.sql
  docker compose -f docker/compose.storage.yml up -d --no-deps postgres
  until docker exec postgres pg_isready -h 127.0.0.1 -U admin -d postgres; do sleep 3; done
  chmod "$mode" configs/postgres/init.sql
  gunzip -c "$dump" | docker exec -i postgres psql -U admin -d postgres > "$BK/postgres-restore.log" 2>&1
)
grep ERROR "$BK/postgres-restore.log" | grep -v 'already exists'
counts postgres admin | diff - "$BK/postgres-counts.txt"
```

**Authentik Postgres.** The old data directory is renamed, not deleted:

```bash
(
  set -euo pipefail
  dump="$BK/run2b/authentik-db-dump.sql.gz"
  gunzip -c "$dump" | tail -n 10 | grep -c 'database cluster dump complete' >/dev/null
  sudo test ! -e /data/authentik/postgres.before-restore
  docker stop -t 60 authentik authentik-worker authentik-postgres
  docker rm authentik-postgres
  sudo mv /data/authentik/postgres /data/authentik/postgres.before-restore
  sudo install -d -m 700 /data/authentik/postgres
  docker compose -f docker/compose.auth.yml up -d --no-deps postgres
  until docker exec authentik-postgres pg_isready -h 127.0.0.1 -U authentik -d authentik; do sleep 3; done
  gunzip -c "$dump" | docker exec -i authentik-postgres psql -U authentik -d postgres > "$BK/authentik-restore.log" 2>&1
  docker compose -f docker/compose.auth.yml up -d --no-deps redis authentik authentik-worker
)
grep ERROR "$BK/authentik-restore.log" | grep -v 'already exists'
counts authentik-postgres authentik | diff - "$BK/authentik-counts.txt"
```

Expect for both: `grep` and `diff` print nothing. "already exists" errors are
normal, because the new server creates the first role and database itself. Then sign
in again (`https://ai.local/loadout/`, or Authentik on `:9080` after a full
rollback).

Afterwards start the apps you stopped (`docker start langfuse`, if you run it).

**Dify's database** is restored like any volume (`restore dify-db`, then start
`dify-db`). `$BK/dify-db.sql` is a second copy.

## Known issues to fix in code

| Issue | Effect here |
|-------|-------------|
| [#381](https://github.com/kovati-project/beta-forge-workstation/issues/381) | `backup.sh` fails on `label-studio` when only stale volumes exist |
| [#382](https://github.com/kovati-project/beta-forge-workstation/issues/382) | `backup.sh` does not archive `invokeai-db`, `comfyui-custom-nodes` or `alertmanager-data` |
| [#383](https://github.com/kovati-project/beta-forge-workstation/issues/383) | on `5ab203c` a local OpenHands model choice is silently reverted and native tool calling is not set; later `main` has `OPENHANDS_LLM_*` (step 13a) |
| [#384](https://github.com/kovati-project/beta-forge-workstation/issues/384) | `update.sh` cannot be pinned to a commit |
| [#385](https://github.com/kovati-project/beta-forge-workstation/issues/385) | `start-all.sh` and `healthcheck.sh` assume optional services are wanted |
| [#386](https://github.com/kovati-project/beta-forge-workstation/issues/386) | docs still name `.102`; a trusted-proxies log check prints nothing with authentication off |
