#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# update.sh — Pull latest code and apply changes to the running system.
#
# With --to <tag|commit> the current branch is fast-forwarded to that commit
# instead of pulling (#384). Only a descendant of HEAD is accepted: a detached
# HEAD, an unknown ref, or an older or diverged target is refused and nothing
# changes.
#
# Detects what changed and only rebuilds what's necessary:
#   UI changed, or loadout-manager (code, Dockerfile, requirements.txt), VERSION or
#     compose.loadout.yml  → deploy-ui.sh: rebuild the image + restart loadout-manager
#     (tests, docs, requirements-dev and the lock tools rebuild nothing)
#   Compose files changed → pull + up -d for the NON-GPU services that already
#                           exist; GPU services are never started or recreated.
#                           A stopped service that start-all.sh does not start
#                           (e.g. Dify without DIFY_AT_BOOT=true) is pulled but
#                           left stopped, except a database or Redis that an
#                           applied long-running service depends on
#   docker/mcp changed    → the images of the MCP servers that have a container are
#     built (`up` does not rebuild a tag that exists), then compose.agentic.yml is
#     applied; docker/minio likewise for compose.storage.yml
#   A single mounted file → its container is restarted if it is running:
#     docker/piper-openai/piper_openai.py (piper-openai),
#     configs/openhands/security-options.py (openhands),
#     configs/dify/ssrf-proxy/squid.conf (dify-ssrf-proxy). configs/nccl/nccl.conf
#     is mounted into GPU services: treated like compose.inference.yml (below)
#   Copies made of repo files → only reported, with what to run, also in the summary:
#     Caddyfile.security (/data/caddy/Caddyfile), the systemd unit template,
#     the SearXNG and init.sql templates, the Open WebUI pipe (mcp-pipe.py)
#   Read each time they are used → nothing to do: scripts, Authentik blueprints,
#     kohya and axolotl configs
#   Monitoring configs    → compose.monitoring.yml is applied, then each running
#     (configs/prometheus,  service whose config changed is told: SIGHUP for
#      alertmanager, dcgm,  Prometheus (after promtool accepts it), /-/reload for
#      grafana)             Alertmanager, a restart for dcgm-exporter and Grafana
#
# Database containers (scripts/lib/databases.sh) are never recreated (#233): their image
# is pulled, and when it or their compose definition differs from the running
# container the run says so, with the
# commands to back up and recreate by hand. Same list as POST /api/stack/update.
# They are started first, and Redis (authentik-redis, dify-redis) is applied with
# them; a stopped one that a long-running service being applied depends on is started
# too (a one-shot alone starts none, and is not run while its database is down). They
# are waited for together. When one does not get healthy, or has no container (this
# script does not create it), the services that depend on it (compose depends_on,
# followed through applied services and one-shots) are not applied and the run fails.
#
# Before the pull: with a Docker older than 28 (or one whose version cannot be read) it
# stops while mcp-fetch or mcp-browser has a container (unless that one is in
# DISABLED_SERVICES and not running), or an unfinished run is to start it again (#68).
# It cannot know yet whether this update would apply them, which would fail there.
#
# Before touching any stack it makes sure docker/.env holds MCP_AUTH_TOKEN
# (init-secrets.sh --ensure-mcp-token; the MCP servers restart-loop without it,
# #174). If that fails, compose.agentic.yml and compose.webui.yml are skipped
# and the run exits non-zero.
#
# While a write of docker/.env is unfinished (a docker/.env.bak-write-* that differs from
# it, env_file_complete in scripts/lib/env-file.sh), before the pull or after a failed
# step of this run, it stops: nothing is added to the file and no stack is applied.
#
# GPU services (vLLM, training, studio, whisper) belong to the loadout-manager.
# A bare `docker compose up -d` on their stacks would start services on top of
# the loadout that is serving and evict or OOM it (#123), so this script leaves
# them alone and tells you how to apply the change. To have it re-activate the
# current loadout through the API instead (restarts the loadout, models reload):
#
#   UPDATE_REACTIVATE_LOADOUT=1 bash scripts/update.sh
#
# Exits non-zero if any step failed; the failures are listed at the end.
#
# The last commit whose changes were applied without a failure is recorded in
# scripts/.last-applied-commit (gitignored; override with UPDATE_STATE_FILE).
# Changes are detected from that commit, not only from what `git pull` just
# fetched, so a run that failed (or a manual `git pull` after it) is retried by
# the next run instead of reporting "Already up to date".
#
# Next to it, <state file>.running lists what was running in each stack before
# the stack was touched. It is dropped when the stack applies; a retry of a failed
# or cut-short run starts those services again, also the ones a boot does not
# (not one opted out of since). A stack that cannot be recorded is not touched.
#
# Usage: bash scripts/update.sh [--to <tag|commit>]
# Run it as the owner of the checkout, not as root or with sudo.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
source "$REPO_ROOT/scripts/lib/env-file.sh"           # env_file_value: docker/.env values
source "$REPO_ROOT/scripts/lib/loadout-state.sh"      # active loadout (#123)
source "$REPO_ROOT/scripts/lib/n8n-key.sh"            # n8n key cleanup (#134)
source "$REPO_ROOT/scripts/lib/langfuse-salt.sh"       # LANGFUSE_SALT (#197)
source "$REPO_ROOT/scripts/lib/mcp-token.sh"          # MCP_AUTH_TOKEN (#174)
source "$REPO_ROOT/scripts/lib/jupyter-token.sh"       # JUPYTER_TOKEN (compose.training.yml has no default)
source "$REPO_ROOT/scripts/lib/webui-admin.sh"          # WEBUI_ADMIN_PASSWORD (#245)
source "$REPO_ROOT/scripts/lib/databases.sh"            # DB_SERVICES, never recreated (#233)
source "$REPO_ROOT/scripts/lib/boot-services.sh"       # boot_starts: what start-all.sh starts
source "$REPO_ROOT/scripts/lib/phase13-networks.sh"     # docker_isolates_gateway (#68)
source "$REPO_ROOT/scripts/lib/storage-owner.sh"        # checkout_root_note
BASE="$REPO_ROOT/docker"
export REPO_ROOT

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
BLUE='\033[0;34m'
NC='\033[0m'

log()  { echo -e "${GREEN}[$(date +%H:%M:%S)]${NC} $1"; }
warn() { echo -e "${YELLOW}[!]${NC} $1"; }
err()  { echo -e "${RED}[✗]${NC} $1" >&2; }

# Failures are collected, not fatal: one broken stack must not stop the others
# from updating. The script exits non-zero at the end if there are any.
FAILURES=()
fail() { err "$1"; FAILURES+=("$1"); }

# Arguments. An unknown one stops the run: a mistyped --to must not pull the latest.
usage() {
    echo "Usage: bash scripts/update.sh [--to <tag|commit>]"
    echo "Run as your own user, not as root or with sudo."
}
TARGET_REF=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --to|--to=*)
            if [[ "$1" == --to ]]; then TARGET_REF="${2:-}"; shift; else TARGET_REF="${1#--to=}"; fi
            if [[ -z "$TARGET_REF" || "$TARGET_REF" == -* ]]; then
                err "--to needs a tag or a commit"; usage >&2; exit 2
            fi
            [[ $# -eq 0 ]] || shift ;;
        -h|--help) usage; exit 0 ;;
        *) err "Unknown argument: $1"; usage >&2; exit 2 ;;
    esac
done

# Before anything is touched: what a pull by root writes, the owner cannot replace.
[[ $EUID -ne 0 ]] || { checkout_root_note "$REPO_ROOT" >&2; exit 1; }

# Compose services that reserve a GPU. update.sh never starts, recreates or
# pulls these; the loadout-manager owns them. scripts/tests and
# loadout-manager/tests/test_gpu_compose_gating.py fail if a compose service
# with an nvidia reservation is missing from this list.
GPU_SERVICES=" vllm-4gpu vllm-embed vllm-pair-a vllm-pair-b vllm-huihui vllm-huihui-coder \
 vllm-huihui-fp8 vllm-huihui-coder-fp8 \
 kohya axolotl unsloth jupyterlab comfyui invokeai whisper "
is_gpu_service() { [[ "$GPU_SERVICES" == *" $1 "* ]]; }

MANUAL=()   # databases to recreate by hand, repeated in the summary

# A unit installed before #406 removes the database containers at shutdown, so the
# next boot creates them from whatever image and definition the repo has by then.
warn_stale_unit() {
    local unit="${SYSTEMD_UNIT_FILE:-/etc/systemd/system/ai-workstation.service}"
    [[ -r "$unit" ]] || return 0
    grep -Eq '^ExecStop=.*compose\.(storage|auth|agentic)\.yml.* down' "$unit" || return 0
    warn "The installed $unit still removes the database containers at shutdown, so the next"
    warn "  reboot would recreate them without a backup. Before rebooting: sudo bash scripts/setup-systemd-service.sh"
    echo ""
}

print_manual() {
    warn_stale_unit
    print_database_notes
    print_notices
}

# ── Monitoring configs (#401) ─────────────────────────────────────────────────
# Bind-mounted files: compose does not notice that their content changed, and the
# services do not re-read them by themselves.
PROM_CONFIG_CHANGED=false
AM_CONFIG_CHANGED=false
DCGM_CONFIG_CHANGED=false
GRAFANA_CONFIG_CHANGED=false
declare -A ID_BEFORE=()   # container ids before the compose step

container_id() { docker inspect --format '{{.Id}}' "$1" 2>/dev/null || true; }

# The container exists and this run did not recreate it (a new one has read its
# config at start).
same_container() {
    local now
    now=$(container_id "$1")
    [[ -n "$now" && "$now" == "${ID_BEFORE[$1]:-}" ]]
}

reload_monitoring() {
    local full="$BASE/compose.monitoring.yml"
    if $PROM_CONFIG_CHANGED && same_container prometheus; then
        log "Prometheus config changed: reloading (SIGHUP)..."
        # SIGHUP reports nothing back and keeps the old config on an error
        if ! docker exec prometheus promtool check config /etc/prometheus/prometheus.yml; then
            if [[ "$(docker inspect --format '{{.State.Status}}' prometheus 2>/dev/null)" == running ]]; then
                fail "prometheus: the new config is invalid (see above), so it was not reloaded"
            else
                fail "prometheus: not running, so its config was not checked or reloaded (docker logs prometheus)"
            fi
        elif ! docker kill -s HUP prometheus >/dev/null; then
            fail "prometheus: reload failed (docker kill -s HUP prometheus)"
        fi
    fi
    if $AM_CONFIG_CHANGED && [[ -n "$(container_id alertmanager)" ]]; then
        log "Alertmanager default config changed: updating the live config..."
        # keeps an edited live config and says so (configs/alertmanager/init.sh)
        if ! docker compose -f "$full" run --rm --no-deps alertmanager-init-permissions; then
            fail "alertmanager: preparing its config failed"
        elif same_container alertmanager; then
            curl -fsS --max-time 30 -X POST http://127.0.0.1:9093/-/reload \
                || fail "alertmanager: reload failed (docker logs alertmanager)"
        fi
    fi
    if $GRAFANA_CONFIG_CHANGED && same_container grafana; then
        log "Grafana provisioning changed: restarting grafana..."
        docker restart grafana >/dev/null || fail "grafana: restart failed"
    fi
    if $DCGM_CONFIG_CHANGED && same_container dcgm-exporter; then
        log "DCGM counters changed: restarting dcgm-exporter..."
        docker restart dcgm-exporter >/dev/null || fail "dcgm-exporter: restart failed"
    fi
}

# ── Single files mounted into one container ──────────────────────────────────
# git replaces a changed file by a new one, so the mount shows the old one until
# the container is restarted. The services here are named like their containers.
restart_changed() {
    local entry file svc running
    for entry in "${MOUNT_CHANGED[@]}"; do
        read -r file svc <<< "$entry"
        if ! running=$(docker ps --format '{{.Names}}'); then
            fail "$svc: not restarted: docker ps failed"
            continue
        fi
        # a stopped one stays stopped (it reads the new file when it is started);
        # one this run recreated has the new file already
        grep -qx -- "$svc" <<< "$running" && same_container "$svc" || continue
        log "$svc: its mounted file changed: restarting..."
        if ! docker restart "$svc" >/dev/null; then
            fail "$svc: restart failed"
            # it may be stopped now: recorded, so that the retry starts it again
            remember "$file" "$svc" || warn "$svc: could not record it in $RUN_FILE; check that it runs"
        fi
    done
}

# ── 1. Pull latest code ───────────────────────────────────────────────────────
echo ""
echo -e "${BLUE}╔══════════════════════════════════════╗${NC}"
echo -e "${BLUE}║       Kovati OS — Update             ║${NC}"
echo -e "${BLUE}╚══════════════════════════════════════╝${NC}"
echo ""

log "Fetching latest code..."
cd "$REPO_ROOT"

# --to: resolve and check the target before anything is written or changed.
TARGET=""
if [[ -n "$TARGET_REF" ]]; then
    if ! git symbolic-ref -q HEAD >/dev/null; then
        err "HEAD is detached; check out a branch first (git checkout main). Nothing was changed."
        exit 1
    fi
    git fetch --tags || { err "git fetch failed; nothing was changed"; exit 1; }
    if ! TARGET=$(git rev-parse --verify --quiet "${TARGET_REF}^{commit}"); then
        err "Unknown ref '$TARGET_REF': no such tag or commit after fetching. Nothing was changed."
        exit 1
    fi
    if ! git merge-base --is-ancestor HEAD "$TARGET"; then
        err "'$TARGET_REF' ($(git rev-parse --short "$TARGET")) is not a descendant of HEAD ($(git rev-parse --short HEAD)); only a fast-forward is allowed. Nothing was changed."
        exit 1
    fi
    log "Updating to '$TARGET_REF' ($(git rev-parse --short "$TARGET"))"
fi

STATE_FILE="${UPDATE_STATE_FILE:-$SCRIPT_DIR/.last-applied-commit}"
RUN_FILE="$STATE_FILE.running"   # "<compose file> <service> [off]" lines
# One update at a time: two would pull over each other and mix up the record.
if ! command -v flock >/dev/null; then
    warn "flock is not installed: running without the update lock. Do not start a second update.sh meanwhile."
elif ! { exec 9>>"$RUN_FILE.lock"; } 2>/dev/null; then
    warn "cannot open $RUN_FILE.lock: running without the update lock. Do not start a second update.sh meanwhile."
else
    flock -n 9 || { err "Another update.sh is running (lock: $RUN_FILE.lock). Nothing was changed."; exit 1; }
fi
# The rest of the script runs with descriptor 9 closed (the `9>&-` at the end).
# Bash keeps a close-on-exec copy, so the lock is still held, but no child gets
# it: a daemon left behind by git (credential cache, auto gc, fsmonitor), a
# docker credential helper or npm would otherwise keep the lock (#469).
{
# require_complete_env WHAT: stop while docker/.env may be cut short (env_file_complete):
# the pre-flight steps would add new secrets to it, and stacks would be applied from it.
require_complete_env() {
    env_file_complete "$BASE/.env" && return 0
    local pin=""
    [[ -z "$TARGET" ]] || pin=" --to $(git rev-parse --short "$TARGET")"
    err "Update stopped: $1 Resolve the above, then run scripts/update.sh$pin again."
    exit 1
}
require_complete_env "nothing was pulled or changed."

# recorded <compose file>: its services in $RUN_FILE to start again. One the host
# has opted out of since it was recorded stays as it is.
recorded() {
    local file svc off
    [[ -f "$RUN_FILE" && -r "$RUN_FILE" ]] || return 0
    while read -r file svc off; do
        [[ "$file" == "$1" && -n "$svc" ]] || continue
        [[ "$off" == off ]] || ! opted_out "$file" "$svc" || continue
        echo "$svc"
    done < "$RUN_FILE"
}

# mcp-fetch and mcp-browser need Docker 28 (#68). update.sh creates neither, except on a
# retry: one that an unfinished run recorded is started also without a container. With no
# container and no record there is nothing that could fail: it only says so then.
mcp_isolated="" mcp_there="" mcp_listed=""
mcp_retry=$(recorded compose.agentic.yml)
for c in mcp-fetch mcp-browser; do
    if grep -qx -- "$c" <<< "$mcp_retry"; then
        mcp_listed=1 mcp_there=1
    # an opted-out one that runs is still updated, as in predeploy-check.sh
    elif ! service_disabled "$c" || container_running "$c"; then
        ! container_exists "$c" || mcp_there=1
    else
        continue
    fi
    mcp_isolated="${mcp_isolated:+$mcp_isolated and }$c"
done
mcp_docker=0
[[ -z "$mcp_isolated" ]] || docker_isolates_gateway || mcp_docker=$?
if (( mcp_docker )); then
    if (( mcp_docker == 1 )); then
        mcp_why="$mcp_isolated: Docker 28 or newer is needed, as older ones cannot isolate their network."
    else
        mcp_why="Docker's version, which must be 28 or newer for $mcp_isolated, could not be read: docker version --format '{{.Server.Version}}'"
    fi
    if [[ -n "$mcp_there" ]]; then
        err "$mcp_why"
        err "  Upgrade Docker, or put both in DISABLED_SERVICES (docker/.env) and stop them."
        [[ -z "$mcp_listed" ]] || err "  An unfinished run lists what to start again in $RUN_FILE: to leave one stopped, delete its line there too."
        pin=""
        [[ -z "$TARGET" ]] || pin=" --to $(git rev-parse --short "$TARGET")"
        err "Update stopped: nothing was pulled or changed. Then run scripts/update.sh$pin again."
        exit 1
    fi
    warn "$mcp_why"
    warn "  update.sh does not create them; continuing."
fi

BEFORE=$(git rev-parse HEAD)
# No record yet: write where this run starts BEFORE pulling (#405). A run cut
# short after the pull (power loss, Ctrl-C, set -e) then still leaves the
# pre-pull commit behind, and the next run applies the pulled changes instead of
# seeing BEFORE == AFTER and reporting "Already up to date".
if [[ ! -s "$STATE_FILE" ]]; then
    echo "$BEFORE" > "$STATE_FILE" 2>/dev/null \
        || warn "could not write $STATE_FILE; if this run is cut short, the next one may skip its changes"
fi
if [[ -n "$TARGET" ]]; then
    git merge --ff-only "$TARGET"
else
    git pull
fi
AFTER=$(git rev-parse HEAD)

# Last commit applied without failures (#188). Empty when there is none yet or
# it is no longer in the repository; then only this pull's changes count.
APPLIED=""
if [[ -r "$STATE_FILE" ]]; then
    APPLIED=$(head -n1 "$STATE_FILE" | tr -d '[:space:]')
    if [[ -n "$APPLIED" ]] && ! git cat-file -e "${APPLIED}^{commit}" 2>/dev/null; then
        warn "$STATE_FILE names a commit that is not in this repository; ignoring it"
        APPLIED=""
    fi
fi

# A record left over (also after HEAD was moved back to the applied commit) means
# a stack was not finished: go on and finish it.
if [[ "$BEFORE" == "$AFTER" && ( -z "$APPLIED" || "$APPLIED" == "$AFTER" ) && ! ( -f "$RUN_FILE" && -s "$RUN_FILE" ) ]]; then
    log "Already up to date ($(git rev-parse --short HEAD))"
    echo "$AFTER" > "$STATE_FILE" 2>/dev/null || true
    echo ""
    # the run that brought #406 was the old script: this is where a rerun sees it
    warn_stale_unit
    echo "Nothing to do."
    exit 0
fi

# Changes are taken from the last applied commit when that is older than the
# one this run started from: the earlier run failed or was cut short.
FROM="$BEFORE"
if [[ -n "$APPLIED" && "$APPLIED" != "$AFTER" ]]; then
    FROM="$APPLIED"
    if [[ "$APPLIED" != "$BEFORE" ]]; then
        warn "The last run did not finish cleanly; retrying everything since $(git rev-parse --short "$APPLIED")"
    fi
fi

log "Updated: $(git rev-parse --short "$FROM")..$(git rev-parse --short "$AFTER")"
echo ""

# ── 2. Detect what changed ────────────────────────────────────────────────────
# --no-renames: a file moved out of a service's folder is also a change there.
CHANGED=$(git diff --name-only --no-renames "$FROM" "$AFTER")

UI_CHANGED=false
PYTHON_CHANGED=false
COMPOSE_CHANGED=""   # space-separated list of changed compose file basenames
add_compose() { [[ " $COMPOSE_CHANGED " == *" $1 "* ]] || COMPOSE_CHANGED="$COMPOSE_CHANGED $1"; }
MCP_CHANGED=false
MOUNT_CHANGED=()   # "<compose file> <service>" with a changed single-file mount
CADDY_CHANGED=false UNIT_CHANGED=false SEARXNG_CHANGED=false INITSQL_CHANGED=false PIPE_CHANGED=false

while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    # loadout-manager/tests/test_update_paths.py runs this loop: every file a service
    # mounts or is built from must change a *_CHANGED here or be listed there.
    case "$f" in
        # Tests, docs, dev requirements and lock tools are in no image and no service
        # reads them. These arms come first: `*` also matches `/`.
        ui/tests/*|ui/tools/*|ui/*.md|ui/eslint.config.js|ui/.gitignore) ;;
        loadout-manager/tests/*|loadout-manager/*.md|loadout-manager/pytest.ini|loadout-manager/.coveragerc) ;;
        loadout-manager/lock.sh|loadout-manager/requirements.in|loadout-manager/requirements-*) ;;
        docker/mcp/tests/*|docker/mcp/*/tests/*|docker/mcp/*.md|docker/mcp/*.in) ;;
        docker/mcp/.coveragerc|docker/mcp/lock.sh|docker/mcp/requirements-ci.txt) ;;
        # copies of these are in use elsewhere: reported below
        configs/caddy/Caddyfile.security)      CADDY_CHANGED=true ;;
        configs/systemd/*)                     UNIT_CHANGED=true ;;
        configs/searxng/settings.yml.template) SEARXNG_CHANGED=true ;;
        configs/postgres/init.sql.template)    INITSQL_CHANGED=true ;;
        configs/open-webui/mcp-pipe.py)        PIPE_CHANGED=true ;;
        # single files mounted into a container (restart_changed), or into GPU services
        docker/piper-openai/piper_openai.py)   MOUNT_CHANGED+=("compose.voice.yml piper-openai") ;;
        configs/openhands/security-options.py) MOUNT_CHANGED+=("compose.codegen.yml openhands") ;;
        configs/dify/ssrf-proxy/squid.conf)    MOUNT_CHANGED+=("compose.agentic.yml dify-ssrf-proxy") ;;
        configs/nccl/nccl.conf)                add_compose compose.inference.yml ;;
        docker/mcp/*)             MCP_CHANGED=true; add_compose compose.agentic.yml ;;
        ui/*)                     UI_CHANGED=true ;;
        # The code is mounted and the image holds the packages; VERSION is a mounted
        # file, and only deploy-ui.sh applies compose.loadout.yml.
        loadout-manager/*|VERSION) PYTHON_CHANGED=true ;;
        docker/compose.loadout.yml) PYTHON_CHANGED=true; add_compose compose.loadout.yml ;;
        docker/compose.*)         add_compose "$(basename "$f")" ;;
        docker/minio/*)
            # MinIO image is built locally (docker/minio/Dockerfile)
            add_compose compose.storage.yml
            ;;
        overseer/tests/*|overseer/pytest.ini|overseer/requirements-dev.*|overseer/requirements.in|overseer/lock.sh) ;;   # not in the image
        overseer/*)
            # built locally too (overseer/Dockerfile). Without the overseer (opt-in) its
            # code is no reason to pull and re-apply OpenHands.
            if overseer_configured || docker inspect --format '{{.Name}}' openhands-overseer > /dev/null 2>&1; then
                add_compose compose.codegen.yml
            fi
            ;;
        configs/prometheus/tests/*|configs/alertmanager/*.md) ;;   # nothing reads them
        configs/prometheus/*)   PROM_CONFIG_CHANGED=true;    add_compose compose.monitoring.yml ;;
        configs/alertmanager/*) AM_CONFIG_CHANGED=true;      add_compose compose.monitoring.yml ;;
        configs/dcgm/*)         DCGM_CONFIG_CHANGED=true;    add_compose compose.monitoring.yml ;;
        configs/grafana/*)      GRAFANA_CONFIG_CHANGED=true; add_compose compose.monitoring.yml ;;
    esac
done <<< "$CHANGED"

# A stack the last run did not finish is visited again, even when its file is not
# in this diff (e.g. the change was reverted meanwhile).
if [[ -f "$RUN_FILE" && -r "$RUN_FILE" && -s "$RUN_FILE" ]]; then
    warn "The last run did not finish every stack; what was running then (in $RUN_FILE) is started again"
    while read -r f _; do [[ -z "$f" ]] || add_compose "$f"; done < "$RUN_FILE"
fi

# ── Copies of repo files: the operator applies these ─────────────────────────
NOTICES=()
notice() { NOTICES+=("$1"); warn "$1"; }
CADDYFILE="${CADDYFILE:-/data/caddy/Caddyfile}"   # as in start-all.sh
# Only reported while a deployed copy differs: update.sh never writes or reloads it.
# Not with CADDY_ENABLED=false: phase 13 would start the Caddy the host switched off.
if $CADDY_CHANGED && ! caddy_disabled && [[ -f "$CADDYFILE" ]] && ! cmp -s configs/caddy/Caddyfile.security "$CADDYFILE"; then
    notice "configs/caddy/Caddyfile.security changed and $CADDYFILE differs from it (look for local edits first: sudo diff $CADDYFILE configs/caddy/Caddyfile.security). Apply: sudo bash scripts/deploy-phase13.sh (validates it, saves the old file, copies and reloads; also re-runs the rest of phase 13)"
fi
if $UNIT_CHANGED && [[ -e "${SYSTEMD_UNIT_FILE:-/etc/systemd/system/ai-workstation.service}" ]]; then
    notice "configs/systemd/ai-workstation.service.in changed; the installed unit is not rewritten. Apply: sudo bash scripts/setup-systemd-service.sh (it also reinstalls the backup timer, with the time and mode it has now)"
fi
if $SEARXNG_CHANGED && [[ -e configs/searxng/settings.yml ]]; then
    notice "configs/searxng/settings.yml.template changed; settings.yml is not re-rendered. Apply (keeps the key, drops other edits of settings.yml): bash scripts/init-secrets.sh --render-searxng && docker restart searxng"
fi
if $INITSQL_CHANGED && [[ -e configs/postgres/init.sql ]]; then
    notice "configs/postgres/init.sql.template changed; postgres runs init.sql only on an empty data directory. Apply what is new to the running database by hand (git diff $(git rev-parse --short "$FROM") $(git rev-parse --short "$AFTER") -- configs/postgres/init.sql.template), and re-render the file: bash scripts/init-secrets.sh --render-postgres-init --force"
fi
if $PIPE_CHANGED; then
    notice "configs/open-webui/mcp-pipe.py changed; Open WebUI keeps its own copy. Apply: paste the file over the installed pipe (Admin Panel -> Functions; docs/runbooks/mcp-client-access.md)"
fi
print_notices() {
    local n
    [[ ${#NOTICES[@]} -gt 0 ]] || return 0
    warn "Changed, but not applied by this script:"
    for n in "${NOTICES[@]}"; do warn "  $n"; done
    echo ""
}

# ── 3. Pre-flight: ghcr.io login ─────────────────────────────────────────────
if [[ -n "$(env_file_value "$REPO_ROOT/docker/.env" GHCR_TOKEN)" ]]; then
    GHCR_TOKEN=$(env_file_value "$REPO_ROOT/docker/.env" GHCR_TOKEN)
    GHCR_USER=$(env_file_value "$REPO_ROOT/docker/.env" GHCR_USER)
    if [[ -n "$GHCR_TOKEN" && -n "$GHCR_USER" ]]; then
        log "Refreshing ghcr.io login..."
        # Only the kohya image (a GPU service, never pulled here) needs it: a
        # failed login warns and the update goes on (#405).
        if ! echo "$GHCR_TOKEN" | docker login ghcr.io -u "$GHCR_USER" --password-stdin; then
            warn "ghcr.io login failed (continuing): pulling the kohya image may fail until GHCR_TOKEN in docker/.env is renewed"
        fi
    fi
fi

# ── 4. Pre-flight: n8n key cleanup ───────────────────────────────────────────
# Drops a leftover N8N_ENCRYPTION_KEY line, but never deletes n8n's own key
# file /data/n8n/config (the only copy of the key its credentials use; #134).
n8n_rc=0   # 2: the line is left and docker/.env is unchanged (said by the function)
n8n_retire_env_key "$REPO_ROOT/docker/.env" || n8n_rc=$?
require_complete_env "no stack was applied."
(( n8n_rc != 1 )) || exit 1

# What to do about an --ensure-* that failed: $1 its status, $2 the flag. With 4 a quote
# in docker/.env is never closed (named above): running the flag again would not help.
ensure_advice() {
    if (( $1 == 4 )); then
        echo "edit the line of docker/.env named above by hand"
    else
        echo "run: bash scripts/init-secrets.sh $2"
    fi
}

# ── 4b. Pre-flight: MCP_AUTH_TOKEN (#174) ────────────────────────────────────
# The MCP servers (compose.agentic.yml) refuse to start without it and open-webui
# (compose.webui.yml) sends it, so a docker/.env that predates it gets one added
# (idempotent; nothing else changes and an existing token is never rotated).
# If that is not possible, those two stacks are NOT recreated below (they would
# restart-loop); everything else still updates and the run exits non-zero.
MCP_TOKEN_OK=true
mcp_rc=0
ensure_mcp_token || mcp_rc=$?
require_complete_env "no stack was applied."
if (( mcp_rc )); then
    MCP_TOKEN_OK=false
    fail "MCP_AUTH_TOKEN could not be ensured; compose.agentic.yml and compose.webui.yml are not applied ($(ensure_advice "$mcp_rc" --ensure-mcp-token), then docker compose -f docker/compose.agentic.yml up -d)"
fi

# ── 4c. Pre-flight: JUPYTER_TOKEN ────────────────────────────────────────────
# compose.training.yml has no default for it: the jupyterlab service refuses to start
# without one. Added when missing, never rotated. This script never starts jupyterlab
# (GPU service, a loadout owns it), so a failure only warns.
jupyter_rc=0
ensure_jupyter_token || jupyter_rc=$?
require_complete_env "no stack was applied."
if (( jupyter_rc )); then
    warn "JUPYTER_TOKEN could not be ensured: JupyterLab will refuse to start until it is set ($(ensure_advice "$jupyter_rc" --ensure-jupyter-token))"
fi

# ── 4d. Pre-flight: LANGFUSE_SALT (#197) ─────────────────────────────────────
# compose.storage.yml has no default for it: the langfuse service refuses to start without
# one. Added when missing, never rotated. If that is not possible the run goes on (only
# Langfuse is affected) and says so.
salt_rc=0
ensure_langfuse_salt || salt_rc=$?
require_complete_env "no stack was applied."
if (( salt_rc )); then
    warn "LANGFUSE_SALT could not be ensured: Langfuse will refuse to start until it is set ($(ensure_advice "$salt_rc" --ensure-langfuse-salt))"
fi

# ── 4e. Pre-flight: WEBUI_ADMIN_PASSWORD (#245) ──────────────────────────────
# With it, Open WebUI creates its admin at start while it has no users; without it the
# first visitor to :3000 becomes admin. Added when missing, never rotated. compose.webui.yml
# starts without it, so a failure only warns.
webui_rc=0
ensure_webui_admin || webui_rc=$?
require_complete_env "no stack was applied."
if (( webui_rc )); then
    warn "WEBUI_ADMIN_PASSWORD could not be ensured: the first visitor to Open WebUI becomes admin ($(ensure_advice "$webui_rc" --ensure-webui-admin))"
fi

# ── 5. Rebuild UI + loadout-manager if source changed ────────────────────────
if $UI_CHANGED || $PYTHON_CHANGED; then
    if $UI_CHANGED && $PYTHON_CHANGED; then
        log "UI and Python changed — rebuilding..."
    elif $UI_CHANGED; then
        log "UI changed — rebuilding..."
    else
        log "loadout-manager changed — rebuilding container..."
    fi

    bash "$SCRIPT_DIR/deploy-ui.sh" || fail "UI / loadout-manager rebuild failed (scripts/deploy-ui.sh)"
elif ! $UI_CHANGED && ! $PYTHON_CHANGED; then
    log "No UI/Python changes"
fi

# ── 6. Apply changed compose stacks ──────────────────────────────────────────
# Per changed file: the services in it that already have a container (running
# or stopped) and are not GPU services get pulled and `up -d` by name, except a
# stopped one that start-all.sh does not start (boot_starts): that one is only
# pulled. Never a bare `up -d`: that would create every default service in the
# file, including new ones nobody asked for.
GPU_STACK_CHANGED=""   # compose files whose GPU services were left alone
# a boot_starts setting that is not understood: said once, the run goes on
dify_problem=$(dify_at_boot_problem)
[[ -z "$dify_problem" ]] || err "$dify_problem"

# existing_services <compose-file>: services of the file that have a container.
# Compose errors are shown (not hidden) and make the function fail.
existing_services() {
    local full="$1" all existing svc
    all=$(docker compose -f "$full" --profile '*' config --services) || return 1
    existing=$(docker ps -a --format '{{.Names}}') || return 1
    for svc in $all; do
        if grep -qx -- "$(container_of "$(basename "$full")" "$svc")" <<< "$existing"; then echo "$svc"; fi
    done
}

# in_use <compose file> <service>: its container is running. A one-shot is exited
# by nature, so for one: a service it prepares (same name prefix) is running.
# Reads $existing (the file's services) and $running (container names).
in_use() {
    local other prefix="${2%%-*}"
    if ! is_one_shot "$2"; then
        grep -qx -- "$(container_of "$1" "$2")" <<< "$running"
        return
    fi
    for other in $existing; do
        if ! is_one_shot "$other" && [[ "$other" == "$prefix" || "$other" == "$prefix"-* ]] \
            && in_use "$1" "$other"; then
            return 0
        fi
    done
    return 1
}

# remember <compose file> [service...]: add the ones not listed yet, with "off"
# for one already opted out of (it runs anyway, so a retry restores it). The
# record is replaced only by a complete copy. Fails when it cannot be kept.
remember() {
    local file="$1" svc new=""
    shift
    [[ ! -e "$RUN_FILE" || ( -f "$RUN_FILE" && -r "$RUN_FILE" ) ]] || return 1
    for svc in "$@"; do
        grep -Eq "^$file $svc( off)?\$" "$RUN_FILE" 2>/dev/null && continue
        if opted_out "$file" "$svc"; then new+="$file $svc off"$'\n'; else new+="$file $svc"$'\n'; fi
    done
    [[ -n "$new" ]] || return 0
    if { : > "$RUN_FILE.tmp"; } 2>/dev/null \
        && { [[ ! -f "$RUN_FILE" ]] || cat "$RUN_FILE" >> "$RUN_FILE.tmp"; } 2>/dev/null \
        && { printf '%s' "$new" >> "$RUN_FILE.tmp"; } 2>/dev/null \
        && mv -f "$RUN_FILE.tmp" "$RUN_FILE" 2>/dev/null; then
        return 0
    fi
    rm -f "$RUN_FILE.tmp" 2>/dev/null || true
    return 1
}
# forget <compose file>: the stack applied, nothing of it is left to restore.
forget() {
    local rc=2
    [[ -f "$RUN_FILE" ]] || return 0
    if { : > "$RUN_FILE.tmp"; } 2>/dev/null; then
        rc=0
        grep -v "^$1 " "$RUN_FILE" >> "$RUN_FILE.tmp" 2>/dev/null || rc=$?
    fi
    # 0: the other stacks' lines are all written; 1: there are none. Anything else
    # (e.g. a full disk) leaves the record as it was.
    case "$rc" in
        0) mv -f "$RUN_FILE.tmp" "$RUN_FILE" 2>/dev/null && return 0 ;;
        1) rm -f "$RUN_FILE" "$RUN_FILE.tmp" 2>/dev/null && return 0 ;;
    esac
    rm -f "$RUN_FILE.tmp" 2>/dev/null || true
    warn "could not update $RUN_FILE; it still lists $1, so a retry would start those services again"
}

for entry in "${MOUNT_CHANGED[@]}"; do ID_BEFORE[${entry#* }]=$(container_id "${entry#* }"); done

if [[ -n "$COMPOSE_CHANGED" ]]; then
    log "Compose files changed:$COMPOSE_CHANGED"
    for c in prometheus alertmanager dcgm-exporter grafana; do ID_BEFORE[$c]=$(container_id "$c"); done

    for compose_file in $COMPOSE_CHANGED; do
        full="$BASE/$compose_file"
        [[ -f "$full" ]] || continue

        if [[ "$compose_file" == compose.loadout.yml ]]; then
            continue   # handled by deploy-ui.sh above
        fi
        if ! $MCP_TOKEN_OK && [[ "$compose_file" == compose.agentic.yml || "$compose_file" == compose.webui.yml ]]; then
            warn "$compose_file: skipped, MCP_AUTH_TOKEN is not set (see the error above)"
            continue
        fi

        if ! existing=$(existing_services "$full"); then
            fail "$compose_file: could not list services (docker compose / docker ps failed)"
            continue
        fi
        targets=()      # pulled, started if stopped, and recreated if changed
        databases=()    # pulled and started if stopped, never recreated
        stopped=()      # stopped and not started by a boot either: pulled only
        skipped_gpu=()
        if ! running=$(docker ps --format '{{.Names}}'); then
            fail "$compose_file: could not list running containers (docker ps failed)"
            continue
        fi
        failures_before=${#FAILURES[@]}
        # Only for the notice below and the retry: a failure here must not abort
        # the run (set -e) before the failure summary prints.
        all_defined=$(docker compose -f "$full" --profile '*' config --services | tr '\n' ' ') || all_defined=""
        # A retry: what was running before the failed or cut-short run counts as
        # running, also when that run left it stopped or without a container.
        for svc in $(recorded "$compose_file"); do
            [[ " $all_defined " == *" $svc "* ]] || continue
            running+=$'\n'"$(container_of "$compose_file" "$svc")"
            # never create a database container here (#233)
            grep -qx -- "$svc" <<< "$existing" || is_db_service "$compose_file" "$svc" \
                || existing+=$'\n'"$svc"
        done
        # Written before anything is touched.
        up_now=()
        for svc in $existing; do
            if ! is_gpu_service "$svc" && grep -qx -- "$(container_of "$compose_file" "$svc")" <<< "$running"; then
                up_now+=("$svc")
            fi
        done
        if ! remember "$compose_file" "${up_now[@]}"; then
            fail "$compose_file: not touched: cannot keep the record of what is running in $RUN_FILE (full disk, or permissions?). Without it a failed apply could leave services down."
            continue
        fi
        for svc in $existing; do
            if is_gpu_service "$svc"; then skipped_gpu+=("$svc")
            elif ! boot_starts "$compose_file" "$svc" && ! in_use "$compose_file" "$svc"; then stopped+=("$svc")
            elif is_db_service "$compose_file" "$svc"; then databases+=("$svc")
            else targets+=("$svc"); fi
        done
        # Services in the file that were never created, for the notice below.
        new_services=()
        for svc in $all_defined; do
            # what brings mcp-fetch and mcp-browser up brings these up too, see below
            [[ "$svc" != mcp-relay && "$svc" != mcp-egress ]] || continue
            # the overseer is opt-in: where it is not set up, it is not missing (#276)
            [[ "$svc" != openhands-overseer ]] || overseer_configured || continue
            # an init one-shot runs with its service (#68), it is not a service to start
            if [[ "$svc" == *-init-permissions && " $all_defined " == *" ${svc%-init-permissions} "* ]]; then
                continue
            fi
            grep -qx -- "$svc" <<< "$existing" || new_services+=("$svc")
        done

        if [[ ${#skipped_gpu[@]} -gt 0 ]]; then
            GPU_STACK_CHANGED="$GPU_STACK_CHANGED $compose_file"
            warn "$compose_file: leaving GPU services alone: ${skipped_gpu[*]}"
        fi
        if [[ ${#new_services[@]} -gt 0 ]]; then
            warn "$compose_file: not created, so not started here: ${new_services[*]}"
        fi
        # A service with a one-shot <svc>-init-permissions (caddy, minio, qdrant: #68)
        # runs as a non-root user on files that init hands it, so it is brought up
        # without --no-deps (compose then runs the init and waits for it; it is the
        # only dependency they have) and the init itself is not applied on its own.
        # mcp-fetch and mcp-browser too: their dependencies are mcp-relay and
        # mcp-egress, without which they cannot be reached or reach anything (#68), and
        # which a host that had the two servers before does not have yet.
        with_init=()
        kept=()
        for svc in "${targets[@]}"; do
            if [[ " $all_defined " == *" $svc-init-permissions "* || "$svc" == mcp-fetch || "$svc" == mcp-browser ]]; then
                with_init+=("$svc")
            elif [[ "$svc" != *-init-permissions || " $all_defined " != *" ${svc%-init-permissions} "* ]]; then
                kept+=("$svc")
            fi
        done
        targets=("${kept[@]}")
        # A database or Redis that a long-running service about to be applied depends
        # on is needed: a stopped one (left in $stopped above, e.g. dify-db) is
        # started like the others, a database without being recreated. One without a
        # container is not created here (#233), so what needs it is held back below.
        # A dependency is followed through what is applied, not through a service
        # that stays stopped (dify-web -> dify-api -> dify-db), and through one-shots,
        # which are normally exited and may have been pruned.
        via="${targets[*]} ${with_init[*]} ${databases[*]}"
        for svc in $all_defined; do ! is_one_shot "$svc" || via="$via $svc"; done
        missing=()   # needed, without a container
        idle=""      # stopped or without a container, and not needed
        for dep in $all_defined; do
            is_db_service "$compose_file" "$dep" || is_wait_only_service "$compose_file" "$dep" || continue
            if grep -qx -- "$dep" <<< "$existing"; then
                [[ " ${stopped[*]} " == *" $dep "* ]] || continue   # applied already
            fi
            needed=false
            for svc in "${targets[@]}" "${with_init[@]}"; do
                # a one-shot by itself does not get a database started
                ! is_one_shot "$svc" || continue
                if depends_on_any "$full" "$svc" "$dep" "$via"; then needed=true; break; fi
            done
            if ! $needed; then
                idle="$idle $dep"
            elif ! grep -qx -- "$dep" <<< "$existing"; then
                missing+=("$dep")
            else
                log "$compose_file: $dep is stopped, but a service being applied depends on it: starting it"
                if is_db_service "$compose_file" "$dep"; then databases+=("$dep")
                else targets+=("$dep"); fi
                kept=()
                for svc in "${stopped[@]}"; do [[ "$svc" == "$dep" ]] || kept+=("$svc"); done
                stopped=("${kept[@]}")
            fi
        done
        # A one-shot that needs one of the idle ones could only fail: not run.
        not_run=()
        kept=()
        for svc in "${targets[@]}"; do
            why=""
            ! is_one_shot "$svc" || why=$(blocked_by "$full" "$svc" "$idle" "$via")
            if [[ -n "$why" ]]; then
                not_run+=("$svc")
                warn "$compose_file: not run: $svc, which needs $why (stopped or not created, and no service being applied needs it). It runs when you next bring these services up."
            else kept+=("$svc"); fi
        done
        targets=("${kept[@]}")
        present=("${targets[@]}" "${with_init[@]}" "${databases[@]}" "${stopped[@]}" "${not_run[@]}")
        if [[ ${#stopped[@]} -gt 0 ]]; then
            warn "$compose_file: stopped, and start-all.sh does not start them either, so left stopped: ${stopped[*]}. They get the new definition when you next bring them up."
        fi
        if [[ ${#present[@]} -eq 0 ]]; then
            log "$compose_file: no existing non-GPU services to apply"
            continue
        fi

        log "Pulling images for $compose_file (${present[*]})..."
        # --ignore-buildable: locally built images (e.g. minio) have nothing to pull
        docker compose -f "$full" pull --quiet --ignore-buildable "${present[@]}" \
            || fail "$compose_file: image pull failed (${present[*]})"

        log "Applying $compose_file (${present[*]})..."
        # The MCP servers are built from docker/mcp, and `up` does not rebuild an image
        # whose tag exists. Stopped ones too, or a later `up` would run the old image.
        if [[ "$compose_file" == compose.agentic.yml ]] && $MCP_CHANGED; then
            mcp=()
            for svc in $existing; do [[ "$svc" != mcp-* ]] || mcp+=("$svc"); done
            if [[ ${#mcp[@]} -gt 0 ]]; then
                log "Building the MCP server images (${mcp[*]})..."
                docker compose -f "$full" build "${mcp[@]}" \
                    || fail "$compose_file: MCP image build failed (${mcp[*]})"
            fi
        fi
        if [[ "$compose_file" == compose.storage.yml ]]; then
            log "Building MinIO image from source (cached after the first build)..."
            docker compose -f "$full" build minio || fail "$compose_file: MinIO image build failed"
        fi
        if [[ "$compose_file" == compose.codegen.yml && " ${targets[*]} " == *" openhands-overseer "* ]]; then
            log "Building the OpenHands overseer image..."
            docker compose -f "$full" build openhands-overseer \
                || fail "$compose_file: OpenHands overseer image build failed; it keeps running the old one"
        fi
        # Databases and Redis first (scripts/lib/databases.sh): what depends on one
        # that is missing or does not get healthy is left as it is (#501 does the
        # same for a start).
        # A database is only started; Redis is recreated if it changed.
        wait_only=()
        kept=()
        for svc in "${targets[@]}"; do
            if is_wait_only_service "$compose_file" "$svc"; then wait_only+=("$svc")
            else kept+=("$svc"); fi
        done
        targets=("${kept[@]}")
        if [[ ${#databases[@]} -gt 0 ]]; then
            docker compose -f "$full" up -d --no-recreate --no-deps "${databases[@]}" \
                || fail "$compose_file: apply failed (${databases[*]})"
        fi
        if [[ ${#wait_only[@]} -gt 0 ]]; then
            docker compose -f "$full" up -d --no-deps "${wait_only[@]}" \
                || fail "$compose_file: apply failed (${wait_only[*]})"
        fi
        wait_for_services "$compose_file" "${databases[@]}" "${wait_only[@]}"
        for c in $UNHEALTHY_DBS; do
            fail "$compose_file: $c is not healthy (check: docker logs $c)"
        done
        for svc in "${missing[@]}"; do
            fail "$compose_file: $(container_of "$compose_file" "$svc") has no container, and update.sh does not create it (to create it: docker compose --env-file docker/.env -f docker/$compose_file up -d --no-recreate $svc)"
        done
        unavailable="$UNHEALTHY_SVCS ${missing[*]}"
        if [[ -n "${unavailable// /}" ]]; then
            kept=()
            kept_init=()
            for svc in "${targets[@]}" "${with_init[@]}"; do
                why=$(blocked_by "$full" "$svc" "$unavailable" "$via")
                if [[ -n "$why" ]]; then
                    fail "$compose_file: not applied: $svc, which depends on $why"
                elif [[ " ${with_init[*]} " == *" $svc "* ]]; then kept_init+=("$svc")
                else kept+=("$svc"); fi
            done
            targets=("${kept[@]}")
            with_init=("${kept_init[@]}")
        fi
        # First start what is stopped without recreating anything; then recreate
        # the non-database services only. --no-deps on every `up`: without it
        # compose also handles the dependencies, recreating a changed database,
        # and for a `condition: service_healthy` dependency (#290: langfuse ->
        # postgres, Dify -> dify-db / dify-redis) it fails outright when the
        # running database container predates its healthcheck, which is the
        # normal state here since databases are never recreated (#233).
        # Services never created are listed above as "not created".
        if [[ ${#targets[@]} -gt 0 ]]; then
            docker compose -f "$full" up -d --no-recreate --no-deps "${targets[@]}" \
                || fail "$compose_file: apply failed (${targets[*]})"
        fi
        if [[ ${#with_init[@]} -gt 0 ]]; then
            docker compose -f "$full" up -d "${with_init[@]}" \
                || fail "$compose_file: apply failed (${with_init[*]})"
        fi
        if [[ ${#targets[@]} -gt 0 ]]; then
            case "$compose_file" in
                compose.agentic.yml)
                    # Force-recreate n8n in case its image changed (not when the stack
                    # is applied only for a file of another service)
                    if [[ " ${targets[*]} " == *" n8n "* ]] && grep -qx docker/compose.agentic.yml <<< "$CHANGED"; then
                        docker compose -f "$full" up -d --force-recreate --no-deps n8n \
                            || fail "$compose_file: n8n recreate failed"
                    fi
                    ;;
                compose.storage.yml)
                    if [[ " ${targets[*]} " == *" langfuse "* ]]; then
                        docker compose -f "$full" up -d --force-recreate --no-deps langfuse \
                            || fail "$compose_file: langfuse recreate failed"
                    fi
                    ;;
            esac
            docker compose -f "$full" up -d --no-deps "${targets[@]}" \
                || fail "$compose_file: apply failed (${targets[*]})"
        fi
        for svc in "${databases[@]}" "${stopped[@]}"; do
            ! is_db_service "$compose_file" "$svc" || report_database "$full" "$svc"
        done
        [[ ${#FAILURES[@]} -ne $failures_before ]] || forget "$compose_file"
    done

    reload_monitoring

    # ── GPU stacks: never `up`. Re-activate through the manager, or say how. ──
    if [[ -n "$GPU_STACK_CHANGED" ]]; then
        loadout_read_state || true
        if [[ "${UPDATE_REACTIVATE_LOADOUT:-}" == "1" ]]; then
            if [[ -z "$LOADOUT_ACTIVE_PROFILE" ]]; then
                warn "GPU stack changed but no loadout is active; nothing to re-activate"
            elif [[ "$LOADOUT_ACTIVE_PROFILE" == "idle" ]]; then
                log "Active loadout is 'idle'; nothing on the GPUs to re-activate"
            else
                warn "Re-activating loadout '$LOADOUT_ACTIVE_PROFILE' through the API (its models reload)..."
                loadout_load_api_key   # docker/.env, when not exported (#394)
                loadout_activate "$LOADOUT_ACTIVE_PROFILE" \
                    || fail "re-activating '$LOADOUT_ACTIVE_PROFILE' failed (see above)"
            fi
        else
            warn "GPU stack files changed:$GPU_STACK_CHANGED"
            warn "  Running GPU services were NOT restarted, so the new config is not live yet."
            if [[ -n "$LOADOUT_ACTIVE_PROFILE" ]]; then
                warn "  Active loadout: $LOADOUT_ACTIVE_PROFILE. To apply, in a planned window:"
                warn "    curl -X POST $LOADOUT_API/activate/$LOADOUT_ACTIVE_PROFILE"
                warn "  Another run of update.sh does not do it once this one is recorded as applied."
            else
                warn "  No active loadout recorded; activate one from the UI when you want GPU services."
            fi
        fi
    fi
else
    log "No compose files changed"
fi
restart_changed

# ── 7. Summary ────────────────────────────────────────────────────────────────
echo ""
if [[ ${#FAILURES[@]} -gt 0 ]]; then
    echo -e "${RED}╔══════════════════════════════════════╗${NC}"
    echo -e "${RED}║      Update finished with errors     ║${NC}"
    echo -e "${RED}╚══════════════════════════════════════╝${NC}"
    echo ""
    for f in "${FAILURES[@]}"; do err "$f"; done
    echo ""
    print_manual
    # No record yet: remember where this run started, so the next run retries it
    # instead of reporting "Already up to date" (an existing record is kept).
    [[ -e "$STATE_FILE" ]] || echo "$FROM" > "$STATE_FILE" 2>/dev/null || true
    log "Commit: $(git log --oneline -1)"
    # a pinned run is retried pinned: a bare rerun would pull past the target
    pin=""
    [[ -z "$TARGET" ]] || pin=" --to $(git rev-parse --short "$TARGET")"
    log "Not recorded as applied: run scripts/update.sh$pin again after fixing the above; it retries these changes."
    [[ ! -s "$RUN_FILE" ]] || log "The retry also starts what was running before this run (listed in $RUN_FILE; delete a line to leave that service stopped)."
    exit 1
fi
# Everything up to AFTER is applied: the next run starts from here. The record
# goes first: cut short in between, the run is just repeated.
rm -f "$RUN_FILE" 2>/dev/null || warn "could not remove $RUN_FILE; the next run would start what it lists"
echo "$AFTER" > "$STATE_FILE" || warn "could not write $STATE_FILE; the next run will not know this one succeeded"
echo -e "${GREEN}╔══════════════════════════════════════╗${NC}"
echo -e "${GREEN}║           Update complete            ║${NC}"
echo -e "${GREEN}╚══════════════════════════════════════╝${NC}"
echo ""
log "Commit: $(git log --oneline -1)"
echo ""
print_manual
echo "  UI:   http://${WORKSTATION_HOST}:8800"
echo ""
} 9>&-
