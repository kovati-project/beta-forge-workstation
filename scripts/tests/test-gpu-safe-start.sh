#!/usr/bin/env bash
# Test harness for #123: update.sh, start-all.sh and deploy-phase03.sh must
# never start a GPU service on top of the running loadout. Also covers the #134
# follow-ups in those scripts and deploy-phase07.sh: kohya is only removed when
# stopped, n8n's key file is never deleted, phase 03 fails when a model never
# loads, and phase 07 does not start jupyterlab (GPU0) over a loadout. And #174:
# start-all.sh and update.sh make sure docker/.env has MCP_AUTH_TOKEN before they
# recreate the MCP servers (the real init-secrets.sh runs, in the temp repo only).
#
# Runs copies of the real scripts (and the real docker/compose.*.yml files)
# inside a temporary repo, against stub `docker`, `curl`, `git` and `sleep` on
# PATH. Nothing touches a Docker daemon, the loadout-manager or /data. What it
# can NOT prove: how the real docker CLI behaves (that a profiled service named
# on `up` is enabled, that `config --services` lists what the stub lists), or the
# real loadout-manager's answers. The first is checked separately by
# `docker compose config` and loadout-manager/tests/test_gpu_compose_gating.py.
#
# Usage: bash scripts/tests/test-gpu-safe-start.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL_ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}

# ── a throwaway repo with copies of the real scripts and compose files ────────
REPO="$WORK/repo"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$WORK/data/models/vllm/qwen3.8-27b-fp8"
cp "$REAL_ROOT"/scripts/update.sh "$REAL_ROOT"/scripts/start-all.sh "$REAL_ROOT"/scripts/deploy-phase07.sh "$REAL_ROOT"/scripts/deploy-phase05.sh "$REPO/scripts/"
# deploy-phase05 uses an existing SearXNG settings file as is (no template here).
mkdir -p "$REPO/configs/searxng"
echo "server: {}" > "$REPO/configs/searxng/settings.yml"
# The real init-secrets.sh, run only as `--ensure-mcp-token` against the temp
# repo's docker/.env (REPO_ROOT comes from its own location, so it cannot reach
# the host's secrets).
cp "$REAL_ROOT"/scripts/init-secrets.sh "$REPO/scripts/"
cp "$REAL_ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
# lib/databases.sh looks under /data for Authentik's database.
sed "s#/data/#$WORK/data/#g" "$REAL_ROOT/scripts/lib/databases.sh" > "$REPO/scripts/lib/databases.sh"
mkdir -p "$REPO/loadout-manager"
cp "$REAL_ROOT"/loadout-manager/profiles.yaml "$REPO/loadout-manager/"
cp "$REAL_ROOT"/docker/compose.*.yml "$REPO/docker/"
# deploy-phase03 writes under /data; point the copy at the temp dir.
sed "s#/data/#$WORK/data/#g" "$REAL_ROOT/scripts/deploy-phase03.sh" > "$REPO/scripts/deploy-phase03.sh"
# deploy-phase04 too (#406).
sed "s#/data/#$WORK/data/#g" "$REAL_ROOT/scripts/deploy-phase04.sh" > "$REPO/scripts/deploy-phase04.sh"
mkdir -p "$WORK/data/models/comfyui/checkpoints" "$WORK/data/outputs/comfyui"
# a complete model: phase 03 looks for the weights that the index names, and these files
for f in config.json tokenizer.json tokenizer_config.json chat_template.jinja preprocessor_config.json \
    video_preprocessor_config.json layers-0.safetensors; do
    echo '{}' > "$WORK/data/models/vllm/qwen3.8-27b-fp8/$f"
done
echo '{"weight_map": {"a": "layers-0.safetensors"}}' > "$WORK/data/models/vllm/qwen3.8-27b-fp8/model.safetensors.index.json"
mkdir -p "$WORK/data/models/hf-cache"
ln -s qwen3.8-27b-fp8 "$WORK/data/models/vllm/large"
for s in setup-storage.sh healthcheck.sh; do
    printf '#!/usr/bin/env bash\nexit 0\n' > "$REPO/scripts/$s"
done
# setup-storage-phase07.sh (sudo chown/chmod -R over /data) is deploy-time only
# (#279): the stub records every run, so start-all.sh can be shown not to call it.
printf '#!/usr/bin/env bash\necho ran >> "$STUB_STORAGE_SETUP_LOG"\n' > "$REPO/scripts/setup-storage-phase07.sh"
# start-all.sh checks (never creates) these under STORAGE_ROOT; all present by default.
STORAGE_DIRS="datasets checkpoints unsloth/workspace unsloth/studio notebooks audio n8n n8n-files
    models/vllm models/hf-cache models/whisper models/piper models/comfyui models/invokeai
    outputs/comfyui outputs/invokeai outputs/upscaled outputs/rembg"
for d in $STORAGE_DIRS; do mkdir -p "$WORK/data/$d"; done
cat > "$REPO/scripts/deploy-ui.sh" <<'EOF'
#!/usr/bin/env bash
echo "deploy-ui.sh" >> "$STUB_DOCKER_LOG"
[ -z "${STUB_LOCK_PROBE:-}" ] || ! ls -l /proc/$$/fd 2>/dev/null | grep -q '\.running\.lock' || echo "$0 $1" >> "$STUB_LOCK_PROBE"
[ -z "${STUB_FAIL_UI:-}" ]
EOF

# Every script now ensures MCP_AUTH_TOKEN first (#174): the default temp
# docker/.env already has one, so only the tests that care change it. It also has
# what start-all.sh asks of a host whose databases are there.
MCP_TOKEN_DEFAULT="tok-default-not-a-real-secret"
DB_KEYS="POSTGRES_ADMIN_PASSWORD LANGFUSE_DB_PASSWORD AUTHENTIK_PG_PASSWORD
    AUTHENTIK_SECRET_KEY DIFY_DB_PASSWORD"
# db_env [key to leave out ...]: one line per database setting
db_env() {
    local k
    for k in $DB_KEYS; do
        [[ " $* " == *" $k "* ]] || printf '%s=fake-db-value\n' "$k"
    done
}
seed_env() { { printf 'MCP_AUTH_TOKEN=%s\n' "$MCP_TOKEN_DEFAULT"; db_env; } > "$REPO/docker/.env"; }
seed_env

# ── stubs ─────────────────────────────────────────────────────────────────────
STUB="$WORK/bin"
mkdir -p "$STUB"

# docker stub. Knobs (env):
#   STUB_CONTAINERS="a b"   containers that exist (`docker ps -a`). `inspect` knows
#                           these, STUB_RUNNING and what a compose `up` of this run
#                           named (STUB_UPPED); any other is "No such object"
#   STUB_RUNNING="a b"      containers that are running (`docker ps`)
#   STUB_RUNNING_HASH / STUB_WANT_HASH  compose config-hash label of the running
#                           container / `config --hash` answer (default both h1)
#   STUB_NO_LABEL=1         containers carry no compose config-hash label
#   STUB_LATEST_IMAGE=      (set but empty) the pulled image cannot be inspected
#   STUB_KOHYA_IMAGE=ref    image reported for the kohya container
#   STUB_QDRANT_REF=ref     image reference the qdrant container was created with
#                           (default: the one `config <service>` answers)
#   STUB_START_FAIL=name    `docker start name` exits 1
#   STUB_UNHEALTHY="a b"    containers whose healthcheck reports unhealthy
#   STUB_NO_HEALTHCHECK="a" containers without a healthcheck, running steadily
#   STUB_CRASHLOOP="a b"    no healthcheck, restarted between any two looks
#   STUB_NO_INSPECT="a b"   `docker inspect` of them fails (the health probe only)
#   STUB_FAIL="verb:file"   `docker compose` verb on that compose file exits 1
#                           (verb is up, pull, build or config)
#   STUB_KILL="verb:file"   the same call kills the script that made it (SIGKILL)
#   STUB_FAIL_UP_SVC=name   `docker compose up` naming that service exits 1
#   STUB_HANG_UP_SVC=name   `docker compose up` naming that service takes 60 s, as
#                           while it waits for a health condition; the pid of
#                           what it waits on goes to $WORK/hang.pid
#   STUB_FULL_ON_UP=path    an `up` turns that path into /dev/full (disk full from
#                           then on for whatever is written there)
#   STUB_DOCKER_VERSION=v   what `docker version` answers (default 29.1.3)
#   STUB_DOCKER_VERSION_FAILS=n  `docker version` fails the first n times
#   STUB_VOLUMES="a b"      volumes that exist (`docker volume ls`)
#   STUB_LIST_FAIL="ps volume"  `docker ps` / `docker volume ls` fail
#   STUB_LOGIN_FAIL=1       `docker login` fails (expired PAT, ghcr down; #405)
#   STUB_LOGIN_KILL=1       `docker login` kills the script that ran it (SIGKILL:
#                           a run cut short, as by a power loss or Ctrl-C; #405)
#   STUB_DOCKER_LOG=file    every call appended as "docker <args>"
#   STUB_TOKEN_LOG=file     per compose up/pull: "token:<0|1>|<file>|<verb>", 1 when
#                           STUB_ENV_FILE had MCP_AUTH_TOKEN at that moment
cat > "$STUB/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_DOCKER_LOG"
[ -z "${STUB_LOCK_PROBE:-}" ] || ! ls -l /proc/$$/fd 2>/dev/null | grep -q '\.running\.lock' || echo "$0 $1" >> "$STUB_LOCK_PROBE"
case "$1" in
  info) exit 0 ;;
  # STUB_DOCKER_VERSION: the server's version (set but empty: it cannot be read)
  version)
    # STUB_DOCKER_VERSION_FAILS=n: the first n asks of this run are not answered
    [ "$(grep -c '^docker version' "$STUB_DOCKER_LOG")" -gt "${STUB_DOCKER_VERSION_FAILS:-0}" ] || exit 1
    echo "${STUB_DOCKER_VERSION-29.1.3}" ;;
  login)
    [ -n "${STUB_LOGIN_KILL:-}" ] && kill -9 "$PPID"
    [ -n "${STUB_LOGIN_FAIL:-}" ] && { echo "stub: login failed: unauthorized" >&2; exit 1; }
    exit 0 ;;
  rm) exit 0 ;;
  start) [ " ${STUB_START_FAIL:-} " = " $2 " ] && exit 1; exit 0 ;;
  volume)
    [[ " ${STUB_LIST_FAIL:-} " != *" volume "* ]] || exit 1
    for v in ${STUB_VOLUMES:-}; do echo "$v"; done ;;
  ps)
    [[ " ${STUB_LIST_FAIL:-} " != *" ps "* ]] || exit 1
    if [[ " $* " == *" -a "* ]]; then for c in ${STUB_CONTAINERS:-}; do echo "$c"; done
    else for c in ${STUB_RUNNING:-}; do echo "$c"; done; fi ;;
  inspect)
    # the container name is the argument that is not --format or its value
    allargs="$*"; shift; name=""
    while [ $# -gt 0 ]; do case "$1" in --format) shift 2 ;; *) name=$1; shift ;; esac; done
    # only a container that was there before, or that an `up` of this run made
    case " ${STUB_CONTAINERS:-} ${STUB_RUNNING:-} " in
      *" $name "*) ;;
      *) grep -qx -- "$name" "$STUB_UPPED" || { echo "Error: No such object: $name" >&2; exit 1; } ;;
    esac
    # The health probe of lib/databases.sh.
    if [[ "$allargs" == *State.Restarting* ]]; then
      listed() { [[ " $1 " == *" $name "* ]]; }
      if listed "${STUB_NO_INSPECT:-}"; then echo "Error: No such object: $name" >&2; exit 1
      elif listed "${STUB_UNHEALTHY:-}"; then echo "unhealthy true false t0"
      elif listed "${STUB_CRASHLOOP:-}"; then echo "none true false t$(grep -c '^docker inspect' "$STUB_DOCKER_LOG")"
      elif listed "${STUB_NO_HEALTHCHECK:-}"; then echo "none true false t0"
      else echo "healthy true false t0"; fi
      exit 0
    fi
    [ -n "${STUB_NO_LABEL:-}" ] && [[ "$allargs" == *config-hash* ]] && exit 0
    case "$allargs" in
      *'{{.Image}}'*) echo sha256:old ;;
      *State.Health*) if [[ " ${STUB_UNHEALTHY:-} " == *" $name "* ]]; then echo unhealthy; else echo healthy; fi ;;
      *config-hash*) echo "${STUB_RUNNING_HASH:-h1}" ;;
      *Labels*) echo ai-inference ;;
      *Config.Image*)
        case "$name" in
          kohya) echo "${STUB_KOHYA_IMAGE:-ghcr.io/bmaltais/kohya-ss-gui:v26}" ;;
          langfuse) echo langfuse/langfuse:2 ;;
          n8n) echo n8nio/n8n ;;
          # the database containers run the reference `config <service>` answers
          postgres|authentik-postgres) echo img-postgres ;;
          qdrant) echo "${STUB_QDRANT_REF:-img-qdrant}" ;;
          dify-db) echo img-dify-db ;;
          *) echo stub ;;
        esac ;;
    esac ;;
  compose)
    shift
    file=""
    while [ $# -gt 0 ]; do
      case "$1" in
        -f) file=$2; shift 2 ;;
        --profile|--project-directory|--env-file|--ansi) shift 2 ;;
        *) break ;;
      esac
    done
    verb=$1; shift
    base=$(basename "$file")
    echo "compose|$base|$verb|$*" >> "$STUB_COMPOSE_LOG"
    # Did docker/.env hold a non-empty MCP_AUTH_TOKEN when this stack was touched?
    if [ "$verb" = up ] || [ "$verb" = pull ]; then
      if grep -Eq '^MCP_AUTH_TOKEN=.+' "$STUB_ENV_FILE" 2>/dev/null; then t=1; else t=0; fi
      echo "token:$t|$base|$verb" >> "$STUB_TOKEN_LOG"
    fi
    [ "${STUB_KILL:-}" = "$verb:$base" ] && { kill -9 "$PPID"; exit 1; }
    [ "$verb" = up ] && [ -n "${STUB_FULL_ON_UP:-}" ] && ln -sfn /dev/full "$STUB_FULL_ON_UP"
    if [ "${STUB_FAIL:-}" = "$verb:$base" ]; then
      echo "stub: compose $verb failed for $base" >&2; exit 1
    fi
    if [ "$verb" = up ] && [ -n "${STUB_FAIL_UP_SVC:-}" ] && [[ " $* " == *" $STUB_FAIL_UP_SVC "* ]]; then
      echo "stub: compose up failed for $STUB_FAIL_UP_SVC" >&2; exit 1
    fi
    if [ "$verb" = up ] && [ -n "${STUB_HANG_UP_SVC:-}" ] && [[ " $* " == *" $STUB_HANG_UP_SVC "* ]]; then
      command -p sleep 60 & echo $! > "$WORK/hang.pid"; wait    # the real sleep
    fi
    # the containers an `up` made, under the name the file gives the service
    if [ "$verb" = up ]; then
      for a in "$@"; do
        case "$a" in -*) continue ;; esac
        c=$(awk -v s="$a" '/^  [^ #]/{f=($1==s":")} f && /^    container_name:/{print $2; exit}' "$file")
        echo "${c:-$a}" >> "$STUB_UPPED"
      done
    fi
    if [ "$verb" = config ] && [ -n "${1:-}" ] && [ "${1#-}" = "$1" ]; then
      # like compose: the service and what it depends on, here an init container after it
      printf 'services:\n  %s:\n    image: img-%s\n  %s-init-permissions:\n    image: img-of-init\nnetworks:\n  default:\n    name: x\n' "$1" "$1" "$1"
    elif [ "$verb" = config ] && [ "${1:-}" = --images ]; then
      echo "img-$2"; echo img-of-init    # compose lists the dependencies' images too
    elif [ "$verb" = config ] && [ "${1:-}" = --hash ]; then
      echo "$2 ${STUB_WANT_HASH:-h1}"
    elif [ "$verb" = config ]; then
      awk '/^services:/{s=1;next} /^[a-z]/{s=0} s && /^  [A-Za-z0-9_-]+:[[:space:]]*$/{gsub(/[: ]/,"");print}' "$file"
    fi ;;
  image) echo "${STUB_LATEST_IMAGE-sha256:old}" ;;
  *) exit 0 ;;
esac
EOF

# curl stub. Knobs: STUB_STATUS_JSON (body of GET /status), STUB_STATUS_FAIL=1
# (/status unreachable), STUB_ACTIVATE_CODE (HTTP code for POST /activate/*),
# STUB_SERVICE_CODE (HTTP code for POST /api/services/*/start),
# STUB_MODELS_FAIL="8002 8003" (those ports' /v1/models never answer).
# Auth, like the manager (#394): when $STUB_ENV_FILE has LOADOUT_REQUIRE_AUTH=true,
# a POST without "Authorization: Bearer <its LOADOUT_API_KEY>" (from -H or from a
# config on stdin, -K -) gets 401. Every POST is logged to STUB_AUTH_LOG as
# "<path> auth=yes|no", plus "<path> KEY-ON-ARGV" when the key is in argv.
cat > "$STUB/curl" <<'EOF'
#!/usr/bin/env bash
url="" out="" want_code="" method=GET hdrs="" argv="$*"
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out=$2; shift 2 ;;
    -w) want_code=1; shift 2 ;;
    -X) method=$2; shift 2 ;;
    -H) hdrs="$hdrs$2"$'\n'; shift 2 ;;
    -K|--config)
      # only `-K -` is used; a curl config line: header = "Name: value"
      if [ "$2" = - ]; then
        while IFS= read -r line; do
          # value between the outer quotes, with curl's \" and \\ escapes undone
          case "$line" in header*=*) line=${line#*\"}; line=${line%\"}
            hdrs="$hdrs$(printf '%s' "$line" | sed 's/\\\(.\)/\1/g')"$'\n' ;; esac
        done
      fi
      shift 2 ;;
    --max-time) shift 2 ;;
    http*) url=$1; shift ;;
    *) shift ;;
  esac
done
envval() { sed -n "s/^$1=//p" "$STUB_ENV_FILE" 2>/dev/null | tail -n1 | tr -d '\r'; }
if [ "$method" = POST ]; then
  path=/${url#*://*/}
  key=$(envval LOADOUT_API_KEY)
  if [ -n "$key" ] && [[ "$argv" == *"$key"* ]]; then echo "$path KEY-ON-ARGV" >> "$STUB_AUTH_LOG"; fi
  if [ -n "$key" ] && grep -Fxq "Authorization: Bearer $key" <<< "$hdrs"; then auth=yes; else auth=no; fi
  echo "$path auth=$auth" >> "$STUB_AUTH_LOG"
  if [ "$(envval LOADOUT_REQUIRE_AUTH)" = true ] && [ "$auth" = no ]; then
    echo "$method $url" >> "$STUB_CURL_LOG"
    [ -n "$out" ] && echo '{"detail":"stub 401: API key required"}' > "$out"
    [ -n "$want_code" ] && printf 401
    exit 0
  fi
fi
# STUB_URL_FAIL=<regex>: nothing answers at a url that matches
if [ -n "${STUB_URL_FAIL:-}" ] && grep -Eq "$STUB_URL_FAIL" <<< "$url"; then exit 7; fi
case "$url" in
  */status)
    # STUB_STATUS_SEQ="switching slow idle ...": before any activation, one word per
    # read and the last one repeats. slow: no answer in time (curl 28); down: refused;
    # busy: not switching, but a secret rotation in progress; checking: the check of
    # what an interrupted switch left, with a record that is not decided yet.
    if [ -n "${STUB_STATUS_SEQ:-}" ] && ! grep -q /activate/ "$STUB_CURL_LOG"; then
      read -ra seq <<< "$STUB_STATUS_SEQ"
      n=$(grep -c '^status-read' "$STUB_COMPOSE_LOG")
      word=${seq[n]:-${seq[-1]}}
      # STUB_STATUS_NEEDS_KEY=1: as in appliance mode
      if [ -n "${STUB_STATUS_NEEDS_KEY:-}" ] \
          && ! grep -Fxq "Authorization: Bearer $(envval LOADOUT_API_KEY)" <<< "$hdrs"; then
        [ -z "$want_code" ] || { printf 401; exit 0; }
        exit 22
      fi
      echo "status-read|$word" >> "$STUB_COMPOSE_LOG"
      case "$word" in
        switching) echo '{"active_profile":"inference-4gpu","switching":true,"running_services":[]}'; exit 0 ;;
        busy) echo '{"active_profile":"inference-4gpu","switching":false,"busy":"a secret rotation","running_services":["vllm-4gpu","vllm-embed"]}'; exit 0 ;;
        checking) echo '{"active_profile":"inference-4gpu","switching":false,"busy":"a check of what an interrupted switch left","running_services":["vllm-4gpu","vllm-embed"]}'; exit 0 ;;
        slow) exit 28 ;;
        down) exit 7 ;;
      esac   # idle: STUB_STATUS_JSON, below
    fi
    # after an accepted POST /activate/<p> the switch has succeeded, unless
    # STUB_AFTER_ACTIVATE_JSON says otherwise
    activated=$(sed -n 's#.*/activate/##p' "$STUB_CURL_LOG" | tail -n1)
    if [ -n "$activated" ] && [ "${STUB_ACTIVATE_CODE:-200}" = 200 ]; then
      echo "status-poll|" >> "$STUB_COMPOSE_LOG"
      # a slow manager: `command -p` is the real sleep, not the stub
      [ -z "${STUB_STATUS_DELAY:-}" ] || command -p sleep "$STUB_STATUS_DELAY"
      # STUB_SWITCH_POLLS=n: switching until the n-th poll
      if [ -n "${STUB_SWITCH_POLLS:-}" ] && [ "$(grep -c '^status-poll' "$STUB_COMPOSE_LOG")" -lt "$STUB_SWITCH_POLLS" ]; then
        echo '{"active_profile":null,"switching":true}'; exit 0
      fi
      if [ -n "${STUB_AFTER_ACTIVATE_JSON:-}" ]; then echo "$STUB_AFTER_ACTIVATE_JSON"
      else echo "{\"active_profile\":\"$activated\",\"switching\":false,\"last_error\":null}"; fi
      exit 0
    fi
    [ -n "${STUB_STATUS_FAIL:-}" ] && exit 22
    echo "${STUB_STATUS_JSON:-{\}}" ;;
  */activate/*)
    echo "$method $url" >> "$STUB_CURL_LOG"
    code=${STUB_ACTIVATE_CODE:-200}
    [ -n "$out" ] && echo '{"detail":"stub answer"}' > "$out"
    [ -n "$want_code" ] && printf '%s' "$code" ;;
  */api/services/*/start)
    echo "$method $url" >> "$STUB_CURL_LOG"
    code=${STUB_SERVICE_CODE:-200}
    [ -n "$out" ] && echo '{"detail":"stub service answer"}' > "$out"
    [ -n "$want_code" ] && printf '%s' "$code" ;;
  *:8002/v1/models|*:8003/v1/models)
    port=${url##*:}; port=${port%%/*}
    [[ " ${STUB_MODELS_FAIL:-} " == *" $port "* ]] && exit 22
    # what deploy-phase05.sh greps for
    echo '{"data":[{"id":"qwen3.8-27b"},{"id":"nomic-embed-text"}]}' ;;
  *) : ;;
esac
exit 0
EOF

# STUB_LOCK_PROBE=file (git, docker, deploy-ui.sh): a line per call that inherited
# the update lock. STUB_DAEMON=file: `git pull` leaves a process behind, as git's
# credential cache does, and records its pid there.
# git stub: HEAD moves on the second rev-parse (STUB_NO_PULL=1: it does not, as
# after a manual `git pull`); diff lists STUB_CHANGED; STUB_CATFILE_FAIL=1 makes
# `cat-file -e` fail (a recorded commit that is gone).
cat > "$STUB/git" <<'EOF'
#!/usr/bin/env bash
[ -z "${STUB_LOCK_PROBE:-}" ] || ! ls -l /proc/$$/fd 2>/dev/null | grep -q '\.running\.lock' || echo "$0 $1" >> "$STUB_LOCK_PROBE"
case "$1" in
  pull)
    if [ -n "${STUB_DAEMON:-}" ]; then
      command -p sleep 60 > /dev/null 2>&1 &     # the real sleep, not the stub
      echo $! > "$STUB_DAEMON"
    fi ;;
  rev-parse)
    if [ "$2" = "--short" ]; then echo "${3:0:7}"; exit 0; fi
    n=$(cat "$STUB_GIT_N" 2>/dev/null || echo 0); echo $((n + 1)) > "$STUB_GIT_N"
    if [ -n "${STUB_NO_PULL:-}" ] || [ "$n" != 0 ]; then echo bbbbbbb2222; else echo aaaaaaa1111; fi ;;
  cat-file) [ -z "${STUB_CATFILE_FAIL:-}" ] ;;
  diff) for f in ${STUB_CHANGED:-}; do echo "$f"; done ;;
  log) echo "bbbbbbb stub commit" ;;
  *) exit 0 ;;
esac
EOF
printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/sleep"
# openssl: the real one (init-secrets.sh generates the token with it), unless
# STUB_OPENSSL_FAIL is set.
REAL_OPENSSL="$(command -v openssl || true)"
cat > "$STUB/openssl" <<OPENSSL_EOF
#!/usr/bin/env bash
[ -n "\${STUB_OPENSSL_FAIL:-}" ] && { echo "stub: openssl failed" >&2; exit 1; }
exec "$REAL_OPENSSL" "\$@"
OPENSSL_EOF
chmod +x "$STUB"/*

# ── runner ────────────────────────────────────────────────────────────────────
export STUB_DOCKER_LOG="$WORK/docker.log" STUB_COMPOSE_LOG="$WORK/compose.log"
export STUB_UPPED="$WORK/upped"
export STUB_CURL_LOG="$WORK/curl.log" STUB_GIT_N="$WORK/git.n"
export STUB_TOKEN_LOG="$WORK/token.log" STUB_ENV_FILE="$REPO/docker/.env" STUB_AUTH_LOG="$WORK/auth.log"
export LOADOUT_STATE_FILE="$WORK/no-such-state.json"
export STORAGE_ROOT="$WORK/data" STUB_STORAGE_SETUP_LOG="$WORK/storage-setup.log"
# The scripts only ever touch n8n's key file through this path (never the host's).
export N8N_CONFIG_FILE="$WORK/n8n-config"
# update.sh's record of the last applied commit (#188); run() clears it unless
# KEEP_STATE is set, so a test starts from "never ran" by default.
export UPDATE_STATE_FILE="$WORK/last-applied-commit"
# only what a test puts in the temp docker/.env (#385)
unset DISABLED_SERVICES
# shellcheck disable=SC2086  # one name per word
unset $DB_KEYS
# never the host's installed unit (update.sh warns about an old one, #406)
export SYSTEMD_UNIT_FILE="$WORK/no-such-unit.service"
KEEP_STATE=
RC=0
# run <script> [VAR=value ...]: run the copied script with a clean log set.
run() {
    local script=$1
    shift
    : > "$STUB_DOCKER_LOG"; : > "$STUB_COMPOSE_LOG"; : > "$STUB_UPPED"; : > "$STUB_CURL_LOG"; : > "$STUB_TOKEN_LOG"; : > "$STUB_AUTH_LOG"; rm -f "$STUB_GIT_N" "$STUB_STORAGE_SETUP_LOG"
    [ -n "$KEEP_STATE" ] || rm -f "$UPDATE_STATE_FILE" "$UPDATE_STATE_FILE.running" "$UPDATE_STATE_FILE.running.tmp"
    RC=0
    env PATH="$STUB:$PATH" "$@" bash "$REPO/scripts/$script" > "$WORK/out" 2> "$WORK/err" < /dev/null || RC=$?
}

GPU_RE='vllm-|kohya|axolotl|unsloth|jupyterlab|comfyui|invokeai|whisper'
# compose.log lines: compose|<file>|<verb>|<args>. Positional args = non-flag words.
positional() { # positional <verb> -> "file|a b c" per matching line
    awk -F'|' -v v="$1" '$3==v{n=split($4,w," ");s="";for(i=1;i<=n;i++)if(w[i]!~/^-/)s=s" "w[i];print $2"|"s}' "$STUB_COMPOSE_LOG"
}
# grep reads < <(...), not a pipe: under pipefail, grep -q exiting at the first
# match could fail the pipeline with SIGPIPE (shellcheck SC2337).
gpu_up_issued()  { grep -Eq "$GPU_RE" < <(positional up); }
gpu_pull_issued(){ grep -Eq "$GPU_RE" < <(positional pull); }
bare_up_issued() { grep -Eq '\|[[:space:]]*$' < <(positional up); }
bare_pull_issued(){ grep -Eq '\|[[:space:]]*$' < <(positional pull); }
up_names()   { grep -Eq "$1" < <(positional up); }
posted()     { grep -q "POST .*/activate/$1\$" "$STUB_CURL_LOG"; }
no_post()    { ! [ -s "$STUB_CURL_LOG" ]; }
out_has()    { grep -Eq "$1" "$WORK/out" "$WORK/err"; }
err_has()    { grep -Eq "$1" "$WORK/err"; }
rc_is()      { [ "$RC" = "$1" ]; }
rc_nonzero() { [ "$RC" != 0 ]; }

# check() runs some predicates through `bash -c`; export what they use.
export RC GPU_RE WORK
export -f positional gpu_up_issued gpu_pull_issued bare_up_issued bare_pull_issued up_names posted no_post

ALL_COMPOSE="docker/compose.inference.yml docker/compose.training.yml docker/compose.studio.yml docker/compose.voice.yml docker/compose.storage.yml docker/compose.webui.yml docker/compose.agentic.yml docker/compose.monitoring.yml"
EXISTING="vllm-4gpu vllm-embed kohya jupyterlab label-studio comfyui rembg whisper piper piper-openai n8n langfuse minio qdrant postgres open-webui searxng"
ACTIVE_4GPU='{"active_profile":"inference-4gpu","switching":false,"running_services":["vllm-4gpu","vllm-embed"],"gpus":[]}'
ACTIVE_HUIHUI='{"active_profile":"inference-huihui-4gpu","switching":false,"running_services":["vllm-huihui","vllm-huihui-coder","vllm-embed"],"gpus":[]}'
NONE='{"active_profile":null,"switching":false,"running_services":[],"gpus":[]}'

# ── update.sh ─────────────────────────────────────────────────────────────────
echo "update.sh"
run update.sh STUB_CHANGED="$ALL_COMPOSE" STUB_CONTAINERS="$EXISTING" STUB_RUNNING="vllm-4gpu vllm-embed rembg" \
    STUB_STATUS_JSON="$ACTIVE_4GPU"
check "exits 0 when every stack applies"                   rc_is 0
check "no GPU service is ever named on up"                 bash -c '! gpu_up_issued'
check "no GPU service is ever pulled"                      bash -c '! gpu_pull_issued'
check "no bare up -d (a service is always named)"          bash -c '! bare_up_issued'
check "no bare pull"                                       bash -c '! bare_pull_issued'
check "vllm-4gpu and kohya are not touched at all"         bash -c '! grep -Eq "docker (rm|stop|restart|kill)" "$STUB_DOCKER_LOG"'
check "non-GPU services in GPU stacks still update (label-studio)" up_names '^compose.training.yml\|.*label-studio'
check "non-GPU services in GPU stacks still update (rembg)" up_names '^compose.studio.yml\|.*rembg'
check "piper (non-GPU, voice) still updates"               up_names '^compose.voice.yml\|.*piper'
check "n8n is force-recreated as before"                   grep -q 'compose|compose.agentic.yml|up|-d --force-recreate --no-deps n8n' "$STUB_COMPOSE_LOG"
check "tells the user the GPU config is not live yet"      out_has 'NOT restarted'
check "prints the activate command for the active loadout" out_has 'activate/inference-4gpu'
check "default run never POSTs /activate"                  no_post

# Databases are never recreated (#233): pulled, only `up --no-recreate`, reported.
DBS="postgres qdrant dify-db authentik-postgres authentik authentik-redis"
recreating_up() { grep '|up|' "$STUB_COMPOSE_LOG" | grep -v -- '--no-recreate'; }
# #68: caddy, minio and qdrant wait for a one-shot <svc>-init-permissions, so they are
# brought up WITHOUT --no-deps (compose runs the init first). Every other up keeps it.
INIT_SVC_RE='(caddy|minio|qdrant)'
only_init_svcs() { # stdin: compose.log up lines -> those naming only init-backed services
    awk -F'|' -v re="^$INIT_SVC_RE\$" '{n=split($4,w," ");k=0;m=0;for(i=1;i<=n;i++)if(w[i]!~/^-/){k++;if(w[i]~re)m++}if(k>0&&k==m)print}'
}
other_ups() { grep '|up|' "$STUB_COMPOSE_LOG" | grep -vxF -f <(grep '|up|' "$STUB_COMPOSE_LOG" | only_init_svcs) || true; }
export INIT_SVC_RE
export -f only_init_svcs
no_db_recreated() { ! grep -Eq ' (postgres|qdrant|dify-db)( |$)' < <(recreating_up); }
all_no_deps() { grep -q . < <(recreating_up) && ! grep -qv -- '--no-deps' < <(recreating_up | grep -vxF -f <(recreating_up | only_init_svcs; echo '#none#')); }
run update.sh STUB_CHANGED="$ALL_COMPOSE docker/compose.auth.yml" STUB_CONTAINERS="$EXISTING $DBS" \
    STUB_STATUS_JSON="$NONE" STUB_LATEST_IMAGE=sha256:new
check "db: exits 0"                                       rc_is 0
check "db: no database is named on a recreating up"       no_db_recreated
check "db: every recreating up has --no-deps"             all_no_deps
# #290: langfuse and Dify wait for healthy databases; a running database without a
# healthcheck (never recreated, #233) makes any `up` that handles dependencies fail.
every_up_no_deps() {
  local ups
  ups=$(other_ups) || return 1
  [ -n "$ups" ] || return 1
  ! grep -qv -- '--no-deps' <<<"$ups"
}
check "db: every up, --no-recreate included, has --no-deps (but caddy/minio/qdrant)" every_up_no_deps
# #68: minio is applied without --no-deps, so compose runs minio-init-permissions
# first; its init is never applied on its own, and qdrant (a database) is not recreated.
minio_up_with_init() { grep -Eq 'compose.storage.yml\|up\|-d minio$' "$STUB_COMPOSE_LOG"; }
check "db: minio is upped without --no-deps (its init runs first)" minio_up_with_init
check "db: no init container is applied on its own"       bash -c '! grep -Eq "\|up\|.*init-permissions" "$0"' "$STUB_COMPOSE_LOG"
check "db: minio-init-permissions is not listed as never created" bash -c '! grep -Eq "not started here:.*(minio|qdrant)-init-permissions" "$0"' "$WORK/out"
check "db: databases are still pulled"                    grep -Eq 'compose.storage.yml\|pull\|.* postgres' "$STUB_COMPOSE_LOG"
check "db: authentik-redis is still applied"              up_names '^compose.auth.yml\|.*redis'
for c in postgres qdrant dify-db authentik-postgres; do
    check "db: $c behind is reported"                     out_has "Manual update needed: $c: it does not run"
done
# prints_step <container> <compose file> <up arguments>: a line ends in exactly this step
prints_step() {
    local line want="Back up first: bash scripts/backup.sh volumes ; then: docker stop -t 60 $1 && docker compose --env-file docker/.env -f docker/$2 up -d $3"
    while IFS= read -r line; do
        [[ "$line" != *"$want" ]] || return 0
    done < "$WORK/out"
    return 1
}
check "db: postgres: backup, stop, recreate"              prints_step postgres compose.storage.yml '--no-deps postgres'
check "db: qdrant: backup, stop, recreate"                prints_step qdrant compose.storage.yml qdrant
check "db: dify-db: backup, stop, recreate"               prints_step dify-db compose.agentic.yml '--no-deps dify-db'
check "db: authentik-postgres: backup, stop, recreate"    prints_step authentik-postgres compose.auth.yml '--no-deps postgres'
# the stop may work and the recreate not: under the line and again in the summary
for c in postgres qdrant dify-db authentik-postgres; do
    check "db: $c: says how to recover, twice" \
        bash -c '[ "$(grep -Fc "\`docker start $1\` brings the old container back. If compose had already created the new container, this starts that one: check \`docker logs $1\`. If it was the old one, the container has not been recreated yet" "$0")" = 2 ]' "$WORK/out" "$c"
done
run update.sh STUB_CHANGED="docker/compose.storage.yml" STUB_CONTAINERS="$EXISTING $DBS" STUB_STATUS_JSON="$NONE"
check "db: a current database is not reported as behind"  bash -c '! grep -q "Manual update needed" "$0"' "$WORK/out"
check "db: a current database prints nothing about itself" bash -c '! grep -Eq "not recreated|could not be checked" "$0"' "$WORK/out"
# same image, changed definition (e.g. the #257 loopback binds): reported too
run update.sh STUB_CHANGED="docker/compose.storage.yml" STUB_CONTAINERS="$EXISTING $DBS" STUB_STATUS_JSON="$NONE" \
    STUB_WANT_HASH=h2
check "db: changed definition: exits 0"                   rc_is 0
for c in postgres qdrant; do
    check "db: $c with a changed definition is reported"  out_has "Manual update needed: $c: its definition changed. Back up first"
done
check "db: changed definition is in the final summary"    bash -c 'sed -n "/Manual update needed:$/,\$p" "$0" | grep -q "qdrant: its definition changed.*-f docker/compose.storage.yml up -d qdrant"' "$WORK/out"
check "db: postgres keeps --no-deps in its command"       out_has 'compose.storage.yml up -d --no-deps postgres'
check "db: qdrant's command has no --no-deps (#68: its init must run)" bash -c '! grep -q "up -d --no-deps qdrant" "$0"' "$WORK/out"
check "db: changed definition: still not recreated"       no_db_recreated

check "db: an unchanged reference carries no upgrade warning" bash -c '! grep -q "image reference changed" "$0"' "$WORK/out"
# another image reference (a new pin): the report says to read the upgrade notes
run update.sh STUB_CHANGED="docker/compose.storage.yml" STUB_CONTAINERS="$EXISTING $DBS" STUB_STATUS_JSON="$NONE" \
    STUB_WANT_HASH=h2 STUB_LATEST_IMAGE=sha256:new STUB_QDRANT_REF=qdrant/qdrant:v1.0.0
check "db: a changed image reference is warned about"     out_has 'qdrant: its definition changed and it does not run the pulled image img-qdrant. The image reference changed from qdrant/qdrant:v1.0.0 to img-qdrant; read its upgrade notes first'
check "db: the warning is in the final summary too"       bash -c 'sed -n "/Manual update needed:$/,\$p" "$0" | grep -q "changed from qdrant/qdrant:v1.0.0"' "$WORK/out"
check "db: only the changed one carries the warning"      bash -c '! grep "image reference changed" "$0" | grep -qv qdrant' "$WORK/out"

# #406: a unit installed before this removes the database containers at shutdown.
printf "ExecStop=-docker compose -f /x/docker/compose.storage.yml --profile '*' down\n" > "$WORK/old.service"
run update.sh STUB_CHANGED="docker/compose.voice.yml" STUB_CONTAINERS="piper" STUB_STATUS_JSON="$NONE" SYSTEMD_UNIT_FILE="$WORK/old.service"
check "db: an old installed unit is warned about"          out_has 'still removes the database containers'
check "db: ...with the command"                            out_has 'sudo bash scripts/setup-systemd-service.sh'
run update.sh STUB_CHANGED="docker/compose.voice.yml" STUB_CONTAINERS="piper" STUB_STATUS_JSON="$NONE" \
    SYSTEMD_UNIT_FILE="$REAL_ROOT/configs/systemd/ai-workstation.service.in"
check "db: the current unit is not warned about"           bash -c '! grep -q "removes the database containers" "$0"' "$WORK/out"

# A rerun that has nothing to apply still says it (the run that delivered #406
# was the previous script).
run update.sh STUB_NO_PULL=1 STUB_CONTAINERS="piper" SYSTEMD_UNIT_FILE="$WORK/old.service"
check "db: nothing to do: the old unit is still warned about" bash -c 'grep -q "Nothing to do" "$0" && grep -q "removes the database containers" "$0"' "$WORK/out"

# #406: with the unit's `stop`, Dify's containers are still there (stopped) after
# a reboot; start-all.sh never starts them, so an update must not either.
DIFY="dify-db dify-redis dify-api dify-worker dify-init-permissions dify-plugin-db-init"
dify_upped() { grep -Eq '^compose\.agentic\.yml\|.*dify' < <(positional up); }
export -f dify_upped
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="n8n mcp-fetch $DIFY" STUB_RUNNING="" \
    STUB_STATUS_JSON="$NONE" STUB_WANT_HASH=h2
check "stopped Dify: exits 0"                              rc_is 0
check "stopped Dify: no Dify service is started"           bash -c '! dify_upped'
check "stopped Dify: says it is left stopped"              out_has 'left stopped: .*dify-api'
check "stopped Dify: its images are still pulled"          grep -Eq '^compose\|compose\.agentic\.yml\|pull\|.*dify-api' "$STUB_COMPOSE_LOG"
check "stopped Dify: its database is still reported"       out_has 'Manual update needed: dify-db'
check "stopped Dify: what a boot starts is still applied"  up_names '^compose.agentic.yml\|.*n8n'
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="n8n $DIFY" \
    STUB_RUNNING="n8n dify-db dify-redis dify-api dify-worker" STUB_STATUS_JSON="$NONE"
# #68: a host that had mcp-fetch before gets the relay and the egress proxy with it:
# they are its dependencies, so it is upped without --no-deps.
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="n8n mcp-filesystem mcp-fetch" \
    STUB_RUNNING="n8n mcp-filesystem mcp-fetch" STUB_STATUS_JSON="$NONE"
check "mcp-fetch: exits 0"                                 rc_is 0
check "mcp-fetch: upped with its relay and egress proxy"   grep -qx 'compose|compose.agentic.yml|up|-d mcp-fetch' "$STUB_COMPOSE_LOG"
check "mcp-fetch: the others keep --no-deps"               grep -Eq '^compose\|compose.agentic.yml\|up\|-d --no-deps .*mcp-filesystem' "$STUB_COMPOSE_LOG"
check "mcp-fetch: the two are not listed as never created" bash -c '! grep -Eq "not started here:.*mcp-(relay|egress)" "$0"' "$WORK/out"
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="n8n $DIFY" \
    STUB_RUNNING="n8n dify-db dify-redis dify-api dify-worker" STUB_STATUS_JSON="$NONE"
for svc in dify-api dify-init-permissions dify-plugin-db-init; do
    check "running Dify: $svc is applied"                  up_names "^compose.agentic.yml\|.*$svc( |\$)"
done
run update.sh STUB_CHANGED="docker/compose.studio.yml" STUB_CONTAINERS="rembg" STUB_RUNNING="" STUB_STATUS_JSON="$NONE"
check "stopped rembg (no boot starts studio): left stopped" bash -c '! positional up | grep -q rembg'
run update.sh STUB_CHANGED="docker/compose.caddy.yml" STUB_CONTAINERS="caddy caddy-init-permissions" STUB_RUNNING="" \
    STUB_STATUS_JSON="$NONE"
check "stopped caddy, enabled: started as a boot would"    up_names '^compose.caddy.yml\|.*caddy'
echo "CADDY_ENABLED=false" >> "$REPO/docker/.env"
run update.sh STUB_CHANGED="docker/compose.caddy.yml" STUB_CONTAINERS="caddy caddy-init-permissions" STUB_RUNNING="" \
    STUB_STATUS_JSON="$NONE"
check "stopped caddy, CADDY_ENABLED=false: left stopped"   bash -c '! positional up | grep -q caddy'
seed_env

# The list update.sh goes by is what start-all.sh really starts in the stacks
# where it names services; every one-shot is recognised by its name.
boot_parity() {
    run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" OVERSEER_DATA_DIR="$WORK"
    local file svc named listed
    for file in agentic training voice studio codegen; do
        named=$(positional up | awk -F'|' -v f="compose.$file.yml" '$1==f{print $2}' | tr ' ' '\n' | grep . | LC_ALL=C sort -u)
        listed=$(for svc in $(awk '/^services:/{s=1;next} /^[a-z]/{s=0} s && /^  [A-Za-z0-9_-]+:[[:space:]]*$/{gsub(/[: ]/,"");print}' "$REPO/docker/compose.$file.yml"); do
            ( REPO_ROOT="$REPO"; source "$REPO/scripts/lib/boot-services.sh"; boot_starts "compose.$file.yml" "$svc" ) && echo "$svc"
        done | LC_ALL=C sort -u)
        [ "$named" = "$listed" ] || { echo "compose.$file.yml: start-all ups [$named], boot_starts says [$listed]"; return 1; }
    done
}
check "boot_starts matches what start-all.sh starts"       boot_parity
# #385: an opted-out service is one a boot does not start
echo "DISABLED_SERVICES=mcp-fetch,openhands" >> "$REPO/docker/.env"
check "boot_starts matches start-all.sh with DISABLED_SERVICES" boot_parity
run update.sh STUB_CHANGED="docker/compose.agentic.yml docker/compose.codegen.yml" \
    STUB_CONTAINERS="n8n mcp-fetch openhands" STUB_RUNNING="" STUB_STATUS_JSON="$NONE"
check "disabled and stopped: left stopped"                 bash -c '! positional up | grep -Eq "mcp-fetch|openhands"'
check "disabled and stopped: the rest is still applied"    up_names '^compose.agentic.yml\|.*n8n'
run update.sh STUB_CHANGED="docker/compose.codegen.yml" STUB_CONTAINERS="openhands" STUB_RUNNING="openhands" \
    STUB_STATUS_JSON="$NONE"
check "disabled but running: still updated"                up_names '^compose.codegen.yml\|.*openhands'
# The OpenHands overseer (#276): opt-in, behind a compose profile, built locally.
echo "OVERSEER_API_TOKEN=fake-token" >> "$REPO/docker/.env"
check "overseer with openhands disabled: boot_starts still matches" boot_parity
check "overseer with openhands disabled: not started"      bash -c '! positional up | grep -q openhands'
run update.sh STUB_CHANGED="docker/compose.codegen.yml" STUB_CONTAINERS="openhands openhands-overseer" STUB_RUNNING="" \
    STUB_STATUS_JSON="$NONE"
check "overseer stopped, openhands disabled: left stopped" bash -c '! positional up | grep -q openhands'
seed_env
run update.sh STUB_CHANGED="docker/compose.codegen.yml" STUB_CONTAINERS="openhands openhands-overseer" STUB_RUNNING="openhands" \
    STUB_STATUS_JSON="$NONE"
check "overseer stopped, no token: left stopped"           bash -c '! positional up | grep -q overseer'
check "overseer stopped, no token: not built"              bash -c '! positional build | grep -q overseer'
# off means off: a host that never set it up is told nothing about it
run update.sh STUB_CHANGED="docker/compose.codegen.yml" STUB_CONTAINERS="openhands" STUB_RUNNING="openhands" \
    STUB_STATUS_JSON="$NONE"
check "overseer off, never created: not mentioned"         bash -c '! grep -qi overseer "$0" "$1"' "$WORK/out" "$WORK/err"
check "overseer off, never created: not built or started"  bash -c '! grep -q overseer "$STUB_COMPOSE_LOG"'
run update.sh STUB_CHANGED="overseer/overseer/runner.py" STUB_CONTAINERS="openhands" STUB_RUNNING="openhands" \
    STUB_STATUS_JSON="$NONE"
check "overseer code changed, overseer off: openhands is left alone" bash -c '! grep -q "compose.codegen.yml|\(pull\|up\)" "$STUB_COMPOSE_LOG"'
echo "OVERSEER_API_TOKEN=fake-token" >> "$REPO/docker/.env"
check "overseer configured: boot_starts matches start-all.sh" boot_parity
check "overseer configured: a start brings it up"          up_names '^compose.codegen.yml\|.*openhands-overseer'
run update.sh STUB_CHANGED="docker/compose.codegen.yml" STUB_CONTAINERS="openhands" STUB_RUNNING="openhands" \
    STUB_STATUS_JSON="$NONE"
check "overseer configured, not created: said so"          out_has 'not created, so not started here: openhands-overseer'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" OVERSEER_DATA_DIR="$WORK/none"
check "overseer never set up: not started"                 bash -c '! positional up | grep -q overseer'
check "overseer never set up: says what to run"            out_has 'the overseer is not set up; run: bash scripts/deploy-phase11.sh'
run update.sh STUB_CHANGED="overseer/overseer/runner.py" STUB_CONTAINERS="openhands openhands-overseer" \
    STUB_RUNNING="openhands openhands-overseer" STUB_STATUS_JSON="$NONE"
check "overseer code changed: its image is built"          bash -c 'positional build | grep -q openhands-overseer'
check "overseer code changed: it is applied"               up_names '^compose.codegen.yml\|.*openhands-overseer'
run update.sh STUB_CHANGED="overseer/tests/test_api.py" STUB_CONTAINERS="openhands openhands-overseer" \
    STUB_RUNNING="openhands openhands-overseer" STUB_STATUS_JSON="$NONE"
check "only overseer tests changed: nothing is applied"    bash -c '! positional up | grep -q overseer'
echo "OVERSEER_SUPERVISOR=bedrock" >> "$REPO/docker/.env"
check "overseer in bedrock mode without keys: boot_starts matches" boot_parity
check "overseer in bedrock mode without keys: not started" bash -c '! positional up | grep -q overseer'
seed_env
one_shots_named() {
    local svc
    for svc in $(awk '/^  [A-Za-z0-9_-]+:[[:space:]]*$/{s=$1; sub(/:$/,"",s)} /^    restart: *"no"/{print s}' "$REPO"/docker/compose.*.yml); do
        ( source "$REPO/scripts/lib/boot-services.sh"; is_one_shot "$svc" ) || { echo "one-shot not recognised: $svc"; return 1; }
    done
}
check "every restart:\"no\" service is recognised as a one-shot" one_shots_named

# A retry of a failed or cut-short update restores what was running before it:
# the failed `up` leaves services stopped, which must not pass as "left stopped".
RECORD="$UPDATE_STATE_FILE.running"
upped() { grep -Eq "^compose\.$1\.yml\|.*(^| )$2( |\$)" < <(positional up | sed 's/|/| /'); }
export -f upped
ALL_AGENTIC="n8n mcp-fetch mcp-code-exec $DIFY dify-web dify-beat"
UP_BEFORE="n8n mcp-fetch mcp-code-exec dify-db dify-redis dify-api dify-worker dify-web"
printf 'DISABLED_SERVICES=mcp-fetch\n' >> "$REPO/docker/.env"
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$ALL_AGENTIC" STUB_RUNNING="$UP_BEFORE" \
    STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.agentic.yml"
check "retry: the first run fails"                         rc_nonzero
check "retry: it says the retry starts what was running"   out_has 'retry also starts what was running'
KEEP_STATE=1
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$ALL_AGENTIC" STUB_RUNNING="dify-db dify-redis n8n" \
    STUB_STATUS_JSON="$NONE"
KEEP_STATE=
for svc in dify-api dify-worker dify-web mcp-code-exec mcp-fetch dify-init-permissions; do
    check "retry: $svc, down since the failed run, is started" upped agentic "$svc"
done
check "retry: a service stopped before that run stays stopped" bash -c '! upped agentic dify-beat'
check "retry: succeeds and drops the record"               bash -c '[ "$RC" = 0 ] && [ ! -e "$0" ]' "$RECORD"

# killed mid-recreate: compose has removed (renamed) containers, nothing was reported
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$ALL_AGENTIC" STUB_RUNNING="$UP_BEFORE" \
    STUB_STATUS_JSON="$NONE" STUB_KILL="up:compose.agentic.yml"
check "killed run: was killed"                             rc_is 137
KEEP_STATE=1
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="n8n mcp-fetch dify-db dify-redis dify-beat" \
    STUB_RUNNING="dify-db dify-redis" STUB_STATUS_JSON="$NONE"
KEEP_STATE=
for svc in dify-api dify-worker dify-web mcp-code-exec; do
    check "killed run: $svc, without a container, is created again" upped agentic "$svc"
done
check "killed run: dify-beat stays stopped, the record is dropped" bash -c '! upped agentic dify-beat && [ ! -e "$0" ]' "$RECORD"
seed_env

# the compose change is gone from the diff of the retry: the stack is still restored
run update.sh STUB_CHANGED="docker/compose.studio.yml" STUB_CONTAINERS="rembg" STUB_RUNNING="rembg" \
    STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.studio.yml"
KEEP_STATE=1
run update.sh STUB_CHANGED="docker/compose.voice.yml" STUB_CONTAINERS="rembg piper" STUB_RUNNING="piper" \
    STUB_STATUS_JSON="$NONE"
KEEP_STATE=
check "retry: rembg is started, its file no longer in the diff" upped studio rembg

# a stack that applied is not restored by a later retry: rembg is stopped on purpose
run update.sh STUB_CHANGED="docker/compose.studio.yml docker/compose.agentic.yml" STUB_CONTAINERS="rembg $ALL_AGENTIC" \
    STUB_RUNNING="rembg $UP_BEFORE" STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.agentic.yml"
KEEP_STATE=1
run update.sh STUB_CHANGED="docker/compose.studio.yml docker/compose.agentic.yml" STUB_CONTAINERS="rembg $ALL_AGENTIC" \
    STUB_RUNNING="n8n" STUB_STATUS_JSON="$NONE"
KEEP_STATE=
check "retry: a stack that had applied is not restored"    bash -c '! upped studio rembg && upped agentic dify-api'

# a second failure keeps the list; databases are never created from it
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$ALL_AGENTIC" STUB_RUNNING="$UP_BEFORE" \
    STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.agentic.yml"
KEEP_STATE=1
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="n8n" STUB_RUNNING="" \
    STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.agentic.yml"
check "retry: a second failure keeps the record"           grep -qx 'compose.agentic.yml dify-api' "$RECORD"
check "retry: a database without a container is not created" bash -c '! upped agentic dify-db'
KEEP_STATE=
# A record with nothing new to apply (HEAD moved back to the applied commit): the
# unfinished stack is still finished, not reported as up to date.
rm -f "$UPDATE_STATE_FILE"
printf 'compose.agentic.yml dify-api\n' > "$RECORD"
KEEP_STATE=1
run update.sh STUB_NO_PULL=1 STUB_CONTAINERS="dify-api dify-db dify-redis" STUB_RUNNING="" STUB_STATUS_JSON="$NONE"
KEEP_STATE=
check "leftover record, no diff: the service is started"   upped agentic dify-api
check "leftover record, no diff: then removed"             bash -c '[ "$RC" = 0 ] && [ ! -e "$0" ]' "$RECORD"

# the disk fills while the stacks are applied: rewriting the record must not lose
# the failed stack's lines
run update.sh STUB_CHANGED="docker/compose.agentic.yml docker/compose.studio.yml" \
    STUB_CONTAINERS="rembg $ALL_AGENTIC" STUB_RUNNING="rembg $UP_BEFORE" STUB_STATUS_JSON="$NONE" \
    STUB_FAIL="up:compose.agentic.yml" STUB_FULL_ON_UP="$RECORD.tmp"
check "full disk: the failed stack is still listed"        grep -qx 'compose.agentic.yml dify-api' "$RECORD"
check "full disk: the record is still a regular file"      test ! -L "$RECORD"
check "full disk: says so"                                 out_has 'could not update .*running|not touched: cannot keep the record'
rm -f "$RECORD.tmp"
KEEP_STATE=1
run update.sh STUB_CHANGED="docker/compose.agentic.yml docker/compose.studio.yml" \
    STUB_CONTAINERS="rembg $ALL_AGENTIC" STUB_RUNNING="rembg n8n" STUB_STATUS_JSON="$NONE"
KEEP_STATE=
check "full disk: the retry starts what was running"       upped agentic dify-api

# no room (or permission) for the record: the stack is left alone
rm -rf "$RECORD"; ln -s /dev/full "$RECORD.tmp"
KEEP_STATE=1
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$ALL_AGENTIC" STUB_RUNNING="$UP_BEFORE" \
    STUB_STATUS_JSON="$NONE"
check "no record possible: the run fails"                  rc_nonzero
check "no record possible: the stack is not touched"       bash -c '! grep -Eq "^compose\|compose\.agentic\.yml\|(up|pull)\|" "$STUB_COMPOSE_LOG"'
check "no record possible: says why"                       out_has 'compose.agentic.yml: not touched: cannot keep the record'
KEEP_STATE=
rm -f "$RECORD.tmp"
mkdir "$RECORD"
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$ALL_AGENTIC" STUB_RUNNING="$UP_BEFORE" \
    STUB_STATUS_JSON="$NONE"
check "record path unusable: fails without touching the stack" bash -c '[ "$RC" != 0 ] && ! grep -Eq "^compose\|compose\.agentic\.yml\|up\|" "$STUB_COMPOSE_LOG"'
rmdir "$RECORD"

# opted out after the failed run: the retry does not bring it back
run update.sh STUB_CHANGED="docker/compose.codegen.yml docker/compose.caddy.yml docker/compose.agentic.yml" \
    STUB_CONTAINERS="openhands caddy n8n mcp-fetch" STUB_RUNNING="openhands caddy n8n mcp-fetch" \
    STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.codegen.yml"
cp "$RECORD" "$WORK/record.codegen"
run update.sh STUB_CHANGED="docker/compose.caddy.yml" STUB_CONTAINERS="caddy" STUB_RUNNING="caddy" \
    STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.caddy.yml"
cat "$WORK/record.codegen" >> "$RECORD"
printf 'DISABLED_SERVICES=openhands\nCADDY_ENABLED=false\n' >> "$REPO/docker/.env"
KEEP_STATE=1
run update.sh STUB_CHANGED="docker/compose.codegen.yml docker/compose.caddy.yml" STUB_CONTAINERS="openhands caddy" \
    STUB_RUNNING="" STUB_STATUS_JSON="$NONE"
KEEP_STATE=
check "opted out since: openhands is not started"          bash -c '! upped codegen openhands'
check "opted out since: caddy is not started"              bash -c '! upped caddy caddy'
check "opted out since: the retry succeeds, record gone"   bash -c '[ "$RC" = 0 ] && [ ! -e "$0" ]' "$RECORD"
# ...also when the second run fails too while it is still running
seed_env
run update.sh STUB_CHANGED="docker/compose.codegen.yml" STUB_CONTAINERS="openhands" STUB_RUNNING="openhands" \
    STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.codegen.yml"
echo "DISABLED_SERVICES=openhands" >> "$REPO/docker/.env"
KEEP_STATE=1
run update.sh STUB_CHANGED="docker/compose.codegen.yml" STUB_CONTAINERS="openhands" STUB_RUNNING="openhands" \
    STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.codegen.yml"
run update.sh STUB_CHANGED="docker/compose.codegen.yml" STUB_CONTAINERS="openhands" STUB_RUNNING="" \
    STUB_STATUS_JSON="$NONE"
KEEP_STATE=
check "opted out after two failures: not started"          bash -c '! upped codegen openhands'
seed_env

# one update at a time
if command -v flock > /dev/null; then
    exec 8>> "$RECORD.lock"; flock -n 8
    run update.sh STUB_CHANGED="docker/compose.voice.yml" STUB_CONTAINERS="piper" STUB_STATUS_JSON="$NONE"
    exec 8>&-
    check "a second update at the same time is refused"    bash -c '[ "$RC" != 0 ] && grep -q "Another update.sh is running" "$0" && [ ! -s "$STUB_COMPOSE_LOG" ]' "$WORK/err"
    run update.sh STUB_CHANGED="docker/compose.voice.yml" STUB_CONTAINERS="piper" STUB_STATUS_JSON="$NONE"
    check "...and works once the first is done"            rc_is 0

    # no child gets the lock: a daemon it leaves behind would keep it (#469)
    : > "$WORK/probe"; rm -f "$WORK/daemon"
    run update.sh STUB_CHANGED="docker/compose.voice.yml ui/src/x.jsx" STUB_CONTAINERS="piper" \
        STUB_RUNNING="piper" STUB_STATUS_JSON="$NONE" STUB_LOCK_PROBE="$WORK/probe" STUB_DAEMON="$WORK/daemon"
    check "lock: the run itself works"                     rc_is 0
    check "lock: deploy-ui.sh and compose ran"             bash -c 'grep -q "deploy-ui.sh" "$0" && grep -q "compose.voice.yml|up" "$1"' "$STUB_DOCKER_LOG" "$STUB_COMPOSE_LOG"
    check "lock: no child inherited it"                    bash -c '[ ! -s "$0" ] || { sort -u "$0"; false; }' "$WORK/probe"
    daemon=$(cat "$WORK/daemon" 2>/dev/null)
    check "lock: git pull left a process behind"           kill -0 "${daemon:-0}"
    check "lock: ...which does not hold it"                flock -n "$RECORD.lock" true
    [ -z "$daemon" ] || kill "$daemon" 2>/dev/null
fi

# without a lock the run goes on, and says so (#469)
rm -f "$RECORD.lock"; mkdir "$RECORD.lock"     # a lock file that cannot be opened
run update.sh STUB_CHANGED="docker/compose.voice.yml" STUB_CONTAINERS="piper" STUB_STATUS_JSON="$NONE"
rmdir "$RECORD.lock"
check "lock file cannot be opened: warns"                  out_has 'running without the update lock'
check "...and the run goes on"                             rc_is 0
mkdir -p "$WORK/noflock"      # every tool but flock
for d in /bin /usr/bin; do ln -sf "$d"/* "$WORK/noflock/" 2>/dev/null; done
rm -f "$WORK/noflock/flock"
run update.sh STUB_CHANGED="docker/compose.voice.yml" STUB_CONTAINERS="piper" STUB_STATUS_JSON="$NONE" \
    PATH="$STUB:$WORK/noflock"
check "no flock: warns"                                    out_has 'flock is not installed'
check "no flock: the run goes on"                          rc_is 0

# #379: when a side of the comparison is missing, say so; never report it as current.
for unknown in STUB_NO_LABEL=1 STUB_LATEST_IMAGE=; do
    run update.sh STUB_CHANGED="docker/compose.storage.yml" STUB_CONTAINERS="$EXISTING $DBS" STUB_STATUS_JSON="$NONE" "$unknown"
    check "db: $unknown: says it could not be checked, for both" \
        bash -c '[ "$(grep -Ec "(postgres|qdrant) was not recreated \(database\), and whether it is current could not be checked" "$0")" = 2 ]' "$WORK/out"
    check "db: $unknown: gives the command"                out_has 'could not be checked. To apply after a backup: docker stop -t 60 qdrant && docker compose --env-file docker/.env -f docker/compose.storage.yml up -d qdrant'
    check "db: $unknown: says how to recover"              out_has '`docker start qdrant` brings the old container back'
    check "db: $unknown: claims no change"                 bash -c '! grep -q "Manual update needed" "$0"' "$WORK/out"
    check "db: $unknown: exits 0"                          rc_is 0
done

# only the shared postgres exists: Authentik's is not mistaken for it
run update.sh STUB_CHANGED="docker/compose.auth.yml" STUB_CONTAINERS="postgres" STUB_STATUS_JSON="$NONE"
check "db: shared postgres does not count as authentik-postgres" bash -c '! positional up | grep -q . '

# GPU stacks are not applied through compose even when nothing is running.
run update.sh STUB_CHANGED="docker/compose.inference.yml docker/compose.training.yml" STUB_CONTAINERS="" STUB_RUNNING="" \
    STUB_STATUS_JSON="$NONE"
check "nothing existing: no up and no pull issued"         bash -c '! positional up | grep -q . && ! positional pull | grep -q .'
check "nothing existing: exits 0"                          rc_is 0

# Opt-in re-activation goes through the API, once, for the ACTIVE profile.
run update.sh STUB_CHANGED="docker/compose.inference.yml" STUB_CONTAINERS="$EXISTING" STUB_RUNNING="vllm-4gpu vllm-embed" \
    STUB_STATUS_JSON="$ACTIVE_HUIHUI" UPDATE_REACTIVATE_LOADOUT=1
check "reactivate: POSTs /activate for the active profile" posted inference-huihui-4gpu
check "reactivate: exactly one POST"                       bash -c '[ "$(wc -l < "$STUB_CURL_LOG")" = 1 ]'
check "reactivate: still no GPU up through compose"        bash -c '! gpu_up_issued'
run update.sh STUB_CHANGED="docker/compose.inference.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE" \
    UPDATE_REACTIVATE_LOADOUT=1
check "reactivate with no active loadout: no POST"         no_post
run update.sh STUB_CHANGED="docker/compose.inference.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$ACTIVE_4GPU" \
    UPDATE_REACTIVATE_LOADOUT=1 STUB_ACTIVATE_CODE=409
check "reactivate refused by the manager: exits non-zero"  rc_nonzero
check "reactivate refused: the reason is shown"            err_has 'stub answer'

# Errors are reported, not hidden, and the other stacks still update.
run update.sh STUB_CHANGED="docker/compose.webui.yml docker/compose.agentic.yml" STUB_CONTAINERS="$EXISTING" \
    STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.webui.yml"
check "failed up: exits non-zero"                          rc_nonzero
check "failed up: names the stack on stderr"               err_has 'compose.webui.yml: apply failed'
check "failed up: stub's own error text is not swallowed"  err_has 'stub: compose up failed'
check "failed up: the next stack was still applied"        up_names '^compose.agentic.yml'
run update.sh STUB_CHANGED="docker/compose.storage.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE" \
    STUB_FAIL="config:compose.storage.yml"
check "compose config failure: exits non-zero"             rc_nonzero
run update.sh STUB_CHANGED="docker/compose.webui.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE" \
    STUB_FAIL="pull:compose.webui.yml"
check "failed pull: exits non-zero"                        rc_nonzero
run update.sh STUB_CHANGED="ui/src/App.jsx" STUB_STATUS_JSON="$NONE" STUB_FAIL_UI=1
check "failed UI rebuild: exits non-zero"                  rc_nonzero

# Services that were never created are reported, not created.
run update.sh STUB_CHANGED="docker/compose.voice.yml" STUB_CONTAINERS="piper" STUB_STATUS_JSON="$NONE"
check "voice: only the existing piper is applied"          bash -c 'positional up | grep -Fxq "compose.voice.yml| piper"'
check "voice: whisper (GPU0) is not created"               bash -c '! gpu_up_issued'
check "voice: says what it skipped"                        out_has 'not created, so not started here'

# n8n's key file is never deleted (#134); a leftover .env line is only dropped
# when the key file holds a key.
n8n_env() { printf 'FOO=1\nN8N_ENCRYPTION_KEY=abc123\nBAR=2\nMCP_AUTH_TOKEN=%s\n' "$MCP_TOKEN_DEFAULT" > "$REPO/docker/.env"; }
n8n_clean() { rm -f "$REPO"/docker/.env.bak-* "$N8N_CONFIG_FILE"; seed_env; }
n8n_clean; n8n_env; printf '{"encryptionKey":"abc123"}' > "$N8N_CONFIG_FILE"; cp "$N8N_CONFIG_FILE" "$WORK/n8n.orig"
run update.sh STUB_STATUS_JSON="$NONE"
check "n8n: update.sh leaves /data/n8n/config in place"    cmp -s "$N8N_CONFIG_FILE" "$WORK/n8n.orig"
check "n8n: update.sh drops the stale .env line"           bash -c '! grep -q N8N_ENCRYPTION_KEY "$0"/docker/.env && grep -q "^FOO=1" "$0"/docker/.env' "$REPO"
check "n8n: update.sh backs the .env up first"             bash -c 'grep -q abc123 "$0"/docker/.env.bak-*' "$REPO"
n8n_clean; n8n_env
run update.sh STUB_STATUS_JSON="$NONE"
check "n8n: no key file: update.sh keeps the .env line"    bash -c 'grep -q "^N8N_ENCRYPTION_KEY=abc123" "$0"/docker/.env' "$REPO"
check "n8n: no key file: update.sh creates no key file"    bash -c '[ ! -e "$N8N_CONFIG_FILE" ]'
n8n_clean

# ── MCP_AUTH_TOKEN (#174): ensured before any stack is touched ────────────────
# init-secrets.sh is the real one; the temp docker/.env is the only file it can
# reach. A 64-hex token is what `openssl rand -hex 32` writes.
mcp_env()       { printf '%b' "$1" > "$REPO/docker/.env"; }
token_generated() { grep -Eq '^MCP_AUTH_TOKEN=[0-9a-f]{64}$' "$REPO/docker/.env"; }
dify_keys_generated() { [ "$(grep -Ec '^DIFY_(INNER_API|PLUGIN_DAEMON|SANDBOX_API)_KEY=[0-9a-f]{64}$' "$REPO/docker/.env")" = 3 ]; }
token_lines_is() { [ "$(grep -c '^MCP_AUTH_TOKEN=' "$REPO/docker/.env")" = "$1" ]; }
token_kept()    { grep -qx "MCP_AUTH_TOKEN=$MCP_TOKEN_DEFAULT" "$REPO/docker/.env"; }
# one token per MCP server (#215): all four, all different
server_tokens_generated() { [ "$(grep -E '^MCP_(FILESYSTEM|BROWSER|CODE_EXEC|FETCH)_TOKEN=[0-9a-f]{64}$' "$REPO/docker/.env" | cut -d= -f2 | sort -u | wc -l)" = 4 ]; }
# every compose up/pull saw a token, and there was at least one
stacks_saw_token() { [ -s "$STUB_TOKEN_LOG" ] && ! grep -q '^token:0' "$STUB_TOKEN_LOG"; }
env_unchanged() { cmp -s "$REPO/docker/.env" "$WORK/env.before"; }
touched_stack() { grep -Eq "^$1\|" < <(positional up) || grep -Eq "^$1\|" < <(positional pull); }
export -f touched_stack

# ── update.sh retries a failed run (#188) ─────────────────────────────────────
# The recorded commit is the last one applied without a failure. After a failed
# run (and a manual `git pull`, which makes BEFORE == AFTER) the next run still
# applies the changes; once it succeeds, the one after that has nothing to do.
echo "update.sh retry after a failed run"
state_is() { [ "$(cat "$UPDATE_STATE_FILE" 2>/dev/null)" = "$1" ]; }
no_compose_calls() { ! [ -s "$STUB_COMPOSE_LOG" ]; }
export -f no_compose_calls
run update.sh STUB_CHANGED="docker/compose.webui.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.webui.yml"
check "failed run: exits non-zero"                         rc_nonzero
check "failed run: not recorded as applied (start recorded)" state_is aaaaaaa1111
check "failed run: says it will be retried"                out_has 'retries these changes'
KEEP_STATE=1
run update.sh STUB_NO_PULL=1 STUB_CHANGED="docker/compose.webui.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.webui.yml"
check "retry that fails again: still non-zero"             rc_nonzero
check "retry that fails again: still tried the stack"      up_names '^compose.webui.yml\|'
check "retry that fails again: the old record is kept"     state_is aaaaaaa1111
run update.sh STUB_NO_PULL=1 STUB_CHANGED="docker/compose.webui.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "after a manual pull: not 'Already up to date'"      bash -c '! grep -q "Already up to date" "$WORK/out"'
check "after a manual pull: the failed stack is retried"   up_names '^compose.webui.yml\|'
check "after a manual pull: says the last run did not finish" out_has 'did not finish cleanly'
check "retry succeeded: exits 0"                           rc_is 0
check "retry succeeded: HEAD is recorded as applied"       state_is bbbbbbb2222
run update.sh STUB_NO_PULL=1 STUB_CHANGED="docker/compose.webui.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "recorded: now 'Already up to date'"                 out_has 'Already up to date'
check "recorded: no compose call at all"                   no_compose_calls
check "recorded: exits 0"                                  rc_is 0
# A normal pull-and-apply records HEAD; a vanished record is ignored.
KEEP_STATE=
run update.sh STUB_CHANGED="docker/compose.webui.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "success: HEAD is recorded as applied"               state_is bbbbbbb2222
printf 'deadbeef\n' > "$UPDATE_STATE_FILE"
KEEP_STATE=1
run update.sh STUB_NO_PULL=1 STUB_CATFILE_FAIL=1 STUB_CHANGED="docker/compose.webui.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "record not in the repo: warned and ignored"         out_has 'not in this repository'
check "record not in the repo: nothing to do"              no_compose_calls
KEEP_STATE=
run update.sh STUB_NO_PULL=1 STUB_CHANGED="docker/compose.webui.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "no record and no new commits: nothing to do"        no_compose_calls
check "no record and no new commits: records HEAD"         state_is bbbbbbb2222

# ── #405: a failed ghcr.io login, and a run cut short after `git pull` ───────
echo "ghcr.io login failure and an aborted first run (#405)"
ghcr_env() { seed_env; printf 'GHCR_USER=someone\nGHCR_TOKEN=ghp-stub-not-a-real-token\n' >> "$REPO/docker/.env"; }
ghcr_env
run start-all.sh STUB_LOGIN_FAIL=1 STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="" STUB_RUNNING=""
check "start-all, login fails: the login was tried"        grep -q '^docker login ghcr.io' "$STUB_DOCKER_LOG"
check "start-all, login fails: the storage stack starts"   up_names '^compose.storage.yml\|'
check "start-all, login fails: the web UI starts"          up_names '^compose.webui.yml\|'
check "start-all, login fails: the loadout is restored"    posted inference-huihui-4gpu
check "start-all, login fails: exits 0 (a warning only)"   rc_is 0
check "start-all, login fails: warns about it"             err_has 'ghcr.io login failed'
run update.sh STUB_LOGIN_FAIL=1 STUB_CHANGED="docker/compose.webui.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "update, login fails: the changed stack is applied"  up_names '^compose.webui.yml\|'
check "update, login fails: exits 0 (a warning only)"      rc_is 0
check "update, login fails: warns about it"                out_has 'ghcr.io login failed'
check "update, login fails: HEAD is recorded as applied"   state_is bbbbbbb2222
# First run ever (no state file), cut short right after the pull. The rerun
# (HEAD already at the pulled commit, so BEFORE == AFTER) must still apply it.
run update.sh STUB_LOGIN_KILL=1 STUB_CHANGED="docker/compose.webui.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "aborted first run: it was cut short before applying" bash -c '[ "$RC" != 0 ] && ! up_names "^compose.webui.yml\|"'
check "aborted first run: the pre-pull commit is recorded" state_is aaaaaaa1111
KEEP_STATE=1
run update.sh STUB_NO_PULL=1 STUB_CHANGED="docker/compose.webui.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "rerun after an aborted run: not 'Already up to date'" bash -c '! grep -q "Already up to date" "$WORK/out"'
check "rerun after an aborted run: the pulled change is applied" up_names '^compose.webui.yml\|'
check "rerun after an aborted run: exits 0"                rc_is 0
check "rerun after an aborted run: HEAD is recorded"       state_is bbbbbbb2222
KEEP_STATE=
seed_env

echo "update.sh MCP_AUTH_TOKEN"
CHANGED_MCP="docker/compose.agentic.yml docker/compose.webui.yml docker/compose.storage.yml docker/compose.voice.yml"
mcp_env 'FOO=1\nGHCR_USER=someone\n'
run update.sh STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "no token in docker/.env: update exits 0"            rc_is 0
check "no token: one is generated"                         token_generated
check "no token: the other keys are untouched"             grep -q '^FOO=1$' "$REPO/docker/.env"
check "no token: it is there before any stack is applied"  stacks_saw_token
check "no token: the MCP servers' stack is applied"        up_names '^compose.agentic.yml\|'
check "no token: the Dify keys (#244) are added too"       dify_keys_generated
check "no token: each MCP server gets its own (#215)"      server_tokens_generated
check "no token: open-webui's stack is applied"            up_names '^compose.webui.yml\|'
seed_env
run update.sh STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "token present: it is not rotated"                   token_kept
check "token present: exits 0"                             rc_is 0
check "token present: each MCP server gets its own (#215)" server_tokens_generated
check "upgrade: the shared token is not switched off"      bash -c '! grep -q "^MCP_ACCEPT_LEGACY_TOKEN=" "$0"' "$REPO/docker/.env"
check "upgrade: says the shared token still works"         out_has 'MCP_ACCEPT_LEGACY_TOKEN=0'
cp "$REPO/docker/.env" "$WORK/env.before"
run update.sh STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "second run: no MCP token is rotated"                env_unchanged
mcp_env 'MCP_AUTH_TOKEN=tok-keep\nMCP_FETCH_TOKEN=\nMCP_BROWSER_TOKEN=browser-keep-me\n'
run update.sh STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "server tokens: an existing one is never replaced"   grep -qx 'MCP_BROWSER_TOKEN=browser-keep-me' "$REPO/docker/.env"
check "server tokens: an empty one is filled in place"     bash -c '[ "$(grep -c "^MCP_FETCH_TOKEN=" "$0")" = 1 ] && grep -Eq "^MCP_FETCH_TOKEN=[0-9a-f]{64}$" "$0"' "$REPO/docker/.env"
check "server tokens: no value is printed"                 bash -c '! grep -qE "[0-9a-f]{64}|browser-keep-me|tok-keep" "$1" "$2"' _ "$WORK/out" "$WORK/err"
mcp_env 'FOO=1\nMCP_AUTH_TOKEN=\nBAR=2\n'
run update.sh STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "empty token: replaced by a generated one"           token_generated
check "empty token: still exactly one MCP_AUTH_TOKEN line" token_lines_is 1
check "empty token: neighbours are kept"                   bash -c 'grep -q "^FOO=1$" "$0" && grep -q "^BAR=2$" "$0"' "$REPO/docker/.env"
# The Dify keys (#244) ride along with the token: added when missing, never replaced,
# and failing to add them neither fails the run nor touches the token.
mcp_env 'MCP_AUTH_TOKEN=tok-keep\nDIFY_SANDBOX_API_KEY=sandbox-keep-me\n'
run update.sh STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "dify keys: an existing one is never replaced"       grep -qx 'DIFY_SANDBOX_API_KEY=sandbox-keep-me' "$REPO/docker/.env"
check "dify keys: the missing ones are generated"          bash -c 'grep -Eq "^DIFY_INNER_API_KEY=[0-9a-f]{64}$" "$0" && grep -Eq "^DIFY_PLUGIN_DAEMON_KEY=[0-9a-f]{64}$" "$0"' "$REPO/docker/.env"
check "dify keys: the token is untouched"                  grep -qx 'MCP_AUTH_TOKEN=tok-keep' "$REPO/docker/.env"
mcp_env 'MCP_AUTH_TOKEN=tok-keep\n'
run update.sh STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE" STUB_OPENSSL_FAIL=1
check "dify keys cannot be generated: the run still exits 0" rc_is 0
check "dify keys cannot be generated: says so"             out_has 'Dify keys could not be added'
check "server tokens cannot be generated: says so"         out_has 'per-server MCP tokens could not be added'
check "dify keys cannot be generated: MCP stacks still applied" up_names '^compose.agentic.yml\|'
# Cannot be ensured: the two consumer stacks are not applied, the rest still is.
rm -f "$REPO/docker/.env"
run update.sh STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "no docker/.env: exits non-zero"                     rc_nonzero
check "no docker/.env: the error names MCP_AUTH_TOKEN"     err_has 'MCP_AUTH_TOKEN could not be ensured'
check "no docker/.env: says how to fix it"                 err_has 'init-secrets.sh --ensure-mcp-token'
check "no docker/.env: compose.agentic.yml is not applied" bash -c '! touched_stack compose.agentic.yml'
check "no docker/.env: compose.webui.yml is not applied"   bash -c '! touched_stack compose.webui.yml'
check "no docker/.env: says the stacks were skipped"       out_has 'compose.agentic.yml: skipped'
check "no docker/.env: other stacks still update"          up_names '^compose.voice.yml\|.*piper'
mcp_env 'FOO=1\n'
cp "$REPO/docker/.env" "$WORK/env.before"
run update.sh STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE" STUB_OPENSSL_FAIL=1
check "token cannot be generated: exits non-zero"          rc_nonzero
check "token cannot be generated: docker/.env unchanged"   env_unchanged
check "token cannot be generated: MCP stacks not applied"  bash -c '! touched_stack compose.agentic.yml && ! touched_stack compose.webui.yml'
seed_env

# A token compose reads where the scripts do not (a second assignment, `KEY: value`) is
# set: nothing is written over it, and neither start nor update holds anything back (#525).
no_token_line() { ! grep -q '^MCP_AUTH_TOKEN=' "$REPO/docker/.env"; }
for shape in 'FOO="a" MCP_AUTH_TOKEN=tok-hidden' 'MCP_AUTH_TOKEN: tok-hidden'; do
    for script in start-all.sh update.sh; do
        mcp_env "$shape\n"; db_env >> "$REPO/docker/.env"   # postgres is in $EXISTING
        run "$script" STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_RUNNING="" STUB_STATUS_JSON="$NONE"
        what="$script, $shape"
        check "$what: exits 0"                              rc_is 0
        check "$what: the agentic stack is applied"         up_names '^compose.agentic.yml\|'
        check "$what: the web UI is applied"                up_names '^compose.webui.yml\|'
        check "$what: the line is kept as it was"           test "$(head -n 1 "$REPO/docker/.env")" = "$shape"
        check "$what: no second token is written"           no_token_line
        check "$what: warns, naming the line"               out_has 'MCP_AUTH_TOKEN is set for compose on line 1 of'
        check "$what: the value is not printed"             bash -c '! grep -q tok-hidden "$1" "$2"' _ "$WORK/out" "$WORK/err"
    done
    mcp_env "$shape\n"
    run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
    check "start-all, $shape: the MCP servers are started"  up_names '^compose.agentic.yml\| n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay$'
done
# Compose gets no token and a rewrite of the line would not do: a new last line is appended
# (compose takes it) and everything starts, the other lines byte-identical.
for shape in 'FOO="a" MCP_AUTH_TOKEN=' 'MCP_AUTH_TOKEN:' 'MCP_AUTH_TOKEN="" OTHER="v"' 'MCP_AUTH_TOKEN="" X="multi\nmore"'; do
    for script in start-all.sh update.sh; do
        mcp_env "$shape\n"; db_env >> "$REPO/docker/.env"   # postgres is in $EXISTING
        cp "$REPO/docker/.env" "$WORK/env.before"
        run "$script" STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_RUNNING="" STUB_STATUS_JSON="$NONE"
        what="$script, $shape"
        check "$what: exits 0"                              rc_is 0
        check "$what: the agentic stack is applied"         up_names '^compose.agentic.yml\|'
        check "$what: the web UI is applied"                up_names '^compose.webui.yml\|'
        check "$what: the earlier lines are byte-identical" bash -c 'head -c "$(stat -c %s "$0")" "$1" | cmp -s - "$0"' "$WORK/env.before" "$REPO/docker/.env"
        check "$what: a new token line follows them"        bash -c 'sed -n "$(($(wc -l < "$0") + 1))p" "$1" | grep -Eq "^MCP_AUTH_TOKEN=[0-9a-f]{64}$"' "$WORK/env.before" "$REPO/docker/.env"
    done
    mcp_env "$shape\n"
    run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
    check "start-all, $shape: the MCP servers are started"  up_names '^compose.agentic.yml\| n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay$'
done
# A quote that is never closed: compose cannot read the file, so nothing is started, and
# no message blames something else or says to run a flag that would refuse again.
no_rerun_advice() { ! grep -Eq -- 'openssl|not writable|--ensure-' "$WORK/out" "$WORK/err"; }
mcp_env 'FOO=1\nNOTE="fake-open\n'
cp "$REPO/docker/.env" "$WORK/env.before"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "start-all, unclosed quote: exits non-zero"           rc_nonzero
check "start-all, unclosed quote: nothing is started"       bash -c '! grep -q "|up|" "$STUB_COMPOSE_LOG"'
check "start-all, unclosed quote: says which line to edit"  err_has 'the quote opened on line 2 is never closed'
check "start-all, unclosed quote: no advice that cannot work" no_rerun_advice
check "start-all, unclosed quote: docker/.env unchanged"    env_unchanged
run update.sh STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "update, unclosed quote: exits non-zero"              rc_nonzero
check "update, unclosed quote: MCP stacks not applied"      bash -c '! touched_stack compose.agentic.yml && ! touched_stack compose.webui.yml'
for k in JUPYTER_TOKEN LANGFUSE_SALT WEBUI_ADMIN_PASSWORD; do
    check "update, unclosed quote: $k says to edit the line" out_has "$k could not be ensured.*edit the line of docker/.env named above"
done
check "update, unclosed quote: no advice that cannot work"  no_rerun_advice
seed_env

# ── LANGFUSE_SALT (#197): compose.storage.yml has no default for it ──────────
# Added by the real init-secrets.sh (temp docker/.env only) before the storage stack is
# touched; an existing value is never rotated; if it cannot be added the storage stack
# is skipped (update.sh) or nothing starts (start-all.sh).
echo "LANGFUSE_SALT"
ls_generated() { grep -Eq '^LANGFUSE_SALT=[0-9a-f]{64}$' "$REPO/docker/.env"; }
ls_kept()      { grep -qx 'LANGFUSE_SALT=salt-keep-me' "$REPO/docker/.env"; }
ls_lines_is()  { [ "$(grep -c '^LANGFUSE_SALT=' "$REPO/docker/.env")" = "$1" ]; }
ls_env()       { printf 'MCP_AUTH_TOKEN=%s\n%b' "$MCP_TOKEN_DEFAULT" "$1" > "$REPO/docker/.env"; }
seed_env
run update.sh STUB_CHANGED="docker/compose.storage.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "update: no salt: one is generated"                  ls_generated
check "update: no salt: the storage stack is applied"      up_names '^compose.storage.yml\|'
check "update: no salt: exits 0"                           rc_is 0
ls_env 'LANGFUSE_SALT=salt-keep-me\n'
run update.sh STUB_CHANGED="docker/compose.storage.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "update: salt present: never rotated"                ls_kept
ls_env 'FOO=1\nLANGFUSE_SALT=\nBAR=2\n'
run update.sh STUB_CHANGED="docker/compose.storage.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "update: empty salt: filled, still one line"         bash -c 'grep -Eq "^LANGFUSE_SALT=[0-9a-f]{64}$" "$0" && [ "$(grep -c ^LANGFUSE_SALT= "$0")" = 1 ] && grep -qx BAR=2 "$0"' "$REPO/docker/.env"
seed_env
run update.sh STUB_CHANGED="docker/compose.storage.yml docker/compose.voice.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE" STUB_OPENSSL_FAIL=1
check "update: cannot ensure: still exits 0 (only langfuse is affected)" rc_is 0
check "update: cannot ensure: warns that Langfuse will refuse to start" out_has 'LANGFUSE_SALT could not be ensured.*refuse to start'
check "update: cannot ensure: the storage stack is still applied" up_names '^compose.storage.yml\|'
check "update: cannot ensure: other stacks still update"   up_names '^compose.voice.yml\|.*piper'
seed_env
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "start-all: no salt: one is generated"               ls_generated
check "start-all: no salt: storage comes up after it"      up_names '^compose.storage.yml\|'
check "start-all: no salt: exits 0"                        rc_is 0
ls_env 'LANGFUSE_SALT=salt-keep-me\n'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "start-all: salt present: never rotated"             ls_kept
seed_env
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" STUB_OPENSSL_FAIL=1
check "start-all: cannot ensure: still exits 0"            rc_is 0
check "start-all: cannot ensure: says why"                 err_has 'LANGFUSE_SALT is missing from .*docker/.env and could not be added'
check "start-all: cannot ensure: the storage stack still starts" up_names '^compose.storage.yml\|'
seed_env

# ── start-all.sh ──────────────────────────────────────────────────────────────
echo "start-all.sh"
run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="" STUB_RUNNING=""
check "activates the persisted profile"                    posted inference-huihui-4gpu
check "does not force inference-4gpu"                      bash -c '! posted inference-4gpu'
check "exits 0"                                            rc_is 0
check "no GPU service is named on any up"                  bash -c '! gpu_up_issued'
check "no compose.inference.yml / studio.yml command at all" bash -c '! grep -Eq "compose\|compose\.(inference|studio)\.yml" "$STUB_COMPOSE_LOG"'
check "label-studio (CPU) still starts"                    up_names '^compose.training.yml\|.*label-studio'
check "whisper is not created when it does not exist"      bash -c '! positional up | grep -q whisper'
check "piper still starts"                                 up_names '^compose.voice.yml\|.*piper'
# #279: systemd ExecStop removes the caddy container; start-all must bring it back.
touch "$WORK/Caddyfile"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" CADDYFILE="$WORK/Caddyfile"
check "caddy: started when the Caddyfile is deployed"      up_names '^compose.caddy.yml\|'
check "caddy: started after the loadout manager (ai-loadout exists)" bash -c '
    awk -F"|" "\$3==\"up\"{print \$2}" "$STUB_COMPOSE_LOG" | grep -n . | grep -E "compose\.(loadout|caddy)\.yml" |
    awk -F: "{print \$2}" | tr "\n" " " | grep -q "^compose.loadout.yml compose.caddy.yml"'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" CADDYFILE="$WORK/no-such-Caddyfile"
check "caddy: not started before phase 13 deployed the Caddyfile" bash -c '! up_names "^compose.caddy.yml\|"'
check "caddy: says why"                                    out_has 'Caddy not started: .*no-such-Caddyfile is not deployed'
check "caddy: missing Caddyfile is not a failure"          rc_is 0
printf 'CADDY_ENABLED=false\n' >> "$REPO/docker/.env"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" CADDYFILE="$WORK/Caddyfile"
check "caddy: CADDY_ENABLED=false is respected"            bash -c '! up_names "^compose.caddy.yml\|"'
seed_env
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" CADDYFILE="$WORK/Caddyfile" STUB_FAIL="up:compose.caddy.yml"
check "caddy: a failed start is not fatal"                rc_is 0
check "caddy: a failed start is reported"                  out_has 'Caddy failed to start'

run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="whisper" STUB_RUNNING=""
check "whisper is never started here, even if its container exists (#250)" bash -c '! positional up | grep -q whisper'

# #279/#250: whisper is restored after a `down` only when the active loadout has it
# (it is in running_services), through the loadout manager, never through compose.
ACTIVE_4GPU_WHISPER='{"active_profile":"inference-4gpu","switching":false,"running_services":["vllm-4gpu","vllm-embed","whisper"],"gpus":[]}'
svc_posted() { grep -q "POST .*/api/services/$1/start\$" "$STUB_CURL_LOG"; }
export -f svc_posted
run start-all.sh STUB_STATUS_JSON="$ACTIVE_4GPU_WHISPER" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed"
check "whisper: in the loadout, no container: the manager creates it" svc_posted whisper-stt
check "whisper: in the loadout, no container: the loadout is not re-activated" bash -c '! grep -q "/activate/" "$STUB_CURL_LOG"'
check "whisper: in the loadout, no container: not created through compose" bash -c '! positional up | grep -q whisper'
check "whisper: in the loadout, no container: exits 0"     rc_is 0
check "whisper: in the loadout, no container: says what it did" out_has 'Whisper is in loadout .inference-4gpu. but has no container'
run start-all.sh STUB_STATUS_JSON="$ACTIVE_4GPU_WHISPER" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed" STUB_SERVICE_CODE=409
check "whisper: the manager refuses: exits non-zero"       rc_nonzero
check "whisper: the manager refuses: the reason is shown"  err_has 'stub service answer'
check "whisper: the manager refuses: the models are left running" bash -c '! grep -q "/activate/" "$STUB_CURL_LOG" && ! grep -Eq "^docker (rm|stop|restart|kill)" "$STUB_DOCKER_LOG"'
run start-all.sh STUB_STATUS_JSON="$ACTIVE_4GPU_WHISPER" STUB_CONTAINERS="vllm-4gpu vllm-embed whisper" STUB_RUNNING="vllm-4gpu vllm-embed"
check "whisper: in the loadout, stopped container: docker start whisper" grep -Fxq 'docker start whisper' "$STUB_DOCKER_LOG"
check "whisper: in the loadout, stopped container: no API call"  no_post
run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="vllm-huihui vllm-huihui-coder vllm-embed whisper" \
    STUB_RUNNING="vllm-huihui vllm-huihui-coder vllm-embed"
check "whisper: not in the loadout: its container is not started" bash -c '! grep -q "^docker start whisper" "$STUB_DOCKER_LOG"'
check "whisper: not in the loadout: the manager is not asked" bash -c '! svc_posted whisper-stt'
run start-all.sh STUB_STATUS_JSON="$ACTIVE_4GPU_WHISPER" STUB_CONTAINERS="" STUB_RUNNING=""
check "whisper: after a down (nothing left): the loadout is activated" posted inference-4gpu
check "whisper: after a down: no separate whisper start"   bash -c '! svc_posted whisper-stt && ! positional up | grep -q whisper'

# #407: the health check is the one next to the script, whatever the cwd.
printf '#!/usr/bin/env bash\necho stub-healthcheck-ran\n' > "$REPO/scripts/healthcheck.sh"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "healthcheck: runs the script next to start-all.sh"  grep -q '^stub-healthcheck-ran$' "$WORK/out"
printf '#!/usr/bin/env bash\nexit 0\n' > "$REPO/scripts/healthcheck.sh"

# #279: storage setup (sudo chown/chmod -R over /data/models) is deploy-time only.
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "storage: setup-storage-phase07.sh is not run at start" bash -c '! [ -s "$STUB_STORAGE_SETUP_LOG" ]'
check "storage: all directories present: no warning"       bash -c '! grep -q "Storage directories missing" "$WORK/out" "$WORK/err"'
rmdir "$WORK/data/models/whisper" "$WORK/data/n8n-files"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "storage: a missing directory is reported"           err_has 'Storage directories missing:.*/models/whisper.*/n8n-files|Storage directories missing:.*/n8n-files.*/models/whisper'
check "storage: says how to create them"                   err_has 'bash scripts/setup-storage-phase07.sh'
check "storage: a missing directory does not stop the start" bash -c '[ "$RC" = 0 ] && up_names "^compose.storage.yml\|"'
check "storage: a missing directory is not created at start" bash -c '[ ! -d "$0/models/whisper" ] && ! [ -s "$STUB_STORAGE_SETUP_LOG" ]' "$WORK/data"
mkdir -p "$WORK/data/models/whisper" "$WORK/data/n8n-files"

# The data-disk marker (mark-data-disk.sh): on the wrong disk no stack is started.
# shellcheck disable=SC2016  # the stub's own expansion
printf '#!/usr/bin/env bash\necho "hinted=${DATA_DISK_HINTED:-}"\n' > "$REPO/scripts/healthcheck.sh"
# findmnt: the storage root has a disk of its own; STUB_SYSDISK=1: it is a folder on
# the system disk. STUB_OPTIONS: the mount options.
mkdir -p "$WORK/disk-bin"
cat > "$WORK/disk-bin/findmnt" <<'EOF'
#!/usr/bin/env bash
case "$*" in
    *--fstab*) exit 1 ;;
    *OPTIONS*) echo "${STUB_OPTIONS:-rw,relatime}" ;;
    *) if [ -n "${STUB_SYSDISK:-}" ]; then echo /; else echo "${!#}"; fi ;;
esac
EOF
chmod +x "$WORK/disk-bin/findmnt"
OLD_PATH=$PATH; PATH="$WORK/disk-bin:$PATH"
run start-all.sh STUB_SYSDISK=1 STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "disk, a folder on the system disk: not a word"      bash -c '[ "$RC" = 0 ] && ! grep -qi "data.disk\|marker" "$0" "$1"' "$WORK/out" "$WORK/err"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "disk, never set: exit 0, the stacks start"          bash -c '[ "$RC" = 0 ] && up_names "^compose.storage.yml\|"'
check "disk, never set: one line says how to set it"       test "$(grep -c "Data disk: no marker is set for $WORK/data" "$WORK/out")" -eq 1
check "disk, never set: the health check will not repeat it" grep -qx "hinted=$WORK/data" "$WORK/out"
printf 'disk-id-1 %s\n' "$WORK/data" > "$REPO/scripts/.data-disk"
printf 'disk-id-1\n' > "$WORK/data/ai-workstation-data-disk"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "disk, set and present: exit 0, the stacks start"    bash -c '[ "$RC" = 0 ] && up_names "^compose.storage.yml\|"'
check "disk, set and present: not a word about it"         bash -c '! grep -qi "data.disk\|marker" "$0" "$1"' "$WORK/out" "$WORK/err"
# nothing_started: no compose call, no container removed or started, no loadout asked for
nothing_started() {
    ! grep -q '|up|' "$STUB_COMPOSE_LOG" && ! grep -Eq '^docker (rm|start|compose|login)' "$STUB_DOCKER_LOG" && no_post
}
disk_refused() { # disk_refused <what> <sentence>
    run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="" STUB_RUNNING=""
    check "disk, $1: exit 1"                               rc_nonzero
    check "disk, $1: says why"                             err_has "$2"
    check "disk, $1: nothing is started"                   nothing_started
}
rm "$WORK/data/ai-workstation-data-disk"
disk_refused "set and absent" "does not hold this machine's data-disk marker"
echo disk-id-2 > "$WORK/data/ai-workstation-data-disk"
disk_refused "another disk's marker" "holds the marker of another disk"
echo disk-id-1 > "$WORK/data/ai-workstation-data-disk"
export STUB_OPTIONS=ro,relatime
disk_refused "read-only" "is mounted read-only"
unset STUB_OPTIONS
if [ "$(id -u)" -ne 0 ]; then
    chmod 000 "$WORK/data/ai-workstation-data-disk"
    run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
    check "disk, unreadable marker: exit 0, the stacks start" bash -c '[ "$RC" = 0 ] && up_names "^compose.storage.yml\|"'
    check "disk, unreadable marker: says that it was not checked" grep -q "Data disk not checked" "$WORK/out"
fi
rm -f "$REPO/scripts/.data-disk" "$WORK/data/ai-workstation-data-disk"
printf '#!/usr/bin/env bash\nexit 0\n' > "$REPO/scripts/healthcheck.sh"
PATH=$OLD_PATH

# #279: no per-start --force-recreate; `up -d` recreates only what changed.
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "recreate: no --force-recreate on any up"            bash -c '! grep -q -- "--force-recreate" "$STUB_COMPOSE_LOG"'
check "recreate: n8n and the MCP servers: plain up -d"     grep -qx 'compose|compose.agentic.yml|up|-d n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay' "$STUB_COMPOSE_LOG"

# #233/#406: a database container is created when missing and started when stopped,
# never recreated, at a restart or a boot either.
ups_of() { grep "^compose|compose.$1.yml|up|" "$STUB_COMPOSE_LOG" | cut -d'|' -f4; }
export -f ups_of
has_up() { grep -qxF -- "$2" < <(ups_of "$1"); }
# every up that names a database service carries --no-recreate
dbs_never_recreated() {
    local db_ups
    db_ups=$(grep '|up|' "$STUB_COMPOSE_LOG" | grep -E ' (postgres|qdrant|dify-db)( |$)') || return 0
    ! grep -qv -- '--no-recreate' <<< "$db_ups"
}
no_bare_db_up() { ! grep -Eq '^compose\|compose\.(storage|auth)\.yml\|up\|-d( --[a-z-]+)*$' "$STUB_COMPOSE_LOG"; }
export -f dbs_never_recreated no_bare_db_up
# first install: nothing exists yet
check "db first install: postgres and qdrant are created (their init runs)" has_up storage '-d --no-recreate qdrant postgres'
check "db first install: authentik's postgres is created"  has_up auth '-d --no-recreate postgres'
check "db first install: minio runs after its init"        has_up storage '-d minio'
check "db first install: langfuse is started"              has_up storage '-d --no-deps langfuse'
check "db first install: redis is started"                 has_up auth '-d --no-deps redis'
check "db first install: authentik and worker are started" has_up auth '-d --no-deps authentik authentik-worker'
check "db first install: no database is recreated"         dbs_never_recreated
check "db first install: no up without a service list"     no_bare_db_up
check "db first install: no init container is named on an up" bash -c '! grep "|up|" "$STUB_COMPOSE_LOG" | grep -q init-permissions'
check "db first install: exits 0"                          rc_is 0
# restart / reboot: the containers are there (stopped)
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="postgres qdrant minio langfuse authentik authentik-postgres authentik-redis" STUB_RUNNING=""
check "db restart: existing databases are started with --no-recreate --no-deps" has_up storage '-d --no-recreate --no-deps qdrant postgres'
check "db restart: authentik's postgres too"               has_up auth '-d --no-recreate --no-deps postgres'
check "db restart: no database is recreated"               dbs_never_recreated
check "db restart: qdrant's init is not run under the existing container" bash -c '! ups_of storage | grep -q -- "-d --no-recreate qdrant"'
check "db restart: the other services are still applied"   has_up storage '-d --no-deps langfuse'
check "db restart: exits 0"                                rc_is 0
# one database missing, the other present
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="postgres" STUB_RUNNING=""
check "db mixed: the existing one is kept"                 has_up storage '-d --no-recreate --no-deps postgres'
check "db mixed: the missing one is created with its init" has_up storage '-d --no-recreate qdrant'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="postgres qdrant" STUB_RUNNING="" STUB_UNHEALTHY="postgres" DB_WAIT_TIMEOUT=4
check "db unhealthy: reported, exit non-zero"              bash -c '[ "$RC" != 0 ] && grep -q "postgres is not healthy yet" "$WORK/err"'
check "db unhealthy: the other stacks are still started"   up_names '^compose.webui.yml\|'
check "db unhealthy: langfuse, which needs it, is not"     bash -c '! positional up | grep -q " langfuse"'
check "db unhealthy: minio is still started"               has_up storage '-d minio'
check "db unhealthy: authentik is still started"           has_up auth '-d --no-deps authentik authentik-worker'
check "db unhealthy: named again in the summary"           err_has 'Unhealthy database\(s\): postgres\.'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="authentik-postgres" STUB_RUNNING="" STUB_UNHEALTHY="authentik-postgres" DB_WAIT_TIMEOUT=4
check "auth db unhealthy: exits non-zero and names it"     bash -c '[ "$RC" != 0 ] && grep -q "Authentik needs authentik-postgres, which is not healthy" "$WORK/err"'
check "auth db unhealthy: authentik and worker not started" bash -c '! positional up | grep "compose.auth.yml" | grep -q " authentik"'
check "auth db unhealthy: redis is"                        has_up auth '-d --no-deps redis'
check "auth db unhealthy: does not wait for Authentik"     bash -c '! grep -q "Waiting for Authentik" "$WORK/out"'
check "auth db unhealthy: the startup stops there"         bash -c '! positional up | grep -q "compose.webui.yml"'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.storage.yml"
check "storage up fails: exits non-zero at once"           bash -c '[ "$RC" != 0 ] && ! positional up | grep -q "compose.monitoring.yml"'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.auth.yml"
check "auth up fails: exits non-zero"                      rc_nonzero

run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="authentik-postgres authentik-redis" STUB_RUNNING="" STUB_UNHEALTHY="authentik-redis" DB_WAIT_TIMEOUT=4
check "auth redis unhealthy: exits non-zero and names it"  bash -c '[ "$RC" != 0 ] && grep -q "Authentik needs authentik-redis, which is not healthy" "$WORK/err"'
check "auth redis unhealthy: authentik and worker not started" bash -c '! positional up | grep "compose.auth.yml" | grep -q " authentik"'

# ── update.sh: databases and Redis first, what depends on them held back ──────
echo "update.sh and unhealthy databases"
STORAGE_C="langfuse minio qdrant postgres"
AUTH_C="authentik authentik-worker authentik-postgres authentik-redis"
DIFY_C="n8n dify-db dify-redis dify-api dify-worker dify-beat dify-plugin-daemon"
state_is() { [ "$(cat "$UPDATE_STATE_FILE" 2>/dev/null)" = "$1" ]; }
# named on any up, whatever the flags
upped_in() { grep -Eq "(^| )$2( |\$)" < <(ups_of "$1"); }
# line number of the first up in compose.auth.yml naming the service
auth_up_line() { grep -nE "^compose\|compose.auth.yml\|up\|.* $1( |\$)" "$STUB_COMPOSE_LOG" | head -n1 | cut -d: -f1; }
run_storage() { run update.sh STUB_CHANGED="docker/compose.storage.yml" STUB_CONTAINERS="$STORAGE_C" STUB_STATUS_JSON="$NONE" "$@"; }
run_auth() { run update.sh STUB_CHANGED="docker/compose.auth.yml" STUB_CONTAINERS="$AUTH_C" STUB_STATUS_JSON="$NONE" "$@"; }

run_storage
check "update, healthy: exits 0"                           rc_is 0
check "...langfuse is force-recreated"                     has_up storage '-d --force-recreate --no-deps langfuse'
check "...the databases are only started"                  has_up storage '-d --no-recreate --no-deps qdrant postgres'
check "...no database is recreated"                        dbs_never_recreated

run_storage STUB_UNHEALTHY=postgres DB_WAIT_TIMEOUT=4 STUB_RUNNING="$STORAGE_C"
check "update, unhealthy postgres: fails"                  rc_nonzero
check "...and names it"                                    err_has 'postgres is not healthy'
check "...langfuse is neither started nor recreated"       bash -c '! positional up | grep "compose.storage.yml" | grep -q langfuse'
check "...and the summary says so"                         err_has 'not applied: langfuse, which depends on postgres$'
check "...minio, which needs no database, is applied"      has_up storage '-d minio'
check "...no database is recreated"                        dbs_never_recreated
check "...the run is not recorded as applied"              state_is aaaaaaa1111
check "...langfuse stays in the record for the retry"      grep -qx 'compose.storage.yml langfuse' "$UPDATE_STATE_FILE.running"
KEEP_STATE=1
run_storage STUB_NO_PULL=1
KEEP_STATE=
check "update, retry once healthy: exits 0"                rc_is 0
check "...langfuse is applied then"                        has_up storage '-d --no-deps langfuse'
check "...and the run is recorded"                         state_is bbbbbbb2222

run_storage STUB_UNHEALTHY=qdrant DB_WAIT_TIMEOUT=4
check "update, unhealthy qdrant: fails"                    rc_nonzero
check "...langfuse, which does not need it, is applied"    upped_in storage langfuse
check "...nothing is reported as held back"                bash -c '! grep -q "which depends on" "$WORK/err"'

run_storage STUB_CRASHLOOP=postgres DB_WAIT_TIMEOUT=20
check "update, crash-looping postgres without a healthcheck: fails" rc_nonzero
check "...langfuse is left alone"                          bash -c '! positional up | grep "compose.storage.yml" | grep -q langfuse'
run_storage STUB_NO_HEALTHCHECK="postgres qdrant"
check "update, steady databases without a healthcheck: exits 0" rc_is 0
check "...langfuse is applied"                             upped_in storage langfuse
run_storage STUB_NO_INSPECT=postgres
check "update, postgres cannot be inspected: fails"        rc_nonzero
check "...says why"                                        err_has 'Cannot inspect the container postgres'
check "...langfuse is left alone"                          bash -c '! positional up | grep "compose.storage.yml" | grep -q langfuse'

run_auth
check "update auth, healthy: exits 0"                      rc_is 0
check "...redis is applied, recreating if it changed"      has_up auth '-d --no-deps redis'
check "...before authentik"                                test "$(auth_up_line redis)" -lt "$(auth_up_line authentik)"
check "...authentik and worker are applied"                has_up auth '-d --no-deps authentik authentik-worker'
run_auth STUB_UNHEALTHY=authentik-redis DB_WAIT_TIMEOUT=4
check "update, unhealthy authentik-redis: fails"           rc_nonzero
check "...authentik is not applied"                        bash -c '! positional up | grep "compose.auth.yml" | grep -q " authentik"'
check "...and the summary says so"                         eval 'err_has "not applied: authentik, which depends on authentik-redis$" && err_has "not applied: authentik-worker, which depends on authentik-redis$"'
run_auth STUB_UNHEALTHY=authentik-postgres DB_WAIT_TIMEOUT=4
check "update, unhealthy authentik-postgres: fails"        rc_nonzero
check "...authentik is not applied"                        bash -c '! positional up | grep "compose.auth.yml" | grep -q " authentik"'
check "...redis, which needs no database, is"              upped_in auth redis
check "...no database is recreated"                        dbs_never_recreated

for d in dify-db dify-redis; do
    run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$DIFY_C" STUB_RUNNING="$DIFY_C" \
        STUB_STATUS_JSON="$NONE" STUB_UNHEALTHY="$d" DB_WAIT_TIMEOUT=4
    check "update, unhealthy $d: fails"                    rc_nonzero
    check "...no Dify service that needs it is applied"    bash -c '! positional up | grep -Eq "dify-(api|worker|beat)( |$)"'
    check "...n8n is applied and force-recreated as before" has_up agentic '-d --force-recreate --no-deps n8n'
done
check "...the plugin daemon, which needs redis, is held"   bash -c '! positional up | grep -q "dify-plugin-daemon"'

# dify_run <containers> <running> [VAR=value ...]: an update of compose.agentic.yml
dify_run() {
    local have=$1 up=$2
    shift 2
    run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$have" STUB_RUNNING="$up" \
        STUB_STATUS_JSON="$NONE" "$@"
}
# the line number of the first up naming the service in compose.agentic.yml
agentic_up_line() { grep -nE "^compose\|compose.agentic.yml\|up\|.* $1( |\$)" "$STUB_COMPOSE_LOG" | head -n1 | cut -d: -f1; }
dify_applied() { local s; for s in dify-api dify-worker dify-beat; do upped_in agentic "$s" || return 1; done; }
dify_held() { ! grep -Eq "dify-(api|worker|beat|plugin-daemon)( |$)" < <(positional up); }
probed() { grep -q "^docker inspect .*State.Restarting.* $1\$" "$STUB_DOCKER_LOG"; }

dify_run "$DIFY_C" "$DIFY_C"
check "update, healthy Dify: exits 0"                      rc_is 0
check "...dify-api, dify-worker and dify-beat are applied" dify_applied
check "...after dify-db and dify-redis were looked at"     eval 'probed dify-db && probed dify-redis'

# a stopped one (Dify's are not boot-started) that a running service needs is started
NO_DB="n8n dify-redis dify-api dify-worker dify-beat"
dify_run "$DIFY_C" "$NO_DB"
check "update, dify-db stopped under a running Dify: exits 0" rc_is 0
check "...it is started, never recreated"                  has_up agentic '-d --no-recreate --no-deps dify-db'
check "...before dify-api"                                 eval 'test "$(agentic_up_line dify-db)" -lt "$(agentic_up_line dify-api)"'
check "...and waited for"                                  probed dify-db
check "...then Dify is applied"                            dify_applied
check "...the run says why it was started"                 out_has 'dify-db is stopped, but a service being applied depends on it'
check "...and does not say it is left stopped"             eval '! out_has "left stopped: .*dify-db"'
dify_run "$DIFY_C" "$NO_DB" STUB_UNHEALTHY=dify-db DB_WAIT_TIMEOUT=4
check "update, stopped dify-db that stays unhealthy: fails" rc_nonzero
check "...what needs it is not applied"                    dify_held
dify_run "$DIFY_C" "n8n dify-db dify-api dify-worker dify-beat"
check "update, dify-redis stopped under a running Dify: exits 0" rc_is 0
check "...it is started"                                   has_up agentic '-d --no-deps dify-redis'
check "...before dify-api"                                 eval 'test "$(agentic_up_line dify-redis)" -lt "$(agentic_up_line dify-api)"'
check "...and waited for"                                  probed dify-redis
dify_run "$DIFY_C dify-plugin-db-init" "n8n"
check "update, all of Dify stopped: exits 0"               rc_is 0
check "...nothing of it is started for its own sake"       eval '! grep -q dify < <(positional up)'

# partly stopped, with the plugin db job's container there: a one-shot counts as in
# use while anything of Dify runs, but by itself it gets no database started
PARTLY="$DIFY_C dify-plugin-db-init dify-init-permissions dify-sandbox dify-ssrf-proxy dify-web"
pulled() { grep -Eq "^compose\|compose.agentic.yml\|pull\|.* $1( |\$)" "$STUB_COMPOSE_LOG"; }
for only in dify-redis dify-sandbox dify-ssrf-proxy; do
    dify_run "$PARTLY" "n8n $only"
    check "update, only $only of Dify running: exits 0"    rc_is 0
    check "...dify-db is not started"                      eval '! upped_in agentic dify-db'
    check "...the plugin db job is not run"                eval '! upped_in agentic dify-plugin-db-init'
    check "...which it says, and why"                      out_has 'not run: dify-plugin-db-init, which needs dify-db'
    check "...its image is still pulled"                   pulled dify-plugin-db-init
    check "...$only is applied"                            upped_in agentic "$only"
    check "...and so is the job that needs no database"    upped_in agentic dify-init-permissions
done
# only through what is applied: dify-api stays stopped, so dify-web needs no database
dify_run "$PARTLY" "n8n dify-web"
check "update, dify-web over a stopped dify-api: exits 0"  rc_is 0
check "...neither dify-db nor dify-redis is started"       eval '! upped_in agentic dify-db && ! upped_in agentic dify-redis'
check "...dify-web is applied"                             upped_in agentic dify-web
check "...dify-api stays stopped"                          eval '! upped_in agentic dify-api'
web_only=${PARTLY/ dify-db / }
dify_run "$web_only" "n8n dify-web"
check "update, the same without a dify-db container: exits 0" rc_is 0
check "...dify-web is applied"                             upped_in agentic dify-web
# the same while dify-db is unhealthy: dify-web is not held back for it through the
# stopped dify-api, what needs it directly is
dify_run "$PARTLY" "n8n dify-db dify-redis dify-web dify-worker dify-beat" STUB_UNHEALTHY=dify-db DB_WAIT_TIMEOUT=4
check "update, unhealthy dify-db, stopped dify-api: exits 1" rc_is 1
check "...dify-web is applied"                             upped_in agentic dify-web
check "...and not listed as held back"                     eval '! err_has "not applied: dify-web"'
check "...dify-worker and dify-beat are held back"         eval '! upped_in agentic dify-worker && ! upped_in agentic dify-beat'
check "...and listed with dify-db"                         eval 'err_has "not applied: dify-worker, which depends on dify-db$" && err_has "not applied: dify-beat, which depends on dify-db$"'
check "...dify-api stays stopped"                          eval '! upped_in agentic dify-api'
# dify-beat has the database settings itself, not only through dify-api
dify_run "$DIFY_C" "n8n dify-redis dify-beat"
check "update, only dify-beat over a stopped dify-db: exits 0" rc_is 0
check "...dify-db is started"                              has_up agentic '-d --no-recreate --no-deps dify-db'
check "...dify-beat is applied"                            upped_in agentic dify-beat
check "...dify-api stays stopped"                          eval '! upped_in agentic dify-api'
# a running plugin daemon does need it, also when the exited job was pruned
dify_run "$DIFY_C" "n8n dify-redis dify-plugin-daemon"
check "update, plugin daemon running, dify-db stopped, job pruned: exits 0" rc_is 0
check "...dify-db is started"                              has_up agentic '-d --no-recreate --no-deps dify-db'
dify_run "$PARTLY" "n8n dify-redis dify-plugin-daemon"
check "update, plugin daemon running, job there: dify-db is started" has_up agentic '-d --no-recreate --no-deps dify-db'
check "...and the job is run"                              upped_in agentic dify-plugin-db-init

# one without a container is not created, so what needs it is held back
for d in dify-db dify-redis; do
    others=${DIFY_C/ $d/}
    dify_run "$others" "$others"
    check "update, $d has no container: fails"             rc_nonzero
    check "...says so, with the command to create it"      err_has "$d has no container, and update.sh does not create it .*compose.agentic.yml up -d --no-recreate $d"
    check "...it is not created"                           eval '! upped_in agentic '"$d"
    check "...what needs it is not applied"                dify_held
    check "...n8n is applied"                              upped_in agentic n8n
done
run_storage STUB_CONTAINERS="langfuse minio qdrant"
check "update, postgres has no container: fails"           rc_nonzero
check "...langfuse is left alone"                          eval '! upped_in storage langfuse'
check "...minio is applied"                                upped_in storage minio
check "...postgres is not created"                         eval '! upped_in storage postgres'

# each held back service is listed with what it needs, not with every unhealthy one
run_storage STUB_UNHEALTHY="postgres qdrant" DB_WAIT_TIMEOUT=4
check "update, postgres and qdrant unhealthy: both named"  eval 'err_has "postgres is not healthy" && err_has "qdrant is not healthy"'
check "...langfuse is held back for postgres only"         err_has 'not applied: langfuse, which depends on postgres$'
dify_run "$DIFY_C dify-plugin-db-init" "$DIFY_C" STUB_UNHEALTHY="dify-db dify-redis" DB_WAIT_TIMEOUT=4
check "...the plugin db job needs dify-db only"            err_has 'not applied: dify-plugin-db-init, which depends on dify-db$'
check "...dify-api needs both"                             err_has 'not applied: dify-api, which depends on dify-db, dify-redis$'

# ── #406: a loadout stopped for a driver update is restored once ─────────────
echo "start-all.sh resume marker (#406)"
RESUME="$REPO/scripts/.resume-loadout"
STOPPED='{"active_profile":null,"switching":false,"running_services":[],"last_switched":1700000000.25,"gpus":[]}'
marker() { printf '%s\n%s\n' "$1" "$2" > "$RESUME"; }
rm -f "$RESUME"
marker inference-huihui-4gpu 1700000000.25
run start-all.sh STUB_STATUS_JSON="$STOPPED" STUB_CONTAINERS="" STUB_RUNNING=""
check "resume: the recorded loadout is activated"          posted inference-huihui-4gpu
check "resume: exits 0"                                    rc_is 0
check "resume: says so"                                    out_has "Resuming 'inference-huihui-4gpu'"
check "resume: the marker is consumed"                     test ! -e "$RESUME"
run start-all.sh STUB_STATUS_JSON="$STOPPED" STUB_CONTAINERS="" STUB_RUNNING=""
check "resume: the next start activates nothing"           no_post
# the state file (manager's state.json) gives the same answer as /status
marker inference-4gpu 1700000000.25
echo '{"active_profile": null, "last_switched": 1700000000.25, "running_services": []}' > "$WORK/state.json"
run start-all.sh STUB_STATUS_FAIL=1 STUB_CONTAINERS="" STUB_RUNNING="" LOADOUT_STATE_FILE="$WORK/state.json"
check "resume: works from state.json too"                  posted inference-4gpu
# never activated through the manager (no last_switched)
marker inference-4gpu ""
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "resume: with no last_switched at all"               posted inference-4gpu
# the operator chose something afterwards
marker inference-huihui-4gpu 1700000000.25
run start-all.sh STUB_STATUS_JSON="$ACTIVE_4GPU" STUB_CONTAINERS="" STUB_RUNNING=""
check "resume: another active loadout wins"                bash -c 'grep -q "/activate/inference-4gpu$" "$STUB_CURL_LOG" && ! grep -q huihui "$STUB_CURL_LOG"'
check "resume: ...and the marker is dropped"               test ! -e "$RESUME"
marker inference-huihui-4gpu 1700000000.25
run start-all.sh STUB_STATUS_JSON="${STOPPED/1700000000.25/1700009999.5}" STUB_CONTAINERS="" STUB_RUNNING=""
check "resume: activated and stopped since: nothing is activated" no_post
check "resume: ...and the marker is dropped"               test ! -e "$RESUME"
marker inference-huihui-4gpu 1700000000.25
run start-all.sh STUB_STATUS_JSON='{"active_profile":"idle","switching":false,"running_services":[],"last_switched":1700000000.25,"gpus":[]}' STUB_CONTAINERS="" STUB_RUNNING=""
check "resume: 'idle' chosen since: nothing is activated"  no_post
marker inference-huihui-4gpu 1700000000.25
run start-all.sh STUB_STATUS_JSON="$STOPPED" STUB_CONTAINERS="" STUB_RUNNING="" STUB_ACTIVATE_CODE=409
check "resume refused: exits non-zero"                     rc_nonzero
check "resume refused: the marker is kept for the next start" test -e "$RESUME"
marker inference-huihui-4gpu 1700000000.25
run start-all.sh STUB_STATUS_FAIL=1 STUB_CONTAINERS="" STUB_RUNNING=""
check "resume: state unreadable: nothing activated, marker kept" bash -c '! [ -s "$STUB_CURL_LOG" ] && [ -e "$0" ]' "$RESUME"
# the operator pressed Stop afterwards (last_switched does not change then)
STOPPED_AGAIN="${STOPPED/\"gpus\"/\"last_stopped\":1700000500.5,\"gpus\"}"
marker inference-huihui-4gpu 1700000000.25
run start-all.sh STUB_STATUS_JSON="$STOPPED_AGAIN" STUB_CONTAINERS="" STUB_RUNNING=""
check "resume: a later Stop cancels it"                    bash -c '! [ -s "$STUB_CURL_LOG" ] && [ ! -e "$0" ]' "$RESUME"
printf 'inference-huihui-4gpu\n1700000000.25\n1700000500.5\n' > "$RESUME"
run start-all.sh STUB_STATUS_JSON="$STOPPED_AGAIN" STUB_CONTAINERS="" STUB_RUNNING=""
check "resume: a Stop from before the record does not"     posted inference-huihui-4gpu
# accepted, then the background switch fails
marker inference-huihui-4gpu 1700000000.25
run start-all.sh STUB_STATUS_JSON="$STOPPED" STUB_CONTAINERS="" STUB_RUNNING="" \
    STUB_AFTER_ACTIVATE_JSON='{"active_profile":null,"switching":false,"last_error":"stub: compose up failed"}'
check "resume failed switch: exits non-zero"               rc_nonzero
check "resume failed switch: says why and how to retry"    bash -c 'grep -q "stub: compose up failed" "$WORK/err" && grep -q "Retry now: .*/activate/inference-huihui-4gpu" "$WORK/err"'
check "resume failed switch: the record is kept"           test -e "$RESUME"
check "resume failed switch: one attempt in this start"    bash -c '[ "$(grep -c /activate/ "$STUB_CURL_LOG")" = 1 ]'
marker inference-huihui-4gpu 1700000000.25
SWITCHING='{"active_profile":null,"switching":true,"last_error":null}'
polls_at_most() { local n; n=$(grep -c '^status-poll' "$STUB_COMPOSE_LOG"); [ "$n" -ge 1 ] && [ "$n" -le "$1" ]; }
run start-all.sh STUB_STATUS_JSON="$STOPPED" STUB_CONTAINERS="" STUB_RUNNING="" LOADOUT_SWITCH_WAIT=1 \
    STUB_AFTER_ACTIVATE_JSON="$SWITCHING"
check "resume still switching: exits 0, record kept"       bash -c '[ "$RC" = 0 ] && [ -e "$0" ] && grep -q "has not finished" "$WORK/out"' "$RESUME"
check "resume: the other stacks start before the wait"     bash -c 'v=$(grep -n "compose.voice.yml|up" "$0" | head -n1 | cut -d: -f1); p=$(grep -n "^status-poll" "$0" | head -n1 | cut -d: -f1); [ -n "$v" ] && [ -n "$p" ] && [ "$v" -lt "$p" ]' "$STUB_COMPOSE_LOG"
# the wait is elapsed time, not a count of the 2 s sleeps: a slow /status must
# not stretch it (the unit's TimeoutStartSec)
marker inference-huihui-4gpu 1700000000.25
run start-all.sh STUB_STATUS_JSON="$STOPPED" STUB_CONTAINERS="" STUB_RUNNING="" LOADOUT_SWITCH_WAIT=4 \
    STUB_STATUS_DELAY=3 STUB_AFTER_ACTIVATE_JSON="$SWITCHING"
check "resume: a slow /status does not stretch the wait"   polls_at_most 2
marker inference-huihui-4gpu 1700000000.25
echo "LOADOUT_SWITCH_WAIT=1" >> "$REPO/docker/.env"
run start-all.sh STUB_STATUS_JSON="$STOPPED" STUB_CONTAINERS="" STUB_RUNNING="" \
    STUB_STATUS_DELAY=1 STUB_AFTER_ACTIVATE_JSON="$SWITCHING"
check "resume: LOADOUT_SWITCH_WAIT is read from docker/.env" polls_at_most 2
seed_env
# not a number of seconds: 120 with a warning, never "done" (that drops the record)
# and never its leading digits. The switch here finishes at the fourth poll, so a
# 2 s wait would not see it.
echo "LOADOUT_SWITCH_WAIT=2m" >> "$REPO/docker/.env"
marker inference-huihui-4gpu 1700000000.25
run start-all.sh STUB_STATUS_JSON="$STOPPED" STUB_CONTAINERS="" STUB_RUNNING="" \
    STUB_STATUS_DELAY=1 STUB_SWITCH_POLLS=4
check "resume: LOADOUT_SWITCH_WAIT=2m in .env: waits for the switch" \
    bash -c '[ "$RC" = 0 ] && [ ! -e "$0" ] && grep -q "is not a number of seconds" "$WORK/err"' "$RESUME"
seed_env
# `export` and spaces around `=` are read as compose reads them (#469): a value
# that is not a number shows it was read
for line in 'export LOADOUT_SWITCH_WAIT=2m' 'LOADOUT_SWITCH_WAIT = 2m' '  export  LOADOUT_SWITCH_WAIT =2m'; do
    echo "$line" >> "$REPO/docker/.env"
    marker inference-huihui-4gpu 1700000000.25
    run start-all.sh STUB_STATUS_JSON="$STOPPED" STUB_CONTAINERS="" STUB_RUNNING="" STUB_SWITCH_POLLS=2
    check "resume: '$line' in .env is read"  grep -q "LOADOUT_SWITCH_WAIT='2m' is not a number" "$WORK/err"
    seed_env
done
# The wait itself, on a clock that only the 2 s sleep moves (1 s a call here):
# the number of sleeps is the number of seconds waited, give or take the real one.
waits() { # <value> <seconds it must wait>
    local n
    n=$(LOADOUT_SWITCH_WAIT="$1" timeout 60 bash -c '
        source "$0"
        curl() { echo "{\"switching\":true}"; }
        n=0; sleep() { SECONDS=$((SECONDS + 1)); n=$((n + 1)); }
        rc=0; loadout_wait_switched x 2>/dev/null || rc=$?
        echo "$rc $n"' "$REPO/scripts/lib/loadout-state.sh")
    [ "${n% *}" = 2 ] && [ "${n#* }" -ge $(($2 - 1)) ] && [ "${n#* }" -le "$2" ] \
        || { echo "LOADOUT_SWITCH_WAIT=$1: rc and seconds waited: $n"; return 1; }
}
for pair in 2m:120 "5 min:120" 09x:120 :120 09:9 010:10 7:7 1234567:120; do
    check "switch wait '${pair%:*}' waits ${pair#*:} s and says not finished" waits "${pair%:*}" "${pair#*:}"
done
rm -f "$RESUME"

run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="vllm-huihui vllm-huihui-coder vllm-embed" \
    STUB_RUNNING="vllm-huihui vllm-huihui-coder vllm-embed"
check "loadout already running: it is not re-activated"    no_post
check "loadout already running: says so"                   out_has 'already running'

# Partly running (vllm-embed exited, the model is healthy): the healthy part must
# not be touched, so no whole-profile activation. Only the stopped container that
# exists is started, by name, with `docker start` (its own config).
run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="vllm-huihui vllm-huihui-coder vllm-embed" \
    STUB_RUNNING="vllm-huihui vllm-huihui-coder"
check "partly running: not re-activated"                   no_post
check "partly running: starts only the stopped container"  bash -c 'grep -Fxq "docker start vllm-embed" "$STUB_DOCKER_LOG" && [ "$(grep -c "^docker start" "$STUB_DOCKER_LOG")" = 1 ]'
check "partly running: nothing removed or recreated"       bash -c '! grep -Eq "^docker (rm|stop|restart|kill)" "$STUB_DOCKER_LOG" && ! gpu_up_issued'
check "partly running: exits 0 and says what it did"       bash -c '[ "$RC" = 0 ] && grep -q "partly running" "$WORK/out"'

# A service of the loadout that was opted out after it started stays down.
run start-all.sh STUB_STATUS_JSON='{"active_profile":"training-lora-image","switching":false,"running_services":["kohya","label-studio"],"last_error":null}' \
    STUB_CONTAINERS="kohya label-studio" STUB_RUNNING="kohya" DISABLED_SERVICES=label-studio
check "partly running, the rest opted out: not started, not re-activated" \
    bash -c '! grep -q "^docker start label-studio" "$STUB_DOCKER_LOG" && ! [ -s "$STUB_CURL_LOG" ]'
check "partly running, the rest opted out: exits 0 and says why" \
    bash -c '[ "$RC" = 0 ] && grep -q "label-studio is in DISABLED_SERVICES" "$WORK/out"'

run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="vllm-huihui" STUB_RUNNING="vllm-huihui"
check "partly running, no container for the rest: not re-activated" no_post
check "partly running, no container for the rest: exits non-zero"   rc_nonzero
check "partly running, no container for the rest: points at /activate" err_has 'POST .*/activate/inference-huihui-4gpu'

run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="vllm-huihui vllm-huihui-coder vllm-embed" \
    STUB_RUNNING="vllm-huihui vllm-huihui-coder" STUB_START_FAIL=vllm-embed
check "docker start fails: not re-activated, exits non-zero" bash -c '! [ -s "$STUB_CURL_LOG" ] && [ "$RC" != 0 ]'

run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="vllm-huihui vllm-huihui-coder vllm-embed" STUB_RUNNING=""
check "nothing of the loadout running (boot): activated"   posted inference-huihui-4gpu
check "nothing running: no docker start"                   bash -c '! grep -q "^docker start" "$STUB_DOCKER_LOG"'

echo '{"active_profile": "training-lora-image", "last_switched": 1.5, "running_services": ["kohya", "label-studio"]}' \
    > "$WORK/state.json"
run start-all.sh STUB_STATUS_FAIL=1 STUB_CONTAINERS="" STUB_RUNNING="" LOADOUT_STATE_FILE="$WORK/state.json"
check "API unreadable: falls back to state.json"           posted training-lora-image

run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "no profile set: activates nothing"                  no_post
check "no profile set: says nothing was started on the GPUs" out_has 'nothing started on the GPUs'
check "no profile set: exits 0"                            rc_is 0
check "no profile set: no GPU service on up"               bash -c '! gpu_up_issued'

run start-all.sh STUB_STATUS_FAIL=1 STUB_CONTAINERS="" STUB_RUNNING=""
check "no API and no state file: activates nothing"        no_post

run start-all.sh STUB_STATUS_JSON='{"active_profile":"idle","switching":false,"running_services":[],"gpus":[]}' \
    STUB_CONTAINERS="" STUB_RUNNING=""
check "idle profile: activates nothing"                    no_post

run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_ACTIVATE_CODE=409 STUB_CONTAINERS="" STUB_RUNNING=""
check "activation refused: exits non-zero"                 rc_nonzero
check "activation refused: reason is shown"                err_has 'stub answer'

# kohya's stale-image pre-flight must not kill a running training container.
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="kohya" STUB_RUNNING="kohya" STUB_KOHYA_IMAGE="ghcr.io/other/kohya:old"
check "kohya running, old image: docker rm -f kohya is not run" bash -c '! grep -q "^docker rm -f kohya" "$STUB_DOCKER_LOG"'
check "kohya running, old image: says it is left alone"    out_has 'kohya is running with an older image'
check "kohya running, old image: start-all still succeeds" rc_is 0
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="kohya" STUB_RUNNING="" STUB_KOHYA_IMAGE="ghcr.io/other/kohya:old"
check "kohya stopped, old image: it is removed as before"  grep -q '^docker rm -f kohya' "$STUB_DOCKER_LOG"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="kohya" STUB_RUNNING="kohya"
check "kohya running, current image: nothing is removed"   bash -c '! grep -q "^docker rm" "$STUB_DOCKER_LOG"'

# n8n: the key file survives (#134).
n8n_clean; n8n_env; printf '{"encryptionKey":"abc123"}' > "$N8N_CONFIG_FILE"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "n8n: start-all.sh leaves /data/n8n/config in place" cmp -s "$N8N_CONFIG_FILE" "$WORK/n8n.orig"
check "n8n: start-all.sh drops the stale .env line"        bash -c '! grep -q N8N_ENCRYPTION_KEY "$0"/docker/.env && grep -q "^BAR=2" "$0"/docker/.env' "$REPO"
check "n8n: start-all.sh backs the .env up first"          bash -c 'grep -q abc123 "$0"/docker/.env.bak-*' "$REPO"
n8n_clean; n8n_env; printf '{"encryptionKey":"different"}' > "$N8N_CONFIG_FILE"; cp "$N8N_CONFIG_FILE" "$WORK/n8n.orig"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "n8n: differing key: key file is still untouched"    cmp -s "$N8N_CONFIG_FILE" "$WORK/n8n.orig"
check "n8n: differing key: the difference is reported"     err_has 'DIFFERS'
n8n_clean; n8n_env
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "n8n: no key file: start-all.sh keeps the .env line" bash -c 'grep -q "^N8N_ENCRYPTION_KEY=abc123" "$0"/docker/.env' "$REPO"
check "n8n: no key file: start-all.sh still exits 0"       rc_is 0
n8n_clean

# ── DISABLED_SERVICES (#385): opted-out optional services are not started ────
echo "start-all.sh DISABLED_SERVICES"
named_up() { grep -Eq "^compose\|compose\.$1\.yml\|up\|.* $2( |$)" "$STUB_COMPOSE_LOG"; }
export -f named_up
ALL_OPTIONAL="langfuse label-studio mcp-filesystem mcp-fetch mcp-browser openhands"
seed_env
run start-all.sh STUB_STATUS_JSON="$NONE"
check "no setting: langfuse, label-studio, MCP and OpenHands start" \
    bash -c 'named_up storage langfuse && named_up training label-studio && named_up agentic mcp-browser && grep -q "^compose|compose.codegen.yml|up|" "$STUB_COMPOSE_LOG"'
for how in env dotenv; do
    seed_env
    if [ "$how" = env ]; then
        run start-all.sh STUB_STATUS_JSON="$NONE" DISABLED_SERVICES="$ALL_OPTIONAL"
    else
        printf 'DISABLED_SERVICES="%s"  # not on this host\n' "${ALL_OPTIONAL// /, }" >> "$REPO/docker/.env"
        run start-all.sh STUB_STATUS_JSON="$NONE"
    fi
    check "disabled ($how): none of them is named on an up" \
        bash -c '! grep "|up|" "$STUB_COMPOSE_LOG" | grep -Eq " (langfuse|label-studio|mcp-filesystem|mcp-fetch|mcp-browser|mcp-egress|mcp-relay|openhands)( |$)"'
    check "disabled ($how): the codegen stack is not brought up" bash -c '! grep -q "^compose|compose.codegen.yml|up|" "$STUB_COMPOSE_LOG"'
    check "disabled ($how): n8n, storage and the web UI still start" \
        bash -c 'named_up agentic n8n && named_up storage minio && grep -q "^compose|compose.webui.yml|up|" "$STUB_COMPOSE_LOG"'
    check "disabled ($how): nothing is stopped or removed" bash -c '! grep -Eq "^docker (rm|stop|kill)|compose.* (down|stop|rm)( |$)" "$STUB_DOCKER_LOG"'
    check "disabled ($how): exits 0"                       rc_is 0
done
seed_env
run start-all.sh STUB_STATUS_JSON="$NONE" DISABLED_SERVICES="mcp-fetch"
check "only mcp-fetch disabled: the browser keeps its relay and egress proxy" \
    up_names '^compose.agentic.yml\| n8n mcp-filesystem mcp-browser mcp-egress mcp-relay$'
seed_env
run start-all.sh STUB_STATUS_JSON="$NONE" DISABLED_SERVICES="langfuze n8n openhands"
check "unknown names are reported"                         err_has 'names no optional service: langfuze n8n'
check "unknown names: the rest of the list still applies"  bash -c '! grep -q "^compose|compose.codegen.yml|up|" "$STUB_COMPOSE_LOG" && named_up storage langfuse && named_up agentic n8n'

# MCP_AUTH_TOKEN (#174): a docker/.env that predates it must not send the MCP
# servers into a restart loop; if it cannot be fixed, nothing is started.
echo "start-all.sh MCP_AUTH_TOKEN"
mcp_env 'FOO=1\n'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "no token in docker/.env: start-all exits 0"         rc_is 0
check "no token: one is generated"                         token_generated
check "no token: the other keys are untouched"             grep -q '^FOO=1$' "$REPO/docker/.env"
check "no token: every stack was brought up after it"      stacks_saw_token
check "no token: the MCP servers are recreated"            up_names '^compose.agentic.yml\|.*mcp-filesystem mcp-fetch mcp-browser'
seed_env
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "token present: it is not rotated"                   token_kept
check "token present: says it is already set"              out_has 'already set'
check "token present: exits 0"                             rc_is 0
mcp_env 'MCP_AUTH_TOKEN=\nFOO=1\n'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "empty token: replaced by a generated one"           token_generated
check "empty token: still exactly one MCP_AUTH_TOKEN line" token_lines_is 1
rm -f "$REPO/docker/.env"
run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="" STUB_RUNNING=""
check "no docker/.env: exits non-zero"                     rc_nonzero
check "no docker/.env: says what is wrong, on stderr"      err_has 'MCP_AUTH_TOKEN is missing from .*docker/.env and could not be added'
check "no docker/.env: says how to fix it"                 err_has 'init-secrets.sh --ensure-mcp-token'
check "no docker/.env: no stack is touched"               bash -c '! [ -s "$STUB_COMPOSE_LOG" ]'
check "no docker/.env: nothing is removed"                 bash -c '! grep -q "^docker rm" "$STUB_DOCKER_LOG"'
check "no docker/.env: no loadout is activated"            no_post
mcp_env 'FOO=1\n'
cp "$REPO/docker/.env" "$WORK/env.before"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" STUB_OPENSSL_FAIL=1
check "token cannot be generated: exits non-zero"          rc_nonzero
check "token cannot be generated: docker/.env unchanged"   env_unchanged
check "token cannot be generated: no stack is touched"     bash -c '! [ -s "$STUB_COMPOSE_LOG" ]'
seed_env

# ── an incomplete docker/.env: stop before anything is written or started ─────
# A database that is already there needs its settings (lib/databases.sh).
echo "start-all.sh incomplete docker/.env"
ENVF="$REPO/docker/.env"
AK_DATA="$WORK/data/authentik/postgres"
ALL_DBS="postgres authentik-postgres dify-db"
MARK="ERROR: .*docker/\.env is incomplete"
# A file as init-secrets.sh orders it, as far as these settings go.
settings_file() { printf 'WEBUI_SECRET_KEY=fake\n'; db_env "$@"; printf 'HUGGINGFACE_TOKEN=\n'; }
# boot [VAR=value ...]: start-all.sh, with docker/.env as it is now remembered
boot() {
    if [ -e "$ENVF" ]; then cp "$ENVF" "$WORK/env.before"; else rm -f "$WORK/env.before"; fi
    run start-all.sh STUB_STATUS_JSON="$NONE" STUB_RUNNING="" "$@"
}
# nothing added, nothing created beside it, no compose call, nothing else done to Docker
as_it_was() {
    if [ -e "$WORK/env.before" ]; then cmp -s "$ENVF" "$WORK/env.before" || return 1
    else [ ! -e "$ENVF" ] || return 1; fi
    ! compgen -G "$ENVF.*" > /dev/null || return 1
}
untouched() {
    [ "$RC" != 0 ] && as_it_was && ! [ -s "$STUB_COMPOSE_LOG" ] && no_post \
        && ! grep -Eq '^docker (rm|start|stop|run|login|network) ' "$STUB_DOCKER_LOG"
}
# named <key...>: the settings the message lists are exactly these
named() {
    local want got
    want=$(printf '%s\n' "$@" | sort)
    got=$(sed -n 's/^    \([A-Z_]*\) (database: .*/\1/p' "$WORK/err" | sort)
    [ "$want" = "$got" ]
}
stops() { # <what> <key...>: the last boot stopped, naming exactly these
    local what=$1
    shift
    check "$what: stops; nothing written or started"  untouched
    check "$what: names $*"                           named "$@"
}
goes_on() { # <what>: the last boot ran through
    check "$1: goes on"  bash -c '[ "$RC" = 0 ] && grep -q "compose.storage.yml|up|" "$STUB_COMPOSE_LOG" && ! grep -q "is incomplete" "$WORK/err"'
}
PG_KEYS="POSTGRES_ADMIN_PASSWORD LANGFUSE_DB_PASSWORD"
AK_KEYS="AUTHENTIK_PG_PASSWORD AUTHENTIK_SECRET_KEY"
rm -f "$ENVF".*
rm -rf "$WORK/data/authentik"

# each stack on its own, as its container and as the data it keeps; an empty file
# shellcheck disable=SC2086  # one key per word
{
: > "$ENVF"; boot STUB_CONTAINERS="postgres"
stops "empty file, postgres container" $PG_KEYS
: > "$ENVF"; boot STUB_CONTAINERS="" STUB_VOLUMES="ai-storage_postgres-data"
stops "empty file, postgres volume only" $PG_KEYS
: > "$ENVF"; boot STUB_CONTAINERS="authentik-postgres"
stops "empty file, authentik-postgres container" $AK_KEYS
: > "$ENVF"; boot STUB_CONTAINERS="dify-db"
stops "empty file, dify-db container" DIFY_DB_PASSWORD
: > "$ENVF"; boot STUB_CONTAINERS="" STUB_VOLUMES="ai-agentic_dify-db-data"
stops "empty file, dify-db volume only" DIFY_DB_PASSWORD
: > "$ENVF"; boot STUB_CONTAINERS="$ALL_DBS"
stops "empty file, all three" $DB_KEYS
}
check "empty file: says what was done and how to get the file back" bash -c \
    'grep -q "Nothing was started and nothing was added to the file" "$WORK/err" \
     && grep -q "do not replace it" "$WORK/err" \
     && grep -qxF "    b=$WORK/data/backups/<date-time>/docker-env" "$WORK/err" \
     && grep -qxF "    (umask 077; sudo test -f \"\$b\" && sudo test -s \"\$b\" && { [ ! -f $0 ] || cp $0 $0.bak-before-restore-\$(date +%Y%m%d-%H%M%S); } && sudo cat \"\$b\" > $0)" "$WORK/err" \
     && grep -q "If the last .sudo cat. fails, the .bak-before-restore- copy" "$WORK/err" \
     && grep -q "Do not run init-secrets.sh" "$WORK/err"' "$ENVF"
check "empty file: Docker answered, and it does not say otherwise" bash -c '! grep -q "Docker did not say" "$WORK/err"'
printf '\0\0\0\0\0\0\0\0' > "$ENVF"; boot STUB_CONTAINERS="postgres"
stops "a file of NUL bytes" POSTGRES_ADMIN_PASSWORD LANGFUSE_DB_PASSWORD
rm -f "$ENVF"; boot STUB_CONTAINERS="postgres"
stops "no file, postgres there" POSTGRES_ADMIN_PASSWORD LANGFUSE_DB_PASSWORD
check "no file: says it is missing, not to make a new one" \
    bash -c 'grep -q "docker/\.env is missing" "$WORK/err" && ! grep -q "run: bash scripts/init-secrets.sh\|ensure-mcp-token" "$WORK/err"'

# Authentik's database is a directory: PostgreSQL has been in it, or not yet
mkdir -p "$AK_DATA"; : > "$ENVF"
boot STUB_CONTAINERS=""
check "authentik directory empty and readable (before the first start): not deployed" rc_is 0
: > "$AK_DATA/PG_VERSION"; : > "$ENVF"; boot STUB_CONTAINERS=""
# shellcheck disable=SC2086
stops "authentik directory with PG_VERSION" $AK_KEYS
: > "$ENVF"; boot STUB_CONTAINERS="" STORAGE_ROOT="$WORK/elsewhere"
# shellcheck disable=SC2086
stops "STORAGE_ROOT elsewhere, Authentik's database where compose mounts it" $AK_KEYS
rm -f "$AK_DATA/PG_VERSION"
if [ "$(id -u)" != 0 ]; then   # root can look into any directory
    for mode in 000 600 300; do   # unreadable and unsearchable, one of the two, the other
        chmod "$mode" "$AK_DATA"; : > "$ENVF"; boot STUB_CONTAINERS=""
        # shellcheck disable=SC2086
        stops "authentik directory that cannot be looked into (mode $mode)" $AK_KEYS
        chmod 755 "$AK_DATA"
    done
    chmod 000 "$AK_DATA"; { db_env; } > "$ENVF"; boot STUB_CONTAINERS=""
    goes_on "complete file, a directory that cannot be looked into"
    chmod 755 "$AK_DATA"
fi
rm -rf "$WORK/data/authentik"

# one setting missing or empty, the rest there
for key in $DB_KEYS; do
    settings_file "$key" > "$ENVF"; boot STUB_CONTAINERS="$ALL_DBS"
    stops "$key missing" "$key"
    for empty in '' '""' "''" '   '; do
        { settings_file "$key"; printf '%s=%s\n' "$key" "$empty"; } > "$ENVF"
        boot STUB_CONTAINERS="$ALL_DBS"
        stops "$key=$empty" "$key"
    done
done
check "no value of the file is printed"  bash -c '! grep -q fake-db-value "$WORK/out" "$WORK/err"'

# cut off in the middle of a line
settings_file > "$WORK/full"
cut_at() { # <text>: the file ends right after the first <text>
    local all
    all=$(cat "$WORK/full")
    printf '%s%s' "${all%%"$1"*}" "$1" > "$ENVF"
}
# shellcheck disable=SC2086
{
cut_at 'POSTGRES_ADMIN_PA';                   boot STUB_CONTAINERS="$ALL_DBS"
stops "cut inside a name" $DB_KEYS
cut_at 'POSTGRES_ADMIN_PASSWORD=';            boot STUB_CONTAINERS="$ALL_DBS"
stops "cut after the =" $DB_KEYS
cut_at 'LANGFUSE_DB_PASSWORD=fake-';          boot STUB_CONTAINERS="$ALL_DBS"
stops "cut inside a value" $AK_KEYS DIFY_DB_PASSWORD
}
cut_at 'AUTHENTIK_PG_PASSWORD=fake-';         boot STUB_CONTAINERS="postgres authentik-postgres"
stops "cut inside Authentik's database password" AUTHENTIK_SECRET_KEY
{ db_env AUTHENTIK_SECRET_KEY; printf 'AUTHENTIK_SECRET_KEY="fake-'; } > "$ENVF"
boot STUB_CONTAINERS="postgres"   # compose reads nothing from such a file
stops "cut inside a quoted value" POSTGRES_ADMIN_PASSWORD LANGFUSE_DB_PASSWORD
check "a quote that is never closed: says which line"  err_has 'quote opened on line 5 is never closed'
: > "$ENVF"; printf 'WEBUI_SECRET_KEY="fake-' > "$ENVF"; boot STUB_CONTAINERS=""
check "a quote that is never closed, nothing deployed: not called incomplete" \
    bash -c '! grep -q "is incomplete" "$WORK/err"'

# lines as compose reads them
all_as() { # <printf format with one %s for the name>
    local k
    for k in $DB_KEYS; do
        # shellcheck disable=SC2059
        printf "$1" "$k"
    done > "$ENVF"
    boot STUB_CONTAINERS="$ALL_DBS"
}
all_as '%s=v\r\n';                goes_on "CRLF"
all_as 'export %s="v w" # c\n';   goes_on "export, quotes, a comment"
all_as "  %s = 'v'\n";            goes_on "indented, spaces, single quotes"
all_as '%s: v\n';                 goes_on "KEY: value, which compose reads"
# shellcheck disable=SC2086
{
all_as '# %s=v\n';                stops "commented out" $DB_KEYS
all_as '%s=\r\n';                 stops "CRLF, empty" $DB_KEYS
}
{ db_env; echo 'POSTGRES_ADMIN_PASSWORD='; } > "$ENVF"; boot STUB_CONTAINERS="$ALL_DBS"
stops "the last of two lines is empty" POSTGRES_ADMIN_PASSWORD
{ echo 'POSTGRES_ADMIN_PASSWORD='; db_env; } > "$ENVF"; boot STUB_CONTAINERS="$ALL_DBS"
goes_on "the last of two lines has a value"
db_env POSTGRES_ADMIN_PASSWORD > "$ENVF"
boot STUB_CONTAINERS="$ALL_DBS" POSTGRES_ADMIN_PASSWORD=from-the-environment
goes_on "exported, as compose takes it"
db_env > "$ENVF"; boot STUB_CONTAINERS="$ALL_DBS" POSTGRES_ADMIN_PASSWORD=
stops "exported empty, which wins over the file" POSTGRES_ADMIN_PASSWORD

# a stack that is not there asks for nothing
settings_file DIFY_DB_PASSWORD > "$ENVF"; boot STUB_CONTAINERS="postgres authentik-postgres"
goes_on "no Dify"
settings_file AUTHENTIK_PG_PASSWORD AUTHENTIK_SECRET_KEY > "$ENVF"; boot STUB_CONTAINERS="postgres dify-db"
goes_on "no Authentik"
# shellcheck disable=SC2086
settings_file $PG_KEYS > "$ENVF"; boot STUB_CONTAINERS="authentik-postgres dify-db"
goes_on "no shared postgres"
: > "$ENVF"; boot STUB_CONTAINERS="postgres-exporter my-dify-db n8n" \
    STUB_VOLUMES="other_postgres-data ai-storage_postgres-data-old ai-agentic_dify-db-data2"
goes_on "only containers and volumes with other names"

# Langfuse opted out: its database password is not asked for
{ settings_file LANGFUSE_DB_PASSWORD; echo DISABLED_SERVICES=langfuse; } > "$ENVF"
boot STUB_CONTAINERS="postgres"
goes_on "Langfuse disabled, its password missing"
echo DISABLED_SERVICES=langfuse > "$ENVF"; boot STUB_CONTAINERS="postgres"
stops "Langfuse disabled, empty of the rest" POSTGRES_ADMIN_PASSWORD

# an older installation without what a script adds, and a first install
db_env > "$ENVF"; boot STUB_CONTAINERS="$ALL_DBS"
goes_on "old installation without the newer keys"
check "old installation: the newer keys are added as before" bash -c \
    'for k in MCP_AUTH_TOKEN JUPYTER_TOKEN WEBUI_ADMIN_PASSWORD LANGFUSE_SALT; do grep -q "^$k=." "$0" || exit 1; done' "$ENVF"
: > "$ENVF"; boot STUB_CONTAINERS=""
goes_on "first install, empty file and nothing deployed"
check "first install: the keys are added as before"  token_generated
rm -f "$ENVF"; boot STUB_CONTAINERS=""
check "first install, no file: the message as before"  err_has 'MCP_AUTH_TOKEN is missing from .*docker/.env and could not be added'

# Docker is asked only about an incomplete file; if it cannot say, stop
seed_env; boot STUB_CONTAINERS="$ALL_DBS" STUB_LIST_FAIL="volume"
goes_on "complete file: Docker is not asked"
check "complete file: no volume is listed"  bash -c '! grep -q "^docker volume" "$STUB_DOCKER_LOG"'
for what in ps volume; do
    : > "$ENVF"; boot STUB_CONTAINERS="" STUB_LIST_FAIL="$what"
    # shellcheck disable=SC2086
    stops "docker $what fails" $DB_KEYS
    check "docker $what fails: says so"  err_has 'Docker did not say which containers and volumes exist'
done

# an unfinished write has its own way back, which comes first
: > "$ENVF"; db_env > "$ENVF.bak-write-abc123"; cp "$ENVF" "$WORK/env.before"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$ALL_DBS"
check "unfinished write: stops"                 bash -c '[ "$RC" != 0 ] && ! [ -s "$STUB_COMPOSE_LOG" ] && cmp -s "$0" "$WORK/env.before"' "$ENVF"
check "unfinished write: says how to finish it" err_has '^ +test -s .*\.env\.bak-write-abc123.* && rm '
check "unfinished write: not the other advice"  bash -c '! grep -q "is incomplete" "$WORK/err"'
rm -f "$ENVF".bak-write-*
if [ "$(id -u)" != 0 ]; then   # an unreadable file is not an empty one
    seed_env; chmod 000 "$ENVF"; run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$ALL_DBS"
    check "unreadable file: stops as before, not as incomplete" \
        bash -c '[ "$RC" != 0 ] && ! [ -s "$STUB_COMPOSE_LOG" ] && ! grep -q "is incomplete" "$WORK/err"'
    chmod 600 "$ENVF"
fi
rm -f "$ENVF".* "$WORK/env.before"
seed_env

# ── restoring docker/.env: the printed command and the runbook's ─────────────
# Each is run as it stands, with only the run name filled in. sudo is a shell
# function here, so the real one is not reached.
echo "restoring docker/.env from a backup"
RR="$WORK/restore dir"   # with a space, as a checkout path may have
RENV="$RR/docker/.env"
mkdir -p "$RR/docker" "$RR/scripts" "$WORK/data/backups/good" "$WORK/data/backups/empty" \
    "$WORK/data/backups/no-docker-env"
printf '#!/usr/bin/env bash\nexit 0\n' > "$RR/scripts/start-all.sh"
db_env > "$WORK/data/backups/good/docker-env"
: > "$WORK/data/backups/empty/docker-env"
# shellcheck disable=SC2329  # called by the commands under test
sudo() {
    if [ "$1" = cat ] && [ -n "${STUB_CAT_FAIL:-}" ]; then printf 'cut'; return 1; fi
    "$@"
}
export -f sudo
: > "$RENV"
# shellcheck disable=SC2329  # the two functions are called by require_db_settings
(
    # shellcheck source=/dev/null
    source "$REPO/scripts/lib/databases.sh"
    service_disabled() { return 1; }
    docker() { [ "$1" != ps ] || echo postgres; }
    require_db_settings "$RENV"
) 2> "$WORK/message"
sed -n '/^    b=/,/^    (umask/p' "$WORK/message" > "$WORK/restore.printed"
awk '/^### `start-all.sh` says/ { s = 1 } s && /^```bash$/ { f = 1; next } f && /^```$/ { exit } f' \
    "$REAL_ROOT/docs/troubleshooting-runbook.md" | sed "s#/data/#$WORK/data/#g" > "$WORK/restore.runbook"
# restore <printed|runbook> <run> [first line for the shell]
restore() {
    ( cd "$RR" && bash -c "${3:-}
$(sed "s/<date-time>/$2/g" "$WORK/restore.$1")" ) 2>&1 | cat > "$WORK/out"
}
old_env() {
    rm -f "$RENV" "$RENV".bak-*
    printf 'WEBUI_SECRET_KEY=only-copy-of-this\n' > "$RENV"
    chmod 644 "$RENV"
    cp "$RENV" "$WORK/old.env"
}
kept() { cmp -s "$RENV" "$WORK/old.env"; }
copy_is_old() {
    local c=("$RENV".bak-before-restore-*)
    [ "${#c[@]}" = 1 ] && cmp -s "${c[0]}" "$WORK/old.env" && [ "$(stat -c %a "${c[0]}")" = 600 ]
}
restored() { cmp -s "$RENV" "$WORK/data/backups/good/docker-env"; }
for how in printed runbook; do
    for bad in mistyped no-docker-env empty; do
        old_env; restore "$how" "$bad"
        check "$how command, $bad run: the file is as it was"  kept
    done
    # pasted as it is: the shell reads <...> as a redirect, and the folder is left
    old_env; restore "$how" "<date-time>"
    check "$how command, run name not filled in: the file is as it was"  kept
    old_env; restore "$how" good
    check "$how command, good run: restored"                   restored
    check "$how command, good run: the old file kept, 0600"    copy_is_old
    rm -f "$RENV" "$RENV".bak-*; restore "$how" good
    check "$how command, no docker/.env: restored"             restored
    check "$how command, no docker/.env: made 0600"            bash -c '[ "$(stat -c %a "$0")" = 600 ]' "$RENV"
    # a full folder: not one byte can be written
    old_env; restore "$how" good 'exec > /dev/null 2>&1; ulimit -f 0'
    check "$how command, no room for the copy: the file is as it was"  kept
    check "$how command, no room for the copy: it was tried"   bash -c 'compgen -G "$0.bak-before-restore-*" > /dev/null' "$RENV"
    if [ "$(id -u)" != 0 ]; then   # root can write into any folder
        old_env; chmod 555 "$RR/docker"; restore "$how" good; chmod 755 "$RR/docker"
        check "$how command, read-only folder: the file is as it was"  kept
    fi
    old_env; restore "$how" good 'export STUB_CAT_FAIL=1'
    check "$how command, reading the copy fails half way: the old file is beside it"  copy_is_old
done
unset -f sudo
rm -rf "$RR"

# ── DIFY_AT_BOOT: the boot starts Dify only when asked ───────────────────────
echo "start-all.sh and update.sh DIFY_AT_BOOT"
# dify_env [value as written in docker/.env]; no argument: the line is absent
dify_env() { seed_env; [ $# -eq 0 ] || printf 'DIFY_AT_BOOT=%s\n' "$1" >> "$REPO/docker/.env"; }
DIFY_ALL=$(awk '/^services:/{s=1;next} /^[a-z]/{s=0} s && /^  dify-[a-z-]+:[[:space:]]*$/{gsub(/[: ]/,""); print}' \
    "$REPO/docker/compose.agentic.yml")
DIFY_HAVE="n8n dify-db dify-redis dify-api dify-worker dify-beat dify-web dify-plugin-daemon dify-sandbox dify-ssrf-proxy"
# a Dify service or container as an argument (not "dify" in a path)
no_dify_call() { ! grep -Eq '(^| )dify-' "$STUB_COMPOSE_LOG" "$STUB_DOCKER_LOG"; }
all_dify_upped() {
    local s
    [ "$(wc -w <<< "$DIFY_ALL")" -ge 11 ] || return 1
    for s in $DIFY_ALL; do upped_in agentic "$s" || { echo "not upped: $s"; return 1; }; done
}
# line in compose.log of the first up in compose.<file>.yml
first_up_line() { grep -nE "^compose\|compose\.$1\.yml\|up\|" "$STUB_COMPOSE_LOG" | head -n1 | cut -d: -f1; }
MCP_UP='-d n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay'

for value in unset false ' False ' '"FALSE"  # not here'; do
    if [ "$value" = unset ]; then dify_env; else dify_env "$value"; fi
    run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING=""
    check "off ($value): no docker call names Dify"         no_dify_call
    check "off ($value): exits 0, nothing on stderr about it" eval 'rc_is 0 && ! err_has "DIFY_AT_BOOT"'
    check "off ($value): n8n and the MCP servers start"     has_up agentic "$MCP_UP"
done

for value in true ' TRUE ' '"True"  # yes please' '" true "'; do
    dify_env "$value"
    run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
    check "on ($value): exits 0"                            rc_is 0
    check "on ($value): every Dify service is started"      all_dify_upped
done
check "on: a missing dify-db is created, not recreated"     has_up agentic '-d --no-recreate dify-db'
check "on: dify-redis is brought up"                        has_up agentic '-d --no-deps dify-redis'
check "on: both are waited for"                             eval 'probed dify-db && probed dify-redis'
check "on: dify-db before dify-api"                         eval 'test "$(agentic_up_line dify-db)" -lt "$(agentic_up_line dify-api)"'
check "on: dify-redis before dify-api"                      eval 'test "$(agentic_up_line dify-redis)" -lt "$(agentic_up_line dify-api)"'
check "on: n8n and the MCP servers start as before"         has_up agentic "$MCP_UP"
check "on: Dify starts after the voice stack"               eval 'test "$(first_up_line voice)" -lt "$(agentic_up_line dify-db)"'
check "on: no Dify up names another service"                eval '! ups_of agentic | grep dify- | grep -Eq "(^| )(n8n|mcp-)"'
check "on: no database is recreated"                        dbs_never_recreated
# restart / reboot: the containers are there, stopped
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING=""
check "on, reboot: dify-db is only started"                 has_up agentic '-d --no-recreate --no-deps dify-db'
check "on, reboot: every Dify service is started"           all_dify_upped
check "on, reboot: exits 0"                                 rc_is 0

for bad in dify-db dify-redis; do
    run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING="" STUB_UNHEALTHY="$bad" DB_WAIT_TIMEOUT=4
    check "on, unhealthy $bad: exits 1"                     rc_is 1
    check "on, unhealthy $bad: named"                       err_has "$bad is not healthy yet"
    check "...what needs it is not started"                 eval '! grep -Eq "(^| )dify-(api|worker|beat|web|plugin-daemon)( |$)" < <(ups_of agentic)'
    check "...and said so"                                  err_has "Not started: dify-web, which depends on $bad"
    check "...what does not need it is started"             eval 'upped_in agentic dify-sandbox && upped_in agentic dify-ssrf-proxy'
    check "...the other stacks were started"                eval 'up_names "^compose.webui.yml\|" && up_names "^compose.voice.yml\|.*piper" && has_up agentic "$MCP_UP"'
    check "...the run completes and says Dify is not up"    eval 'out_has "Startup Complete" && out_has "Running health check" && err_has "Dify is NOT fully running"'
    check "...the agentic stack is not blamed"              eval '! err_has "agentic stack .* is NOT running"'
    check "...no database is recreated"                     dbs_never_recreated
done

# a failed up (the database's, a later one, listing the services): reported, not fatal
for failing in STUB_FAIL_UP_SVC=dify-db STUB_FAIL_UP_SVC=dify-redis STUB_FAIL_UP_SVC=dify-api STUB_FAIL=config:compose.agentic.yml; do
    run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING="" "$failing"
    check "on, $failing: exits 1"                           rc_is 1
    check "...reported"                                     err_has 'Dify did not start completely'
    check "...the run completes"                            eval 'out_has "Startup Complete" && out_has "Running health check" && err_has "Dify is NOT fully running"'
    check "...the other stacks were started"                eval 'up_names "^compose.voice.yml\|.*piper" && has_up agentic "$MCP_UP"'
done

# an empty list of Dify services is a failure, never "the whole file"
no_match_fails() (
    docker() { echo "$*" >> "$WORK/nomatch.log"; echo n8n; }
    REPO_ROOT="$REPO"
    source "$REPO/scripts/lib/databases.sh"
    ! up_keeping_databases compose.agentic.yml dify- && ! grep -q ' up ' "$WORK/nomatch.log"
)
check "up_keeping_databases: a prefix matching nothing fails, starts nothing" no_match_fails

for value in yes 1 'tru' 'maybe-s3cret'; do
    dify_env "$value"
    run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING=""
    check "invalid ($value): says it is not understood"     err_has 'DIFY_AT_BOOT in docker/.env is not understood'
    check "invalid ($value): treated as off, exits 0"       eval 'no_dify_call && rc_is 0'
done
check "invalid: the value is not printed"                   eval '! out_has maybe-s3cret'

# update.sh starts Dify's stopped services exactly when the boot does
STOPPED_DIFY="n8n $DIFY"
dify_env true
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$STOPPED_DIFY" STUB_RUNNING="" STUB_STATUS_JSON="$NONE"
check "update, on, stopped Dify: exits 0"                   rc_is 0
check "...dify-db is started, never recreated"              has_up agentic '-d --no-recreate --no-deps dify-db'
check "...dify-redis is started"                            has_up agentic '-d --no-deps dify-redis'
for s in dify-api dify-worker dify-init-permissions dify-plugin-db-init; do
    check "...$s is applied"                                upped_in agentic "$s"
done
check "...nothing of Dify is left stopped"                  eval '! out_has "left stopped: .*dify"'
check "...no database is recreated"                         dbs_never_recreated
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="n8n" STUB_RUNNING="" STUB_STATUS_JSON="$NONE"
check "update, on, Dify never created: nothing of it is created" eval '! grep -q dify < <(positional up)'
check "boot_starts matches start-all.sh with DIFY_AT_BOOT=true" boot_parity
for value in false yes; do
    dify_env "$value"
    run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$STOPPED_DIFY" STUB_RUNNING="" STUB_STATUS_JSON="$NONE"
    check "update, $value, stopped Dify: left stopped"      eval 'rc_is 0 && ! dify_upped && out_has "left stopped: .*dify-api"'
    # before boot_parity, which runs start-all.sh and so replaces the output
    if [ "$value" = yes ]; then
        check "update, invalid value: says so"              err_has 'DIFY_AT_BOOT in docker/.env is not understood'
    fi
    check "boot_starts matches start-all.sh with DIFY_AT_BOOT=$value" boot_parity
done
dify_env false
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$STOPPED_DIFY" STUB_RUNNING="" STUB_STATUS_JSON="$NONE"
check "update, false: nothing said about the value"         eval '! out_has DIFY_AT_BOOT'
# off is not opted out: a running Dify is still updated
run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$STOPPED_DIFY" STUB_RUNNING="dify-db dify-redis dify-api" STUB_STATUS_JSON="$NONE"
check "update, false, running Dify: still applied"          upped_in agentic dify-api

# compose waits for health between the services of one up (--no-deps or not), so the
# whole step is time-limited. The limit is real time: these take a few seconds.
unit_limit=$(sed -n 's/^TimeoutStartSec=\([0-9]*\)$/\1/p' "$REAL_ROOT/configs/systemd/ai-workstation.service.in")
script_limit=$(sed -n 's/^UNIT_START_TIMEOUT=\([0-9]*\)$/\1/p' "$REAL_ROOT/scripts/start-all.sh")
check "UNIT_START_TIMEOUT is the unit's TimeoutStartSec"    eval '[ -n "$unit_limit" ] && [ "$script_limit" = "$unit_limit" ]'
# what compose was waiting on is gone (give the signal a moment)
hang_gone() {
    local pid i
    pid=$(cat "$WORK/hang.pid" 2>/dev/null) || return 1
    for i in 1 2 3 4 5 6 7 8 9 10; do
        kill -0 "$pid" 2>/dev/null || return 0
        command -p sleep 0.2
    done
    return 1
}
boot_went_on() { out_has "Running health check" && err_has "Dify is NOT fully running" && err_has "Startup finished with errors"; }

dify_env true
rm -f "$WORK/hang.pid"
began=$SECONDS
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING="" STUB_HANG_UP_SVC=dify-api DIFY_START_TIMEOUT=3
check "hanging up: cut off"                                 test $((SECONDS - began)) -lt 40
check "hanging up: exits 1"                                 rc_is 1
check "...says it did not start in time"                    err_has 'Dify did not start within 3s; it may still be starting'
check "...and that waiting services are not started"        err_has 'still waiting .* are NOT started'
check "...and what to run"                                  err_has 'bash scripts/start-all.sh'
check "...what compose was waiting on is stopped"           hang_gone
check "...the boot goes on to health check and summary"     boot_went_on

# the database wait counts too (DB_WAIT_TIMEOUT alone would allow an hour)
began=$SECONDS
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING="" STUB_UNHEALTHY=dify-db DB_WAIT_TIMEOUT=3600 DIFY_START_TIMEOUT=3
check "hanging database wait: cut off"                      test $((SECONDS - began)) -lt 40
check "hanging database wait: exits 1, says so"             eval 'rc_is 1 && err_has "Dify did not start within 3s"'
check "...the boot goes on to health check and summary"     boot_went_on

run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING=""
check "time limit: 300s at most by default"                 out_has 'Starting Dify \(DIFY_AT_BOOT=true, at most 300s\)'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING="" DIFY_START_TIMEOUT=5m
check "time limit: a bad DIFY_START_TIMEOUT is reported"    err_has 'DIFY_START_TIMEOUT is not a whole number'
check "...and 300s used"                                    out_has 'at most 300s'
# SECONDS from the environment stands for the time the script has already run
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING="" SECONDS=430
check "time limit: no more than the unit has left"          out_has 'at most (7[0-9]|80)s'
check "...and Dify is started"                              eval 'rc_is 0 && all_dify_upped'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING="" SECONDS=480
check "too little time left: Dify is not started"           no_dify_call
check "too little time left: exits 1, says so"              eval 'rc_is 1 && err_has "Dify not started: the start has taken"'
check "...and what to run"                                  err_has 'bash scripts/start-all.sh'
check "...the boot goes on to health check and summary"     boot_went_on

# a resumed loadout's switch is waited for, and its record dropped, before Dify
marker inference-huihui-4gpu 1700000000.25
run start-all.sh STUB_STATUS_JSON="$STOPPED" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING="" STUB_HANG_UP_SVC=dify-api DIFY_START_TIMEOUT=3
poll_line=$(grep -n '^status-poll' "$STUB_COMPOSE_LOG" | head -n1 | cut -d: -f1)
dify_line=$(agentic_up_line dify-db)
check "resume: the switch is waited for before Dify starts" eval '[ -n "$poll_line" ] && [ -n "$dify_line" ] && [ "$poll_line" -lt "$dify_line" ]'
check "resume: the record is gone although Dify hung"       test ! -e "$RESUME"

# Ctrl-C in a terminal: the step runs in timeout's own process group, so start-all.sh
# passes it on. `set -m` gives the script a group of its own, with SIGINT as a
# terminal would leave it.
rm -f "$WORK/hang.pid"
(
    set -m
    env PATH="$STUB:$PATH" STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING="" \
        STUB_HANG_UP_SVC=dify-api DIFY_START_TIMEOUT=30 \
        bash "$REPO/scripts/start-all.sh" > "$WORK/out" 2> "$WORK/err" < /dev/null &
    pid=$!
    for _ in $(seq 300); do [ -s "$WORK/hang.pid" ] && break; command -p sleep 0.1; done
    kill -INT -- "-$pid"
    rc=0
    wait "$pid" || rc=$?
    echo "$rc" > "$WORK/int.rc"
) 2> /dev/null
check "Ctrl-C during the Dify step: the script exits 130"   test "$(cat "$WORK/int.rc")" = 130
check "Ctrl-C: the step is stopped with it"                 hang_gone
check "Ctrl-C: it does not go on"                           eval '! out_has "Startup Complete"'

# a Dify name in DISABLED_SERVICES: not optional, so ignored by all three alike
for how in env dotenv; do
    dify_env true
    if [ "$how" = env ]; then off=(DISABLED_SERVICES=dify-web)
    else off=(); echo 'DISABLED_SERVICES=dify-web' >> "$REPO/docker/.env"; fi
    run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="$DIFY_HAVE" STUB_RUNNING="" ${off[@]+"${off[@]}"}
    check "disabled dify-web ($how): reported as not optional" err_has 'names no optional service: dify-web'
    check "disabled dify-web ($how): started all the same"  eval 'rc_is 0 && all_dify_upped'
    run update.sh STUB_CHANGED="docker/compose.agentic.yml" STUB_CONTAINERS="$STOPPED_DIFY dify-web" STUB_RUNNING="" STUB_STATUS_JSON="$NONE" ${off[@]+"${off[@]}"}
    check "disabled dify-web ($how): update.sh starts it too" upped_in agentic dify-web
done
check "disabled dify-web: boot_starts matches start-all.sh" boot_parity
seed_env

# ── deploy-phase03.sh ─────────────────────────────────────────────────────────
# A limit that is not a whole number: `[` failed, so the wait ended before its first look.
run start-all.sh STUB_STATUS_JSON="$NONE" AUTHENTIK_WAIT_TIMEOUT=60s
check "AUTHENTIK_WAIT_TIMEOUT=60s: a healthy Authentik passes" rc_is 0
check "...and the value is named"                          err_has "AUTHENTIK_WAIT_TIMEOUT '60s' is not a whole number of seconds; using 180"
run start-all.sh STUB_STATUS_JSON="$NONE" AUTHENTIK_WAIT_TIMEOUT=1.5 STUB_UNHEALTHY=authentik
check "AUTHENTIK_WAIT_TIMEOUT=1.5: waits the default"      err_has 'did not become healthy within 180s \(last status: unhealthy\)'
run start-all.sh STUB_STATUS_JSON="$NONE" AUTHENTIK_WAIT_TIMEOUT=' 010 ' STUB_UNHEALTHY=authentik
check "AUTHENTIK_WAIT_TIMEOUT=' 010 ': ten seconds"        err_has 'did not become healthy within 10s'

echo "start-all.sh agentic failure (#188)"
seed_env
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.agentic.yml"
check "agentic up fails: final exit is non-zero"           rc_nonzero
check "agentic up fails: reported on stderr"               err_has 'Agentic services .* failed to start'
check "agentic up fails: says the stack is not running"    err_has 'agentic stack .* is NOT running'
check "agentic up fails: the web UI stack was started"     up_names '^compose.webui.yml\|'
check "agentic up fails: codegen was still started"        up_names '^compose.codegen.yml\|'
check "agentic up fails: voice was still started"          up_names '^compose.voice.yml\|.*piper'
check "agentic up fails: the run still completed"          out_has 'Startup Complete'
run start-all.sh STUB_STATUS_JSON="$NONE"
check "agentic up works: exits 0"                          rc_is 0

# Docker below 28 refuses mcp-isolated (or ignores its setting), and compose creates the
# networks of every named service first: naming mcp-fetch or mcp-browser loses n8n too.
echo "start-all.sh with a Docker older than 28"
agentic_up() { grep -qxF "compose|compose.agentic.yml|up|-d $1" "$STUB_COMPOSE_LOG"; }
seed_env
for version in 27.5.1 26.1.4; do
    run start-all.sh STUB_STATUS_JSON="$NONE" STUB_DOCKER_VERSION="$version"
    check "Docker $version: only what needs no isolated network" agentic_up 'n8n mcp-filesystem'
    check "Docker $version: names what is left out and why"    err_has 'Not starting mcp-fetch and mcp-browser: Docker 28 or newer is needed'
    check "Docker $version: names the relay and proxy too"     err_has 'The same for mcp-egress and mcp-relay.*DISABLED_SERVICES'
    check "Docker $version: named again in the summary"        err_has 'mcp-fetch and mcp-browser: not started, because of the Docker version'
    check "Docker $version: exits non-zero"                    rc_nonzero
    check "Docker $version: does not say the stack is down"    bash -c '! grep -q "agentic stack .* is NOT running" "$0"' "$WORK/err"
    check "Docker $version: the rest is still started"         bash -c 'up_names "^compose.voice.yml\|.*piper" && up_names "^compose.webui.yml\|"'
done
asked() { [ "$(grep -c '^docker version' "$STUB_DOCKER_LOG")" = "$1" ]; }
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_DOCKER_VERSION=27.5.1
check "Docker 27: asked once, the answer is final"         asked 1
check "Docker 27, nothing running: says not starting"      bash -c '! grep -q "untouched" "$0"' "$WORK/err"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_DOCKER_VERSION=27.5.1 \
    STUB_CONTAINERS="mcp-fetch mcp-browser" STUB_RUNNING="mcp-browser"
check "Docker 27, one running: says it is left untouched"  err_has 'Leaving mcp-fetch and mcp-browser untouched, not started or recreated \(running now: mcp-browser\): Docker 28'
check "...not that it is not starting"                     bash -c '! grep -q "Not starting mcp" "$0"' "$WORK/err"
check "...in the summary too"                              err_has 'mcp-fetch and mcp-browser: left untouched, because of the Docker version'
check "...and it is not named on an up"                    agentic_up 'n8n mcp-filesystem'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_DOCKER_VERSION_FAILS=2
check "version unreadable twice: asked a third time"       asked 3
check "...then all of them are started"                    agentic_up 'n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay'
check "...and the start exits 0"                           rc_is 0
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_DOCKER_VERSION=
check "version unreadable: given up after five asks"       asked 5
check "version unreadable: they are left out"              agentic_up 'n8n mcp-filesystem'
check "version unreadable: says so"                        err_has 'could not be read'
check "version unreadable: exits non-zero"                 rc_nonzero
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_DOCKER_VERSION=28.0.0
check "Docker 28: all of them, as before"                  agentic_up 'n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay'
check "Docker 28: exits 0"                                 rc_is 0
echo "DISABLED_SERVICES=mcp-browser" >> "$REPO/docker/.env"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_DOCKER_VERSION=27.5.1
check "Docker 27, browser off: only mcp-fetch is named"    err_has 'Not starting mcp-fetch: Docker 28'
check "Docker 27, browser off: its relay is not started"   agentic_up 'n8n mcp-filesystem'
seed_env
echo "DISABLED_SERVICES=mcp-fetch,mcp-browser" >> "$REPO/docker/.env"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_DOCKER_VERSION=27.5.1
check "Docker 27, both off: exits 0"                       rc_is 0
check "Docker 27, both off: the version is not asked for"  bash -c '! grep -q "^docker version" "$STUB_DOCKER_LOG"'
check "Docker 27, both off: nothing is said about it"      bash -c '! grep -q "Docker 28" "$0"' "$WORK/err"
seed_env

# A retry starts what the record lists, container or not: the Docker check must count it.
echo "update.sh retry with a Docker older than 28"
seed_env
KEEP_STATE=1
listed() { rm -f "$UPDATE_STATE_FILE"; printf 'compose.agentic.yml %s\n' "$1" > "$RECORD"; }
retry() { run update.sh STUB_CONTAINERS="" STUB_RUNNING="" STUB_STATUS_JSON="$NONE" "$@"; }
no_up() { ! grep -q '|up|' "$STUB_COMPOSE_LOG"; }
listed mcp-fetch
retry STUB_DOCKER_VERSION=27.5.1
check "Docker 27, mcp-fetch listed, no container: stops"   rc_nonzero
check "...nothing is brought up"                           no_up
check "...says why"                                        err_has 'mcp-fetch and mcp-browser: Docker 28 or newer is needed'
check "...and where the list is"                           err_has "An unfinished run lists what to start again in $RECORD"
check "...the list is kept"                                grep -qx 'compose.agentic.yml mcp-fetch' "$RECORD"
retry STUB_DOCKER_VERSION=29.1.3
check "Docker 29: the retry does create it"                up_names '^compose.agentic.yml\|.*mcp-fetch'
echo "DISABLED_SERVICES=mcp-fetch,mcp-browser" >> "$REPO/docker/.env"
listed 'mcp-fetch off'
retry STUB_DOCKER_VERSION=27.5.1
check "listed as running although off: stops"              rc_nonzero
check "...and names only that one"                         bash -c 'grep -q "mcp-fetch: Docker 28" "$0" && ! grep -q mcp-browser "$0"' "$WORK/err"
listed mcp-fetch
retry STUB_DOCKER_VERSION=27.5.1
check "listed, opted out since: the update goes on"        rc_is 0
check "...without a word about Docker"                     bash -c '! grep -q "Docker 28" "$0" "$1"' "$WORK/out" "$WORK/err"
KEEP_STATE=
rm -f "$RECORD" "$UPDATE_STATE_FILE"
seed_env

echo "start-all.sh voice failure"
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.voice.yml"
check "voice up fails: final exit is non-zero"             rc_nonzero
check "voice up fails: reported on stderr"                 err_has 'Voice services .* failed to start'
check "voice up fails: named in the summary"               err_has 'voice services .* are NOT fully running'
check "voice up fails: no other stack is blamed"           bash -c '! grep -q "is NOT .*running" "$0"' "$WORK/err"
check "voice up fails: the run still completed"            out_has 'Startup Complete'
dify_env true
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_FAIL="up:compose.voice.yml"
check "voice up fails: Dify was still started"             up_names '^compose.agentic.yml\|.*dify-api'
seed_env

echo "deploy-phase05.sh MCP_AUTH_TOKEN (#188)"
mcp_env 'FOO=1\n'
run deploy-phase05.sh STUB_STATUS_JSON="$NONE"
check "no token in docker/.env: deploy exits 0"            rc_is 0
check "no token: one is generated"                         token_generated
check "no token: the other keys are untouched"             grep -q '^FOO=1$' "$REPO/docker/.env"
check "no token: open-webui's stack is brought up"         up_names '^compose.webui.yml\|'
check "no token: it was there when the stack came up"      stacks_saw_token
seed_env
run deploy-phase05.sh STUB_STATUS_JSON="$NONE"
check "token present: it is not rotated"                   token_kept
check "token present: exits 0"                             rc_is 0
P5="PHASE05_WEBUI_TIMEOUT=0 PHASE05_SEARXNG_TIMEOUT=0"
complete() { grep -q 'Deploy complete' "$WORK/out"; }
# shellcheck disable=SC2086  # P5 is two words on purpose
p5_down() { run deploy-phase05.sh STUB_STATUS_JSON="$NONE" $P5 STUB_URL_FAIL="$1"; }
p5_down ""
check "phase05, both answer: complete"                     complete
p5_down ":8080/"
check "phase05, SearXNG down: exits non-zero"              rc_nonzero
check "phase05, SearXNG down: named, Open WebUI is not"    err_has 'Phase 05 FAILED: not responding: searxng '
check "phase05, SearXNG down: not reported as complete"    bash -c '! grep -q "Deploy complete" "$WORK/out"'
p5_down ":3000/"
check "phase05, Open WebUI down: fails, names it"          bash -c '[ "$RC" != 0 ] && grep -q "not responding: open-webui (" "$WORK/err"'
check "phase05, Open WebUI down: SearXNG is still checked" out_has 'SearXNG running'
p5_down ":3000/|:8080/"
check "phase05, both down: names both"                     err_has 'not responding: open-webui searxng'
# a setting that is not a number: named once, and the message gives the script's own
# default (not the helpers' 300, not the raw value)
# warned <setting> <value> <default>: its warning, and no other one
warned() {
    [ "$(grep -c 'is not a whole number' "$WORK/err")" = 1 ] \
        && grep -qF "WARNING: $1 '$2' is not a whole number of seconds; using $3" "$WORK/err"
}
run deploy-phase05.sh STUB_STATUS_JSON="$NONE" PHASE05_WEBUI_TIMEOUT=60s PHASE05_SEARXNG_TIMEOUT=0 \
    STUB_URL_FAIL=":3000/"
check "phase05, timeout '60s': one warning, naming it"     warned PHASE05_WEBUI_TIMEOUT 60s 180
check "phase05, timeout '60s': waits and says the default" bash -c 'grep -qF "(up to 180s)" "$WORK/out" && grep -qF "Open WebUI not responding after 180s" "$WORK/out" "$WORK/err"'
rm -f "$REPO/docker/.env"
run deploy-phase05.sh STUB_STATUS_JSON="$NONE"
check "no docker/.env: exits non-zero"                     rc_nonzero
check "no docker/.env: the error names MCP_AUTH_TOKEN"     err_has 'MCP_AUTH_TOKEN is missing'
check "no docker/.env: open-webui is not started"          bash -c '! touched_stack compose.webui.yml'
seed_env

echo "deploy-phase03.sh"
run deploy-phase03.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="vllm-huihui vllm-huihui-coder vllm-embed" \
    STUB_RUNNING="vllm-huihui vllm-huihui-coder vllm-embed"
check "Huihui running: refuses (non-zero)"                 rc_nonzero
check "Huihui running: says another GPU loadout is active" out_has 'another GPU loadout is active'
check "Huihui running: no compose command at all"          bash -c '! [ -s "$STUB_COMPOSE_LOG" ]'
check "Huihui running: removes nothing"                    bash -c '! grep -q "^docker rm" "$STUB_DOCKER_LOG"'

run deploy-phase03.sh STUB_STATUS_JSON='{"active_profile":"training-lora-text","switching":false,"running_services":["axolotl"],"gpus":[]}' \
    STUB_CONTAINERS="" STUB_RUNNING=""
check "other profile active per API: refuses"              rc_nonzero

run deploy-phase03.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="vllm-pair-a" STUB_RUNNING="vllm-pair-a"
check "pair A running: refuses and does not remove it"     bash -c '[ "$RC" != 0 ] && ! grep -q "^docker rm" "$STUB_DOCKER_LOG"'

run deploy-phase03.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "nothing on the GPUs: exits 0"                       rc_is 0
check "nothing on the GPUs: starts vllm-4gpu and vllm-embed by name" \
    bash -c 'positional up | grep -Fxq "compose.inference.yml| vllm-4gpu vllm-embed"'
check "never passes --remove-orphans"                      bash -c '! grep -q -- "--remove-orphans" "$STUB_COMPOSE_LOG"'

run deploy-phase03.sh STUB_STATUS_JSON="$ACTIVE_4GPU" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed"
check "4gpu already serving: exits 0"                      rc_is 0
check "4gpu already serving: nothing recreated or removed" bash -c '! positional up | grep -q . && ! grep -q "^docker rm" "$STUB_DOCKER_LOG"'

check "4gpu already serving, config unchanged: no warning" bash -c '! grep -q WARNING "$WORK/err"'

run deploy-phase03.sh STUB_STATUS_JSON="$ACTIVE_4GPU" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed" \
    STUB_RUNNING_HASH=old STUB_WANT_HASH=new
check "stale running service: exits 0"                     rc_is 0
check "stale running service: warns for both, with the command" bash -c '[ "$(grep -c "WARNING: vllm-.* older compose config" "$WORK/err")" = 2 ] && grep -q "compose.inference.yml up -d vllm-4gpu" "$WORK/err"'
check "stale running service: still not recreated or removed" bash -c '! positional up | grep -q . && ! grep -q "^docker rm" "$STUB_DOCKER_LOG"'

run deploy-phase03.sh STUB_STATUS_FAIL=1 STUB_CONTAINERS="vllm-pair-a" STUB_RUNNING=""
check "stopped pair A shell is cleaned up"                 bash -c 'grep -q "^docker rm -f vllm-pair-a" "$STUB_DOCKER_LOG"'

# A model that never loads fails the deploy (#134). Timeouts are 0 so the stub
# curl is asked once and the script gives up at once.
P3A="PHASE03_MODEL_TIMEOUT=0"
P3B="PHASE03_EMBED_TIMEOUT=0"
run deploy-phase03.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" STUB_MODELS_FAIL="8002" $P3A $P3B
check "vllm-4gpu never loads: exits non-zero"              rc_nonzero
check "vllm-4gpu never loads: says which one, on stderr"   err_has 'vllm-4gpu is not serving'
check "vllm-4gpu never loads: does not print Deploy complete" bash -c '! grep -q "Deploy complete" "$WORK/out"'
check "vllm-4gpu never loads: the embed check still ran"   out_has 'vllm-embed ready'
check "vllm-4gpu never loads: containers are left running" bash -c '! grep -Eq "^docker (stop|rm|kill)" "$STUB_DOCKER_LOG"'
run deploy-phase03.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" STUB_MODELS_FAIL="8003" $P3A $P3B
check "vllm-embed never loads: exits non-zero"             rc_nonzero
check "vllm-embed never loads: says which one"             err_has 'vllm-embed is not serving'
run deploy-phase03.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" STUB_MODELS_FAIL="8002 8003" $P3A $P3B
check "both never load: exits non-zero and names both"     bash -c '[ "$RC" != 0 ] && grep -q "vllm-4gpu is not serving" "$WORK/err" && grep -q "vllm-embed is not serving" "$WORK/err"'
run deploy-phase03.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" $P3A $P3B
check "both serve: exits 0 and prints Deploy complete"     bash -c '[ "$RC" = 0 ] && grep -q "Deploy complete" "$WORK/out"'
# "60s" and "08" never compared as reached, so a model that does not load hung the deploy
run deploy-phase03.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" STUB_MODELS_FAIL="8002 8003" \
    PHASE03_MODEL_TIMEOUT=60s PHASE03_EMBED_TIMEOUT=08 timeout 60
check "timeouts '60s' and '08': the deploy ends and fails" rc_is 1
check "...'60s' is named, with the default used"           err_has "PHASE03_MODEL_TIMEOUT '60s' is not a whole number of seconds; using 900"
check "...'08' is eight seconds"                           err_has 'vllm-embed is not serving after 8s'

# ── deploy-phase04.sh (#406): ComfyUI takes GPU0, so only a loadout starts it ──
echo "deploy-phase04.sh"
run deploy-phase04.sh STUB_STATUS_JSON="$ACTIVE_4GPU" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed"
check "phase04: exits 0"                                   rc_is 0
check "phase04: rembg is started"                          bash -c 'positional up | grep -Fxq "compose.studio.yml| rembg"'
check "phase04: comfyui is not started"                    bash -c '! gpu_up_issued'
check "phase04: says how to get ComfyUI"                   out_has 'image-studio'
check "phase04: nothing is run inside comfyui"             bash -c '! grep -Eq "^docker (exec|restart) comfyui" "$STUB_DOCKER_LOG"'
run deploy-phase04.sh STUB_CONTAINERS="comfyui rembg" STUB_RUNNING="comfyui rembg"
check "phase04: ComfyUI running (image-studio): the Manager step runs" grep -q '^docker exec comfyui' "$STUB_DOCKER_LOG"
check "phase04: ...and comfyui is still not named on up"   bash -c '! gpu_up_issued'

# ── deploy-phase07.sh ─────────────────────────────────────────────────────────
echo "deploy-phase07.sh"
TRAINING_IMAGE='{"active_profile":"training-lora-image","switching":false,"running_services":["kohya"],"gpus":[]}'
jupyter_named() { grep -Eq '^compose.training.yml\|.*jupyterlab' < <(positional up); }
export -f jupyter_named
run deploy-phase07.sh STUB_STATUS_JSON="$ACTIVE_4GPU" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed"
check "4gpu holds GPU0: exits 0"                           rc_is 0
check "4gpu holds GPU0: jupyterlab is not started"         bash -c '! jupyter_named'
check "4gpu holds GPU0: label-studio still starts"         up_names '^compose.training.yml\|.*label-studio'
check "4gpu holds GPU0: says why and how to override"      out_has "holds GPU0.*|PHASE07_FORCE_JUPYTERLAB"
check "4gpu holds GPU0: no GPU service is named at all"    bash -c '! gpu_up_issued'
run deploy-phase07.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="" STUB_RUNNING=""
check "huihui holds GPU0: jupyterlab is not started"       bash -c '! jupyter_named'
run deploy-phase07.sh STUB_STATUS_JSON="$TRAINING_IMAGE" STUB_CONTAINERS="kohya" STUB_RUNNING="kohya"
check "training-lora-image leaves GPU0 free: jupyterlab starts" jupyter_named
run deploy-phase07.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "no loadout: jupyterlab starts"                      jupyter_named
run deploy-phase07.sh STUB_STATUS_JSON='{"active_profile":"idle","switching":false,"running_services":[],"gpus":[]}' STUB_CONTAINERS="" STUB_RUNNING=""
check "idle loadout: jupyterlab starts"                    jupyter_named
run deploy-phase07.sh STUB_STATUS_JSON='{"active_profile":"not-a-profile","switching":false,"running_services":[],"gpus":[]}' STUB_CONTAINERS="" STUB_RUNNING=""
check "unknown profile: refused (assume it holds GPU0)"    bash -c '! jupyter_named'
run deploy-phase07.sh STUB_STATUS_JSON='{"active_profile":"training-lora-image","switching":true,"running_services":[],"gpus":[]}' STUB_CONTAINERS="" STUB_RUNNING=""
check "switch in progress: refused"                        bash -c '! jupyter_named'
run deploy-phase07.sh STUB_STATUS_FAIL=1 STUB_CONTAINERS="" STUB_RUNNING=""
check "loadout state unreadable: refused"                  bash -c '! jupyter_named'
run deploy-phase07.sh STUB_STATUS_JSON="$ACTIVE_4GPU" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed" PHASE07_FORCE_JUPYTERLAB=1
check "PHASE07_FORCE_JUPYTERLAB=1 starts it anyway"        jupyter_named
run deploy-phase07.sh STUB_STATUS_JSON="$ACTIVE_4GPU" STUB_CONTAINERS="vllm-4gpu vllm-embed jupyterlab" STUB_RUNNING="vllm-4gpu vllm-embed jupyterlab"
check "jupyterlab already running: not recreated"          bash -c '! jupyter_named'
check "jupyterlab already running: says it is left as is"  out_has 'already running'

# ── JUPYTER_TOKEN: compose.training.yml has no default any more ───────────────
# Without the variable every compose command on that file fails (label-studio
# included), so update.sh / start-all.sh / deploy-phase07.sh add one first (the
# real init-secrets.sh, temp docker/.env only) and never rotate an existing one.
echo "JUPYTER_TOKEN"
jt_generated() { grep -Eq '^JUPYTER_TOKEN=[0-9a-f]{32}$' "$REPO/docker/.env"; }
jt_kept()      { grep -qx 'JUPYTER_TOKEN=tok-jupyter-keep' "$REPO/docker/.env"; }
jt_env()       { printf 'MCP_AUTH_TOKEN=%s\n%b' "$MCP_TOKEN_DEFAULT" "$1" > "$REPO/docker/.env"; }
seed_env
run update.sh STUB_CHANGED="docker/compose.training.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "update: no token: one is generated"                 jt_generated
check "update: no token: label-studio is still applied"    up_names '^compose.training.yml\|.*label-studio'
check "update: no token: exits 0"                          rc_is 0
jt_env 'JUPYTER_TOKEN=tok-jupyter-keep\n'
run update.sh STUB_CHANGED="docker/compose.training.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "update: token present: not rotated"                 jt_kept
check "update: token present: label-studio is applied"     up_names '^compose.training.yml\|.*label-studio'
seed_env
run update.sh STUB_CHANGED="docker/compose.training.yml docker/compose.storage.yml" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE" STUB_OPENSSL_FAIL=1
check "update: cannot ensure: still exits 0 (only jupyterlab is affected)" rc_is 0
check "update: cannot ensure: warns that JupyterLab will refuse to start" out_has 'JUPYTER_TOKEN could not be ensured.*refuse to start'
check "update: cannot ensure: the training stack is still applied" up_names '^compose.training.yml\|.*label-studio'
check "update: cannot ensure: other stacks still update"   up_names '^compose.storage.yml\|'
seed_env
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "start-all: no token: one is generated"              jt_generated
check "start-all: no token: label-studio starts"           up_names '^compose.training.yml\|.*label-studio'
jt_env 'JUPYTER_TOKEN=tok-jupyter-keep\n'
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "start-all: token present: not rotated"              jt_kept
seed_env
run start-all.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" STUB_OPENSSL_FAIL=1
check "start-all: cannot ensure: label-studio still starts" up_names '^compose.training.yml\|.*label-studio'
check "start-all: cannot ensure: says why"                 err_has 'JUPYTER_TOKEN is missing from .*docker/.env and could not be added'
check "start-all: cannot ensure: the rest still starts"    up_names '^compose.storage.yml\|'
seed_env
run deploy-phase07.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" PHASE07_TIMEOUT=1.5
check "phase07, two waits, timeout '1.5': one warning"     warned PHASE07_TIMEOUT 1.5 300
check "phase07, timeout '1.5': says the default"           out_has 'up to 300s each'
seed_env
run deploy-phase07.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "phase07: no token: one is generated"                jt_generated
check "phase07: no token: exits 0"                         rc_is 0
seed_env
run deploy-phase07.sh STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING="" STUB_OPENSSL_FAIL=1
check "phase07: cannot ensure: exits 0, label-studio still starts" bash -c '[ "$RC" = 0 ] && up_names "^compose.training.yml\|.*label-studio"'
check "phase07: cannot ensure: jupyterlab is not started"  bash -c '! jupyter_named'
check "phase07: cannot ensure: says why"                   out_has 'blocked: JUPYTER_TOKEN is not set'
run deploy-phase07.sh STUB_STATUS_JSON="$ACTIVE_4GPU" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed" PHASE07_FORCE_JUPYTERLAB=1 STUB_OPENSSL_FAIL=1
check "phase07: cannot ensure: PHASE07_FORCE_JUPYTERLAB does not override it" bash -c '! jupyter_named'
seed_env

# ── API key with enforcement on (#394) ────────────────────────────────────────
# The key is only in docker/.env (not exported) and the manager (stub) answers
# 401 to a POST without it. Every POST must carry it; none may put it on argv.
echo "API key from docker/.env (#394)"
KEY394="nk_stub394-not-a-real-key"
seed_auth_env() { seed_env; printf 'LOADOUT_REQUIRE_AUTH=true\nLOADOUT_API_KEY=%s\n' "$KEY394" >> "$REPO/docker/.env"; }
all_auth()   { grep -q . "$STUB_AUTH_LOG" && ! grep -qv ' auth=yes$' "$STUB_AUTH_LOG"; }
key_hidden() { ! grep -qF "$KEY394" "$WORK/out" "$WORK/err" "$STUB_DOCKER_LOG" "$STUB_COMPOSE_LOG" "$STUB_CURL_LOG"; }
export KEY394; export -f all_auth key_hidden
unset LOADOUT_API_KEY
seed_auth_env
run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="" STUB_RUNNING=""
check "start-all: /activate carries the key from docker/.env"     bash -c 'grep -qx "/activate/inference-huihui-4gpu auth=yes" "$STUB_AUTH_LOG" && all_auth'
check "start-all: the activation succeeds (no 401), exits 0"      bash -c '[ "$RC" = 0 ] && ! grep -q "HTTP 401" "$WORK/err"'
check "start-all: the key is never printed"                       key_hidden
check "start-all: the key is not on curl's command line"          bash -c '! grep -q KEY-ON-ARGV "$STUB_AUTH_LOG"'
run start-all.sh STUB_STATUS_JSON="$ACTIVE_4GPU_WHISPER" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed"
check "start-all: whisper start carries the key from docker/.env" bash -c 'grep -qx "/api/services/whisper-stt/start auth=yes" "$STUB_AUTH_LOG" && all_auth'
check "start-all: whisper start succeeds, exits 0"                rc_is 0
check "start-all: whisper: the key is never printed"              key_hidden
check "start-all: whisper: the key is not on argv"                bash -c '! grep -q KEY-ON-ARGV "$STUB_AUTH_LOG"'
run update.sh STUB_CHANGED="docker/compose.inference.yml" STUB_CONTAINERS="$EXISTING" STUB_RUNNING="vllm-4gpu vllm-embed" \
    STUB_STATUS_JSON="$ACTIVE_HUIHUI" UPDATE_REACTIVATE_LOADOUT=1
check "update: re-activation carries the key from docker/.env"    bash -c 'grep -qx "/activate/inference-huihui-4gpu auth=yes" "$STUB_AUTH_LOG" && all_auth'
check "update: re-activation succeeds, exits 0"                   rc_is 0
check "update: the key is never printed"                          key_hidden
check "update: the key is not on argv"                            bash -c '! grep -q KEY-ON-ARGV "$STUB_AUTH_LOG"'
# An exported key wins over docker/.env (a wrong one is sent, and refused).
run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="" STUB_RUNNING="" LOADOUT_API_KEY=nk_exported-other
check "start-all: an exported key is used instead of docker/.env" bash -c 'grep -qx "/activate/inference-huihui-4gpu auth=no" "$STUB_AUTH_LOG" && [ "$RC" != 0 ]'
# A key with a double quote and a backslash survives the curl config quoting.
KEY394='nk_q"uote\back'
seed_auth_env
run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="" STUB_RUNNING=""
check "start-all: a key with \" and \\ is sent intact"            bash -c 'grep -qx "/activate/inference-huihui-4gpu auth=yes" "$STUB_AUTH_LOG"'
KEY394="nk_stub394-not-a-real-key"
# Enforcement off and no key anywhere: no header, and nothing breaks.
seed_env
run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="" STUB_RUNNING=""
check "auth off, no key: start-all activates without a header"    bash -c 'grep -qx "/activate/inference-huihui-4gpu auth=no" "$STUB_AUTH_LOG" && [ "$RC" = 0 ]'
run start-all.sh STUB_STATUS_JSON="$ACTIVE_4GPU_WHISPER" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed"
check "auth off, no key: start-all starts whisper"                bash -c 'grep -qx "/api/services/whisper-stt/start auth=no" "$STUB_AUTH_LOG" && [ "$RC" = 0 ]'
run update.sh STUB_CHANGED="docker/compose.inference.yml" STUB_CONTAINERS="$EXISTING" STUB_RUNNING="vllm-4gpu vllm-embed" \
    STUB_STATUS_JSON="$ACTIVE_HUIHUI" UPDATE_REACTIVATE_LOADOUT=1
check "auth off, no key: update re-activates (pipefail-safe .env read)" bash -c 'grep -qx "/activate/inference-huihui-4gpu auth=no" "$STUB_AUTH_LOG" && [ "$RC" = 0 ]'
# Auth off with a key in docker/.env: still sent, still fine.
printf 'LOADOUT_API_KEY=%s\n' "$KEY394" >> "$REPO/docker/.env"
run start-all.sh STUB_STATUS_JSON="$ACTIVE_HUIHUI" STUB_CONTAINERS="" STUB_RUNNING=""
check "auth off, key in docker/.env: activation works"            bash -c 'grep -qx "/activate/inference-huihui-4gpu auth=yes" "$STUB_AUTH_LOG" && [ "$RC" = 0 ]'
seed_env

# ── a write of docker/.env that did not finish stops the run (#555 follow-up) ──
# The fake cat fails part-way through the copy over docker/.env, as a full disk
# does, so the recovery copy is kept and docker/.env is cut short. Without the
# stop, later steps (new processes) added new secrets to it and applied stacks.
echo "an unfinished write of docker/.env"
mkdir -p "$WORK/badcopy" "$WORK/badmktemp"
cat > "$WORK/badcopy/cat" <<EOF
#!/usr/bin/env bash
[[ "\$*" == *.bak-write-* ]] || exec "$(command -v cat)" "\$@"
head -c 5 "\$1"
exit 1
EOF
cat > "$WORK/badmktemp/mktemp" <<EOF
#!/usr/bin/env bash
[[ "\$*" != *.bak-n8n-* ]] || { echo "mktemp: failed to create file" >&2; exit 1; }
exec "$(command -v mktemp)" "\$@"
EOF
chmod +x "$WORK/badcopy/cat" "$WORK/badmktemp/mktemp"
BADCOPY="PATH=$WORK/badcopy:$STUB:$PATH"
env_clean()  { rm -f "$REPO"/docker/.env.bak-*; }
copies()     { compgen -G "$REPO/docker/.env.bak-write-*" | wc -l; }
# docker/.env is what the failed copy left: the first 5 bytes, nothing added since
left_cut()   { [ "$(cat "$REPO/docker/.env")" = "$1" ] && [ "$(copies)" = 1 ]; }
no_stack()   { ! grep -Eq '\|(up|pull)\|' "$STUB_COMPOSE_LOG"; }
# every key the pre-flight steps write, but the ones named
full_env() {
    local k
    printf 'FOO=1\n'
    for k in MCP_AUTH_TOKEN MCP_{FILESYSTEM,BROWSER,CODE_EXEC,FETCH}_TOKEN DIFY_INNER_API_KEY \
             DIFY_PLUGIN_DAEMON_KEY DIFY_SANDBOX_API_KEY DIFY_REDIS_PASSWORD DIFY_INIT_PASSWORD \
             JUPYTER_TOKEN LANGFUSE_SALT WEBUI_ADMIN_PASSWORD; do
        [[ " $* " == *" $k "* ]] || printf '%s=fake-not-a-secret\n' "$k"
    done
}

# the write fails in the first, a middle and the last pre-flight step
for missing in MCP_AUTH_TOKEN JUPYTER_TOKEN WEBUI_ADMIN_PASSWORD; do
    env_clean; full_env "$missing" > "$REPO/docker/.env"
    run update.sh "$BADCOPY" STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
    check "update, $missing write fails: exits non-zero"       rc_nonzero
    check "update, $missing: no stack is pulled or applied"    no_stack
    check "update, $missing: nothing added to the cut file"    left_cut "FOO=1"
    check "update, $missing: says it stopped"                  err_has 'Update stopped'
    check "update, $missing: says how to restore"              err_has '^ +test -s .*\.env\.bak-write-.* && rm '
    check "update, $missing: not recorded as applied"          state_is aaaaaaa1111
done
# the next run, with the copy still there: stops before the pull
cp "$REPO/docker/.env" "$WORK/env.before"
run update.sh STUB_CHANGED="$CHANGED_MCP" STUB_CONTAINERS="$EXISTING" STUB_STATUS_JSON="$NONE"
check "update, leftover copy: exits non-zero"                  rc_nonzero
check "update, leftover copy: nothing pulled or applied"       bash -c 'grep -q "nothing was pulled" "$WORK/err" && ! grep -q "Updated:" "$WORK/out"'
check "update, leftover copy: docker/.env as it was"           env_unchanged
check "update, leftover copy: names it and the restore"        err_has '^ +test -s .*\.env\.bak-write-.* && rm '
check "update, leftover copy: no value is printed"             bash -c '! grep -q fake-not-a-secret "$WORK/out" "$WORK/err"'
# a copy equal to docker/.env (run stopped after the copy) does not block
env_clean; full_env > "$REPO/docker/.env"; cp "$REPO/docker/.env" "$REPO/docker/.env.bak-write-same01"
run update.sh STUB_CHANGED="docker/compose.voice.yml" STUB_CONTAINERS="piper" STUB_STATUS_JSON="$NONE"
check "update, identical copy: exits 0, applies"               bash -c '[ "$RC" = 0 ] && grep -q "compose.voice.yml|up" "$STUB_COMPOSE_LOG"'
check "update, identical copy: removed"                        test "$(copies)" = 0

env_clean; full_env JUPYTER_TOKEN > "$REPO/docker/.env"
run start-all.sh "$BADCOPY" STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "start-all, write fails: exits non-zero, starts nothing" bash -c '[ "$RC" != 0 ] && ! grep -Eq "\|(up|pull)\|" "$STUB_COMPOSE_LOG"'
check "start-all: nothing added to the cut file"               left_cut "FOO=1"
env_clean; full_env JUPYTER_TOKEN > "$REPO/docker/.env"
run deploy-phase07.sh "$BADCOPY" STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "phase07, write fails: exits non-zero, starts nothing"   bash -c '[ "$RC" != 0 ] && ! grep -Eq "\|up\|" "$STUB_COMPOSE_LOG"'
check "phase07: nothing added to the cut file"                 left_cut "FOO=1"
env_clean; full_env WEBUI_ADMIN_PASSWORD > "$REPO/docker/.env"
run deploy-phase05.sh "$BADCOPY" STUB_STATUS_JSON="$NONE"
check "phase05, write fails: exits non-zero, starts nothing"   bash -c '[ "$RC" != 0 ] && ! grep -Eq "\|up\|" "$STUB_COMPOSE_LOG"'

# the n8n line cannot be removed (no file can be made): warned, the run goes on
env_clean; printf '{"encryptionKey":"abc123"}' > "$N8N_CONFIG_FILE"
for script in update.sh start-all.sh; do
    { full_env; echo N8N_ENCRYPTION_KEY=abc123; } > "$REPO/docker/.env"
    run "$script" PATH="$WORK/badmktemp:$STUB:$PATH" STUB_CHANGED="docker/compose.voice.yml" \
        STUB_CONTAINERS="piper" STUB_STATUS_JSON="$NONE"
    check "$script, n8n temp file fails: goes on and applies"  bash -c '[ "$RC" = 0 ] && grep -q "|up|" "$STUB_COMPOSE_LOG"'
    check "$script, n8n temp file fails: says the line stays"  err_has 'N8N_ENCRYPTION_KEY was not removed'
done
n8n_clean

# ── start-all.sh during a loadout switch (#405) ───────────────────────────────
# Recreating the manager mid-switch leaves the GPU stacks half switched.
echo "start-all.sh during a loadout switch"
seed_env
# line number of the manager's `up`, and of the first answer "no switch"
manager_line() { grep -n -m1 '^compose|compose.loadout.yml|up|' "$STUB_COMPOSE_LOG" | cut -d: -f1; }
idle_line()    { grep -n -m1 '^status-read|idle$' "$STUB_COMPOSE_LOG" | cut -d: -f1; }
manager_after_switch() { local u i; u=$(manager_line); i=$(idle_line); [ -n "$u" ] && [ -n "$i" ] && [ "$i" -lt "$u" ]; }
manager_up_args() { grep -qx "compose|compose.loadout.yml|up|$1" "$STUB_COMPOSE_LOG"; }
reads_before_manager() { [ "$(sed '/^compose|compose.loadout.yml|up|/q' "$STUB_COMPOSE_LOG" | grep -c '^status-read')" = "$1" ]; }
waiting_said() { out_has 'loadout switch is in progress'; }

for seq in "switching switching idle" "switching slow switching idle" "switching down idle" "slow switching idle"; do
    run start-all.sh STUB_STATUS_SEQ="$seq" STUB_STATUS_JSON="$ACTIVE_4GPU" \
        STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed"
    check "'$seq': the manager is recreated only after the switch"  manager_after_switch
    check "'$seq': an ordinary up, exit 0"                          eval 'manager_up_args -d && rc_is 0'
    check "'$seq': says it is waiting"                              waiting_said
done

# appliance mode answers /status only with the key, here from docker/.env
echo "LOADOUT_API_KEY=nk_start_all" >> "$REPO/docker/.env"
run start-all.sh STUB_STATUS_NEEDS_KEY=1 STUB_STATUS_SEQ="switching switching idle" STUB_STATUS_JSON="$ACTIVE_4GPU" \
    STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed"
check "appliance mode: the manager is recreated only after the switch" manager_after_switch
check "appliance mode: exit 0, the key never printed"              eval 'rc_is 0 && ! out_has nk_start_all'
seed_env

# a switch that outlasts the limit: the manager is left alone, the rest still starts
run start-all.sh STUB_STATUS_SEQ="switching" STUB_CONTAINERS="" STUB_RUNNING="" DEPLOY_UI_SWITCH_WAIT=10
check "switch that does not end: the manager is not recreated"     manager_up_args '-d --no-recreate'
check "switch that does not end: says so, and what to run"         eval 'err_has "has not finished after 10s" && err_has "bash scripts/start-all.sh"'
check "switch that does not end: what to do for a failed boot"     err_has 'sudo systemctl start ai-workstation'
check "switch that does not end: nothing started on the GPUs"      eval 'no_post && ! gpu_up_issued'
check "switch that does not end: the other stacks still start"     up_names '^compose.webui.yml'
check "switch that does not end: exits 1, in the summary too"      eval 'rc_is 1 && err_has "Loadout Manager was not recreated"'

# the boot unit's time limit caps the wait; SECONDS stands for the time already run
for pair in "350 10" "500 0"; do
    run start-all.sh STUB_STATUS_SEQ="switching" STUB_CONTAINERS="" STUB_RUNNING="" SECONDS="${pair% *}"
    check "${pair% *}s into the start: waits no more than ${pair#* }s more" \
        err_has "has not finished after ([0-9]|${pair#* })s"
    check "${pair% *}s into the start: the manager is not recreated" manager_up_args '-d --no-recreate'
done
run start-all.sh STUB_STATUS_SEQ="switching" STUB_CONTAINERS="" STUB_RUNNING=""
check "default: never more than the unit leaves (360s)"            err_has 'has not finished after (3[0-5][0-9]|360)s'

# the manager stops answering mid-switch: state.json names a loadout but never a
# switch, so neither the manager nor a container of it is touched
echo '{"active_profile": "inference-4gpu", "running_services": ["vllm-4gpu", "vllm-embed"]}' > "$WORK/state.json"
run start-all.sh STUB_STATUS_SEQ="switching down" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="" \
    DEPLOY_UI_SWITCH_WAIT=15 LOADOUT_STATE_FILE="$WORK/state.json"
check "gone mid-switch: the manager is not recreated"              manager_up_args '-d --no-recreate'
check "gone mid-switch: says it stopped answering"                 err_has 'stopped answering during a loadout switch'
check "gone mid-switch: no activation, no docker start"            eval 'no_post && ! grep -q "^docker start" "$STUB_DOCKER_LOG"'

# nothing to wait for: down or never installed (refused), or hung from the start
for pair in "down 1" "slow 3"; do
    run start-all.sh STUB_STATUS_SEQ="${pair% *}" STUB_CONTAINERS="" STUB_RUNNING=""
    check "manager ${pair% *}: ${pair#* } read(s), then it is started"  reads_before_manager "${pair#* }"
    check "manager ${pair% *}: an ordinary up, exit 0"             eval 'manager_up_args -d && rc_is 0'
    check "manager ${pair% *}: no word of a switch"                eval '! out_has "loadout switch"'
done

# The manager's other work (`busy`) is waited for as a switch is. The runs above answer
# as an older manager does, without the field.
echo "start-all.sh during other work of the manager"
seed_env
rotation_said() { out_has 'A secret rotation is in progress; waiting'; }
for seq in "busy busy idle" "busy slow busy idle" "busy down idle" "slow busy idle" "switching busy idle"; do
    run start-all.sh STUB_STATUS_SEQ="$seq" STUB_STATUS_JSON="$ACTIVE_4GPU" \
        STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed"
    check "'$seq': the manager is recreated only after the work"    manager_after_switch
    check "'$seq': an ordinary up, exit 0"                          eval 'manager_up_args -d && rc_is 0'
    check "'$seq': names what it waits for"                         rotation_said
done

# past the limit: the manager is left alone, and so are the GPUs of a partly running loadout
run start-all.sh STUB_STATUS_SEQ="busy" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu" DEPLOY_UI_SWITCH_WAIT=10
check "work that does not end: the manager is not recreated"       manager_up_args '-d --no-recreate'
check "work that does not end: names it, and what to run"          eval 'err_has "A secret rotation has not finished after 10s" && err_has "bash scripts/start-all.sh"'
check "work that does not end: no activation, no docker start"     eval 'no_post && ! grep -q "^docker start" "$STUB_DOCKER_LOG"'
check "work that does not end: says the GPUs are left alone"       out_has 'a secret rotation is already in progress; leaving the GPUs alone'
check "work that does not end: the other stacks still start"       up_names '^compose.webui.yml'
check "work that does not end: exits 1, named in the summary"      eval 'rc_is 1 && err_has "not recreated: a secret rotation had not finished"'
# over by the time the GPUs are looked at: they are restored as usual, as after a switch
run start-all.sh STUB_STATUS_SEQ="busy busy busy idle" STUB_STATUS_JSON="$ACTIVE_4GPU" \
    STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu" DEPLOY_UI_SWITCH_WAIT=10
check "work over after the limit: the stopped service is started"  grep -q '^docker start vllm-embed' "$STUB_DOCKER_LOG"
# the boot unit's limit caps this wait too
run start-all.sh STUB_STATUS_SEQ="busy" STUB_CONTAINERS="" STUB_RUNNING="" SECONDS=500
check "500s into the start: does not wait for the work"            err_has 'A secret rotation has not finished after 0s'
# the manager stops answering: state.json never says what it was doing
run start-all.sh STUB_STATUS_SEQ="busy down" STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="" \
    DEPLOY_UI_SWITCH_WAIT=15 LOADOUT_STATE_FILE="$WORK/state.json"
check "gone mid-work: the manager is not recreated"                manager_up_args '-d --no-recreate'
check "gone mid-work: says it stopped answering"                   err_has 'stopped answering during a secret rotation'
check "gone mid-work: no activation, no docker start"              eval 'no_post && ! grep -q "^docker start" "$STUB_DOCKER_LOG"'

# ── start-all.sh after an interrupted switch ──────────────────────────────────
# The manager that was just (re)started checks what the switch left before its
# record can be used, and a loadout it left partly running is said to be so.
echo "start-all.sh after an interrupted switch"
seed_env
run start-all.sh STUB_STATUS_SEQ="idle checking checking idle" STUB_STATUS_JSON="$NONE" STUB_CONTAINERS="" STUB_RUNNING=""
check "check under way after the start: waited for"                out_has 'A check of what an interrupted switch left is in progress; waiting for it to finish before reading which loadout to restore'
check "check under way after the start: the old record is not acted on" eval 'no_post && ! grep -q "^docker start" "$STUB_DOCKER_LOG"'
check "check under way after the start: exit 0"                    rc_is 0
run start-all.sh STUB_STATUS_SEQ="idle checking" STUB_CONTAINERS="" STUB_RUNNING="" DEPLOY_UI_SWITCH_WAIT=10
check "check that does not end: nothing started on the GPUs"       eval 'no_post && ! gpu_up_issued && ! grep -q "^docker start" "$STUB_DOCKER_LOG"'
check "check that does not end: says so, exits 1"                  eval 'rc_is 1 && out_has "interrupted switch left is already in progress; leaving the GPUs alone"'

# interrupted <loadout> <running> <not_running>: GET /status after the correction
interrupted() {
    printf '{"active_profile":"%s","switching":false,"running_services":[%s],"switch_interrupted":{"from":"training-unsloth","to":"inference-4gpu","started":1700000000.5,"loadout":"inference-4gpu","not_running":[%s]},"gpus":[]}' "$1" "$2" "$3"
}
PARTLY=$(interrupted inference-4gpu '"vllm-4gpu"' '"vllm-embed","whisper"')
incomplete_said() { err_has "Loadout 'inference-4gpu' is incomplete after an interrupted switch; not running: vllm-embed whisper\$"; }
run start-all.sh STUB_STATUS_JSON="$PARTLY" STUB_CONTAINERS="vllm-4gpu" STUB_RUNNING="vllm-4gpu"
check "partly started: says it is incomplete"                      incomplete_said
check "partly started: nothing is started or activated"            eval 'no_post && ! grep -q "^docker start" "$STUB_DOCKER_LOG"'
check "partly started: exit 0"                                     rc_is 0
# the same from state.json, as json.dumps writes it
printf '%s\n' '{"active_profile": "inference-4gpu", "running_services": ["vllm-4gpu"], "switch_in_progress": null, "switch_interrupted": {"from": null, "to": "inference-4gpu", "started": 1.5, "loadout": "inference-4gpu", "not_running": ["vllm-embed", "whisper"]}}' > "$WORK/state.json"
run start-all.sh STUB_STATUS_FAIL=1 STUB_CONTAINERS="vllm-4gpu" STUB_RUNNING="vllm-4gpu" LOADOUT_STATE_FILE="$WORK/state.json"
check "partly started, from state.json: says it is incomplete"     incomplete_said
run start-all.sh STUB_STATUS_JSON="$PARTLY" STUB_CONTAINERS="vllm-4gpu vllm-embed whisper" STUB_RUNNING="vllm-4gpu vllm-embed whisper"
check "the missing ones run meanwhile: no word of it"              bash -c '! grep -q incomplete "$WORK/err"'
run start-all.sh STUB_STATUS_JSON="$(interrupted inference-huihui-4gpu '"vllm-huihui"' '"vllm-embed"')" \
    STUB_CONTAINERS="vllm-huihui" STUB_RUNNING="vllm-huihui"
check "another loadout recorded since: no word of it"              bash -c '! grep -q incomplete "$WORK/err"'

# Restored at boot: the loadout that was still on record when the restart came.
# cut <active> <running> <boot_restore> <boot_services>, as JSON (lists without brackets)
cut() {
    printf '{"active_profile":%s,"switching":false,"running_services":[%s],"switch_interrupted":{"from":"inference-huihui-4gpu","to":"training-unsloth","started":1700000000.25,"loadout":%s,"not_running":[],"boot_restore":%s,"boot_services":[%s],"boot_unless_running":["unsloth","vllm-huihui","vllm-embed"]},"last_switched":1700000000.25,"gpus":[]}' "$1" "$2" "$1" "$3" "$4"
}
BOTH='"vllm-huihui","vllm-embed"'
TEARDOWN=$(cut null '' '"inference-huihui-4gpu"' "$BOTH")
run start-all.sh STUB_STATUS_JSON="$TEARDOWN" STUB_CONTAINERS="" STUB_RUNNING=""
check "cut in the teardown: the old loadout is activated again"    posted inference-huihui-4gpu
check "cut in the teardown: says what was interrupted"             out_has "a switch from 'inference-huihui-4gpu' to 'training-unsloth' was interrupted by a restart"
check "cut in the teardown: exit 0"                                rc_is 0
run start-all.sh STUB_STATUS_JSON="$(cut null '' null '')" STUB_CONTAINERS="" STUB_RUNNING=""
check "cut later: nothing is activated"                            no_post
check "cut later: still says it was interrupted"                   out_has 'was interrupted by a restart'
run start-all.sh STUB_STATUS_JSON="$TEARDOWN" STUB_CONTAINERS="unsloth" STUB_RUNNING="unsloth"
check "something of the switch runs: nothing is activated"         eval 'no_post && out_has "Not restoring .inference-huihui-4gpu.: running: unsloth"'
run start-all.sh STUB_STATUS_JSON="$TEARDOWN" STUB_CONTAINERS="label-studio" STUB_RUNNING="label-studio"
check "a CPU service running does not keep it from being restored" posted inference-huihui-4gpu
run start-all.sh STUB_STATUS_JSON="$(cut '"inference-4gpu"' '"vllm-4gpu","vllm-embed"' '"inference-huihui-4gpu"' "$BOTH")" \
    STUB_CONTAINERS="vllm-4gpu vllm-embed" STUB_RUNNING="vllm-4gpu vllm-embed"
check "another loadout runs since: it is left alone"               eval 'no_post && ! grep -q "^docker start" "$STUB_DOCKER_LOG"'
printf '%s\n' '{"active_profile": null, "running_services": [], "last_switched": 1.5, "switch_interrupted": {"from": "inference-4gpu", "to": null, "started": 1.5, "loadout": null, "not_running": [], "boot_restore": "inference-4gpu", "boot_services": ["vllm-4gpu", "vllm-embed"], "boot_unless_running": ["vllm-4gpu", "vllm-embed"]}}' > "$WORK/state.json"
run start-all.sh STUB_STATUS_FAIL=1 STUB_CONTAINERS="" STUB_RUNNING="" LOADOUT_STATE_FILE="$WORK/state.json"
check "an interrupted Stop, from state.json: restored too"         eval 'posted inference-4gpu && out_has "a Stop was interrupted"'
# a driver update's marker is the newer choice
printf 'inference-4gpu\n1700000000.25\n' > "$RESUME"
run start-all.sh STUB_STATUS_JSON="$TEARDOWN" STUB_CONTAINERS="" STUB_RUNNING=""
check "with a resume marker that applies, the marker wins"         eval 'posted inference-4gpu && ! posted inference-huihui-4gpu'
rm -f "$RESUME"
# half taken down: the stopped containers are started, as before records were corrected
HALF=$(cut '"inference-huihui-4gpu"' '"vllm-huihui"' '"inference-huihui-4gpu"' "$BOTH")
run start-all.sh STUB_STATUS_JSON="$HALF" STUB_CONTAINERS="vllm-huihui vllm-embed" STUB_RUNNING="vllm-huihui"
check "half taken down: the stopped service is started"            grep -Fxq 'docker start vllm-embed' "$STUB_DOCKER_LOG"
check "half taken down: no re-activation, exit 0"                  eval 'no_post && rc_is 0'
run start-all.sh STUB_STATUS_JSON="$HALF" STUB_CONTAINERS="vllm-huihui" STUB_RUNNING="vllm-huihui"
check "half taken down, no container left: reported, exit 1"       eval 'rc_is 1 && err_has "Could not start: vllm-embed"'

# ── container_running under pipefail ──────────────────────────────────────────
# `docker ps | grep -q` died of SIGPIPE under pipefail when the output was larger
# than the pipe buffer, so a running container looked stopped.
echo "container_running"
cr() {
    bash -c '
        set -o pipefail
        source "$1/scripts/lib/loadout-state.sh"
        docker() { echo "$STUB_FIRST"; seq 1 40000; }
        container_running "$2"
    ' _ "$REPO" "$1"
}
export REPO; export -f cr
check "found even with output larger than the pipe buffer" env STUB_FIRST=vllm-4gpu bash -c 'cr vllm-4gpu'
check "absent name is not found"                           bash -c '! STUB_FIRST=vllm-4gpu cr vllm-embed'
check "a name that is only a substring/regex is not found" bash -c '! STUB_FIRST=vllm-4gpu cr "vllm-.gpu"'

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
