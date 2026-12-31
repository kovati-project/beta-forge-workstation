#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 14 — Operations Runbook: Start All Services
# Starts AI workstation services in correct dependency order
#
# GPU services are NOT started directly. The loadout-manager owns them, so this
# script re-activates the loadout that was active when the box went down (from
# the manager's /status, or its state.json), and starts nothing on the GPUs if
# there is none (#123). If that loadout is already running it is left alone, and
# if it is only partly running just the stopped containers are started.
# A switch or Stop that a restart or power cut interrupted is said. When it came
# while the old loadout was being taken down, that loadout is started again.
#
# The loadout manager is not recreated in the middle of a loadout switch (#405) or
# of other work a restart would cut off (an image update, a secret rotation, ...):
# the script waits for it (DEPLOY_UI_SWITCH_WAIT, default 600 s, never more than
# the boot unit's time limit leaves), then leaves the manager as it is.
# It waits again before it reads which loadout to restore: a manager that has just
# started may still be checking what an interrupted switch left.
#
# Usage: bash scripts/start-all.sh

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log_step() { echo -e "${GREEN}[$(date +%H:%M:%S)]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }

# Configuration
COMPOSE="docker compose"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE="$(dirname "$SCRIPT_DIR")/docker"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
# The boot unit kills this script after TimeoutStartSec (a test keeps the two in step).
UNIT_START_TIMEOUT=600
# Kept back from that for what follows the wait for a loadout switch: the other
# stacks, and the 150 s without which Dify is not started.
SWITCH_WAIT_RESERVE=240
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
source "$REPO_ROOT/scripts/lib/env-file.sh"           # env_file_value: docker/.env values
export REPO_ROOT   # after env-file.sh, which notes whether the caller passed it
source "$REPO_ROOT/scripts/lib/loadout-state.sh"      # active loadout (#123)
source "$REPO_ROOT/scripts/lib/n8n-key.sh"            # n8n key cleanup (#134)
source "$REPO_ROOT/scripts/lib/langfuse-salt.sh"       # LANGFUSE_SALT (#197)
source "$REPO_ROOT/scripts/lib/mcp-token.sh"          # MCP_AUTH_TOKEN (#174)
source "$REPO_ROOT/scripts/lib/jupyter-token.sh"       # JUPYTER_TOKEN (compose.training.yml has no default)
source "$REPO_ROOT/scripts/lib/webui-admin.sh"          # WEBUI_ADMIN_PASSWORD (#245)
source "$REPO_ROOT/scripts/lib/databases.sh"            # DB_SERVICES, never recreated (#233)
source "$REPO_ROOT/scripts/lib/boot-services.sh"       # caddy_disabled; update.sh mirrors this script
source "$REPO_ROOT/scripts/lib/optional-services.sh"    # DISABLED_SERVICES (#385)
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"         # wait_seconds
source "$REPO_ROOT/scripts/lib/phase13-networks.sh"     # docker_isolates_gateway (#68)
source "$REPO_ROOT/scripts/lib/data-disk.sh"           # data_disk_check

unknown_disabled=$(unknown_disabled_services)
[ -z "$unknown_disabled" ] || log_error "DISABLED_SERVICES names no optional service: $unknown_disabled (optional: $OPTIONAL_SERVICES)"
dify_problem=$(dify_at_boot_problem)
[ -z "$dify_problem" ] || log_error "$dify_problem"

# Verify docker is running
if ! docker info &>/dev/null; then
    log_error "Docker is not running"
    exit 1
fi

# ── Pre-flight: docker/.env is complete (check only) ─────────────────────────
# First of all pre-flights: nothing is added to an incomplete settings file, and no
# stack is touched with one (lib/databases.sh).
require_db_settings "$REPO_ROOT/docker/.env" || exit 1

# ── Pre-flight: MCP_AUTH_TOKEN ───────────────────────────────────────────────
# The MCP servers refuse to start without it (#138) and restart-loop; open-webui
# also takes it. A docker/.env that predates it gets one added (nothing else is
# changed, an existing token is never rotated). Fail fast, before any stack is
# touched, if that is not possible.
log_step "Pre-flight: ensuring MCP_AUTH_TOKEN is set..."
ensure_mcp_token || exit 1

# compose.training.yml has no default for JUPYTER_TOKEN: the jupyterlab service refuses
# to start without one. Add it when missing (never rotated). This script never starts
# jupyterlab (a loadout does), so a failure is reported and everything else goes on.
ensure_jupyter_token || log_error "JUPYTER_TOKEN is not set: JupyterLab will refuse to start until it is (see above)"

# ── Pre-flight: WEBUI_ADMIN_PASSWORD (#245) ──────────────────────────────────
# With it, Open WebUI creates its admin account at start while it has no users, so a
# stranger on the LAN cannot claim the first-sign-up admin. Added when missing, never
# rotated; compose.webui.yml starts without it (page stays claimable), so go on if it fails.
log_step "Pre-flight: ensuring WEBUI_ADMIN_PASSWORD is set..."
ensure_webui_admin || log_error "WEBUI_ADMIN_PASSWORD is not set: the first visitor to Open WebUI becomes admin (see above)"

# ── Pre-flight: LANGFUSE_SALT (#197) ─────────────────────────────────────────
# compose.storage.yml has no default for it: the langfuse service refuses to start without
# one. Added when missing, never rotated. If that is not possible, report it and go on:
# the rest of the storage stack does not depend on it.
log_step "Pre-flight: ensuring LANGFUSE_SALT is set..."
ensure_langfuse_salt || log_error "LANGFUSE_SALT is not set: Langfuse will refuse to start until it is (see above)"

# ── Pre-flight: storage directories (check only) ─────────────────────────────
# Creating them, and their owners and modes, is deploy-time work: deploy-phase07.sh
# runs setup-storage-phase07.sh (#279). It used to run here on every start: a
# recursive sudo chown/chmod over all of /data/models (slow, marked every file
# executable, and under systemd sudo failed silently). Now only a cheap check that
# the bind-mounted directories exist; a missing one is reported and the start goes on.
STORAGE_ROOT="${STORAGE_ROOT:-/data}"
# A data disk that is not mounted leaves empty folders: start no stack on them.
data_disk_check "$STORAGE_ROOT" rw || { log_error "$DATA_DISK_SAYS"; log_error "  No stack was started. Restart containers that Docker started by itself once the disk is back."; exit 1; }
[ -z "$DATA_DISK_SAYS" ] || log_step "$DATA_DISK_SAYS"
missing_dirs=""
for d in datasets checkpoints unsloth/workspace unsloth/studio notebooks audio n8n n8n-files \
         models/vllm models/hf-cache models/whisper models/piper models/comfyui models/invokeai \
         outputs/comfyui outputs/invokeai outputs/upscaled outputs/rembg; do
    [ -d "$STORAGE_ROOT/$d" ] || missing_dirs="$missing_dirs $STORAGE_ROOT/$d"
done
if [ -n "$missing_dirs" ]; then
    log_error "Storage directories missing:$missing_dirs"
    log_error "  Services that mount them may fail or create them as root. Create them with: bash scripts/setup-storage-phase07.sh"
fi

# ── Pre-flight: n8n encryption key cleanup ───────────────────────────────────
# N8N_ENCRYPTION_KEY is no longer managed via docker/.env: n8n keeps its key in
# /data/n8n/config. A leftover line in docker/.env is dropped, but only when
# that file holds a key, and the file itself is never deleted (#134): it is the
# only copy of the key the stored credentials were encrypted with.
# Status 1: docker/.env is incomplete (also after a failed step above), start nothing
# from it. 2: only the line could not be removed (said above), go on.
n8n_rc=0
n8n_retire_env_key "$REPO_ROOT/docker/.env" || n8n_rc=$?
(( n8n_rc != 1 )) || exit 1

# ── Pre-flight: ghcr.io login for auth-gated images (e.g. kohya-ss) ─────────
# Only the optional kohya image needs it. A failed login (expired PAT, ghcr down,
# DNS not up yet at boot) is a warning, never a reason to start nothing (#405).
if [[ -n "$(env_file_value "$REPO_ROOT/docker/.env" GHCR_TOKEN)" ]]; then
    GHCR_TOKEN=$(env_file_value "$REPO_ROOT/docker/.env" GHCR_TOKEN)
    GHCR_USER=$(env_file_value "$REPO_ROOT/docker/.env" GHCR_USER)
    if [[ -n "$GHCR_TOKEN" && -n "$GHCR_USER" ]]; then
        log_step "Logging into ghcr.io as $GHCR_USER..."
        if ! echo "$GHCR_TOKEN" | docker login ghcr.io -u "$GHCR_USER" --password-stdin; then
            log_error "ghcr.io login failed (continuing): pulling the kohya image may fail until GHCR_TOKEN in docker/.env is renewed"
        fi
    fi
fi

# ── Pre-flight: remove containers whose images changed ───────────────────────
# docker compose up -d won't recreate a container whose image tag changed if
# the old container is still present. Force-remove known-changed containers
# (never a running GPU one, see below).
for cname in kohya langfuse n8n; do
    old_image=$(docker inspect "$cname" --format '{{.Config.Image}}' 2>/dev/null || true)
    case "$cname" in
        kohya)   expected="bmaltais/kohya-ss" ;;
        langfuse) expected="langfuse/langfuse:2" ;;
        n8n)     expected="n8nio/n8n" ;;
    esac
    if [[ -n "$old_image" && "$old_image" != *"$expected"* ]]; then
        # kohya is a GPU training container: `rm -f` on a running one kills the
        # training run. Only a stopped one is removed (#134); a running one
        # keeps its old image until its loadout is switched or re-activated.
        if [[ "$cname" == kohya ]] && container_running "$cname"; then
            log_step "$cname is running with an older image ($old_image); leaving it. It picks up the new image at its next loadout activation."
            continue
        fi
        log_step "Removing stale $cname container (image: $old_image)..."
        docker rm -f "$cname" 2>/dev/null || true
    fi
done

log_step "=== Starting AI Workstation Services ==="
log_step "Base directory: $BASE"
echo ""

# Function to start service with error handling
start_service() {
    local name=$1
    local file=$2
    
    if [ ! -f "$BASE/$file" ]; then
        log_error "File not found: $BASE/$file"
        return 1
    fi
    
    log_step "Starting $name..."
    $COMPOSE -f "$BASE/$file" up -d || {
        log_error "Failed to start $name"
        return 1
    }
}

# 1. Storage layer (everything depends on this)
# compose recreates a container only when its config or image changed (#279), so a
# start does not restart langfuse every time. Databases are never recreated.
log_step "Starting Storage stack (MinIO, Qdrant, PostgreSQL, Langfuse)..."
up_keeping_databases compose.storage.yml || exit 1
# With an unhealthy database, what depends on it was not started. The other stacks
# still are, and the run ends non-zero.
STORAGE_DB_DOWN="$UNHEALTHY_DBS"
sleep 5

# 2. Monitoring (start early to catch startup metrics)
start_service "Monitoring stack (Prometheus, Grafana, DCGM)" "compose.monitoring.yml" || exit 1
sleep 3

# 3. Authentication (before user-facing services)
log_step "Starting Authentication (Authentik)..."
up_keeping_databases compose.auth.yml || { log_error "Failed to start Authentication (Authentik)"; exit 1; }
# Authentik was not started then, so there is nothing to wait for below.
if [ -n "$UNHEALTHY_DBS" ]; then
    log_error "Stopping the startup: Authentik needs $UNHEALTHY_DBS, which is not healthy"
    exit 1
fi

# Wait for Authentik to be healthy (replaces a blind sleep; cold start can take ~60s).
# Uses the container healthcheck from compose.auth.yml when present, otherwise
# falls back to an HTTP probe on the published port (9080 -> 9000).
# Override the timeout with AUTHENTIK_WAIT_TIMEOUT (seconds, default 180).
AUTHENTIK_WAIT_TIMEOUT=$(wait_seconds "${AUTHENTIK_WAIT_TIMEOUT:-180}" 180 AUTHENTIK_WAIT_TIMEOUT)
AUTHENTIK_WAIT_INTERVAL=5
log_step "Waiting for Authentik to be healthy (timeout ${AUTHENTIK_WAIT_TIMEOUT}s)..."
authentik_waited=0
authentik_ready=false
while [ "$authentik_waited" -lt "$AUTHENTIK_WAIT_TIMEOUT" ]; do
    health=$(docker inspect authentik --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' 2>/dev/null || echo "missing")
    if [ "$health" = "healthy" ]; then
        authentik_ready=true
        break
    elif [ "$health" = "none" ] && curl -sf --max-time 5 http://localhost:9080/-/health/ready/ &>/dev/null; then
        authentik_ready=true
        break
    fi
    log_step "  Authentik not ready yet (status: $health, ${authentik_waited}/${AUTHENTIK_WAIT_TIMEOUT}s)..."
    sleep "$AUTHENTIK_WAIT_INTERVAL"
    authentik_waited=$((authentik_waited + AUTHENTIK_WAIT_INTERVAL))
done
if [ "$authentik_ready" != "true" ]; then
    log_error "Authentik did not become healthy within ${AUTHENTIK_WAIT_TIMEOUT}s (last status: $health)"
    log_error "  Inspect with: docker logs authentik --tail 100  (and: docker logs authentik-worker)"
    exit 1
fi
log_step "Authentik is ready"

# 4. Loadout Manager (GPU orchestrator)
# ai-loadout has a pinned subnet now (#161): an old-subnet network needs a one-time
# recreate, and `compose up` would otherwise stop loadout-manager and fail to replace it.
# shellcheck source=lib/loadout-network.sh
source "$REPO_ROOT/scripts/lib/loadout-network.sh"
check_loadout_network || { log_error "ai-loadout network needs a one-time recreate (see above)"; exit 1; }
# Never recreate the manager in the middle of a loadout switch (#405) or of its other
# work. A manager that is down or was never installed does not hold this up.
loadout_idle_wait   # DEPLOY_UI_SWITCH_WAIT
switch_left=$((UNIT_START_TIMEOUT - SWITCH_WAIT_RESERVE - SECONDS))
(( switch_left > 0 )) || switch_left=0
(( LOADOUT_IDLE_WAIT <= switch_left )) || LOADOUT_IDLE_WAIT=$switch_left
WAIT_UNFINISHED=0
manager_up=(up -d)
if ! loadout_wait_idle; then
    WAIT_UNFINISHED=1
    START_FAILED=1
    manager_up=(up -d --no-recreate)   # starts a stopped or missing one, replaces none
    log_error "${LOADOUT_IDLE_WHAT^} has not finished after ${LOADOUT_IDLE_WAIT}s: not recreating the Loadout Manager, which would break it off"
    log_error "  Once $LOADOUT_API/status shows no switch and nothing under busy: bash scripts/start-all.sh  (safe to run again)"
    log_error "  If this was the boot unit, which is failed now: sudo systemctl start ai-workstation"
fi
log_step "Starting Loadout Manager (GPU orchestrator)..."
$COMPOSE -f "$BASE/compose.loadout.yml" "${manager_up[@]}" || {
    log_error "Failed to start Loadout Manager"
    exit 1
}
sleep 3

# 5. Verify Loadout Manager is ready
log_step "Waiting for Loadout Manager to be ready..."
for i in {1..30}; do
    if curl -sf --max-time 5 http://localhost:8800/health &>/dev/null; then
        log_step "Loadout Manager is ready"
        break
    fi
    if [ $i -eq 30 ]; then
        log_error "Loadout Manager failed to start"
        exit 1
    fi
    sleep 1
done

# 5b. Caddy, the HTTPS front door for https://*.ai.local (#279). The systemd
# unit's ExecStop runs `down` on compose.caddy.yml, which removes the container,
# and nothing else recreates it, so after a reboot every *.ai.local app was
# unreachable. It joins ai-auth (Authentik, above) and ai-loadout (the loadout
# manager, just started), so it starts here. Only once phase 13 has deployed the
# Caddyfile, unless CADDY_ENABLED=false; a failure here is reported, not fatal.
CADDYFILE="${CADDYFILE:-/data/caddy/Caddyfile}"
if caddy_disabled; then
    log_step "Caddy is disabled (CADDY_ENABLED=false); not starting it."
elif [ ! -f "$BASE/compose.caddy.yml" ]; then
    log_step "No compose.caddy.yml; not starting Caddy."
elif [ ! -f "$CADDYFILE" ]; then
    log_step "Caddy not started: $CADDYFILE is not deployed yet (bash scripts/deploy-phase13.sh deploys it)."
else
    log_step "Starting Caddy (HTTPS reverse proxy)..."
    $COMPOSE -f "$BASE/compose.caddy.yml" up -d || log_error "Caddy failed to start; https://*.ai.local is down. Check: docker logs caddy"
fi

# 6. Restore the persisted GPU loadout (never force a default one)
# The manager restored active_profile from /data/loadout-manager/state.json when
# it started; /status reports it. Fall back to the file if the API is unreadable.
# Only GPU stacks are involved: no compose.inference/training/studio `up` here.
# The POSTs below (/activate, /api/services/whisper-stt/start) need the API key
# when LOADOUT_REQUIRE_AUTH is on: take it from docker/.env unless exported (#394).
loadout_load_api_key
# how long to wait for a resumed loadout's switch (below): environment, else docker/.env
# The whole value is taken (quotes and a trailing comment aside): "2m" is not 2.
LOADOUT_SWITCH_WAIT="${LOADOUT_SWITCH_WAIT:-$(env_file_value "$BASE/.env" LOADOUT_SWITCH_WAIT)}"
GPU_NOTE=""
# The manager that was just started may be checking what an interrupted switch left
# (`busy`): what it has on record is not decided until then.
switch_left=$((UNIT_START_TIMEOUT - SWITCH_WAIT_RESERVE - SECONDS))
(( switch_left > 0 )) || switch_left=0
(( LOADOUT_IDLE_WAIT <= switch_left )) || LOADOUT_IDLE_WAIT=$switch_left
STILL_BUSY=0
loadout_wait_idle "reading which loadout to restore" || STILL_BUSY=1
STATE_READ=1
loadout_read_state || STATE_READ=0
# A loadout that update-system.sh stopped for a driver update (#406). Used only when
# nothing was chosen or stopped since. The record stays until the switch has
# succeeded: a refused or failed one is reported and tried once more by the next
# start (one attempt per start), until a loadout is activated or stopped.
RESUME_PROFILE=""
[ "$STATE_READ" = 1 ] && RESUME_PROFILE=$(loadout_resume_profile)
if [ -n "$RESUME_PROFILE" ]; then
    if loadout_resume_superseded; then
        log_step "Not resuming '$RESUME_PROFILE' (stopped for a driver update): a loadout was chosen since."
        rm -f "$(loadout_resume_file)"
        RESUME_PROFILE=""
    else
        log_step "Resuming '$RESUME_PROFILE', stopped for a driver update."
        LOADOUT_ACTIVE_PROFILE="$RESUME_PROFILE"
        LOADOUT_RUNNING_SERVICES=""
    fi
fi
# A switch or Stop that a restart of the manager cut off. The manager has corrected
# its record since. The loadout that was still on record when the restart came (it
# came during the teardown) is restored, as it was before records were corrected,
# unless something was chosen since: the manager forgets that loadout at the next
# switch, also one that fails, and at a Stop, and a resume marker goes first.
if [ "$STATE_READ" = 1 ] && [ -n "$LOADOUT_INTERRUPTED" ]; then
    interrupted="a Stop"
    if [ -n "$LOADOUT_INTERRUPTED_TO" ]; then
        interrupted="a switch to '$LOADOUT_INTERRUPTED_TO'"
        [ -z "$LOADOUT_INTERRUPTED_FROM" ] || interrupted="a switch from '$LOADOUT_INTERRUPTED_FROM' to '$LOADOUT_INTERRUPTED_TO'"
    fi
    log_step "Loadout manager: $interrupted was interrupted by a restart."
    if [ -z "$RESUME_PROFILE" ] && [ -n "$LOADOUT_BOOT_RESTORE" ] && [ "$LOADOUT_SWITCHING" != "true" ]; then
        restore=0
        if [ "$LOADOUT_ACTIVE_PROFILE" = "$LOADOUT_BOOT_RESTORE" ]; then
            restore=1   # partly taken down
        elif [ -z "$LOADOUT_ACTIVE_PROFILE" ]; then
            still_up=""
            for svc in $LOADOUT_BOOT_UNLESS_RUNNING; do
                if container_running "$svc"; then still_up="$still_up $svc"; fi
            done
            if [ -z "$still_up" ]; then
                restore=1
            else
                log_step "  Not restoring '$LOADOUT_BOOT_RESTORE': running:$still_up"
            fi
        fi
        if [ "$restore" = 1 ]; then
            log_step "  '$LOADOUT_BOOT_RESTORE' was still on record then: restoring it."
            # what the record listed then: the code below does with it what it always did
            LOADOUT_ACTIVE_PROFILE=$LOADOUT_BOOT_RESTORE
            LOADOUT_RUNNING_SERVICES=$LOADOUT_BOOT_SERVICES
        fi
    fi
fi
if [ "$STATE_READ" = 0 ]; then
    GPU_NOTE="loadout state unreadable (no /status, no $LOADOUT_STATE_FILE)"
    log_step "No GPU loadout restored: $GPU_NOTE. Nothing started on the GPUs."
elif [ "$LOADOUT_SWITCHING" = "true" ] || { [ $((WAIT_UNFINISHED + STILL_BUSY)) != 0 ] && { [ "$LOADOUT_SOURCE" != api ] || [ -n "$LOADOUT_BUSY" ]; }; }; then
    # state.json records neither a switch nor other work: without the manager's answer
    # what was seen above may still be running
    in_progress="a loadout switch"
    [ "$LOADOUT_SWITCHING" = "true" ] || in_progress=${LOADOUT_BUSY:-$LOADOUT_IDLE_WHAT}
    GPU_NOTE="$in_progress is already in progress"
    log_step "Loadout manager: $GPU_NOTE; leaving the GPUs alone."
    # a switch restores the GPUs itself; other work that did not end leaves them unrestored
    [ "$LOADOUT_SWITCHING" = "true" ] || START_FAILED=1
elif [ -z "$LOADOUT_ACTIVE_PROFILE" ]; then
    GPU_NOTE="no active loadout recorded (source: $LOADOUT_SOURCE)"
    log_step "No active loadout recorded; nothing started on the GPUs."
    log_step "  Pick one in the UI (http://${WORKSTATION_HOST}:8800) or: curl -X POST $LOADOUT_API/activate/<profile>"
elif [ "$LOADOUT_ACTIVE_PROFILE" = "idle" ]; then
    GPU_NOTE="active loadout is 'idle'"
    log_step "Active loadout is 'idle'; nothing started on the GPUs."
else
    up_svcs="" down_svcs=""
    for svc in $LOADOUT_RUNNING_SERVICES; do
        if container_running "$svc"; then up_svcs="$up_svcs $svc"
        # opted out since the loadout started (DISABLED_SERVICES): stays down
        elif service_disabled "$svc"; then log_step "  $svc is in DISABLED_SERVICES; not starting it."
        else down_svcs="$down_svcs $svc"; fi
    done
    if [ -z "$up_svcs" ]; then
        # Nothing of the loadout is up (the normal case at boot): have the
        # manager bring the whole profile up.
        log_step "Activating persisted loadout '$LOADOUT_ACTIVE_PROFILE' (source: $LOADOUT_SOURCE)..."
        if loadout_activate "$LOADOUT_ACTIVE_PROFILE"; then
            GPU_NOTE="loadout '$LOADOUT_ACTIVE_PROFILE' activating (models keep loading in the background)"
            if [ -z "$RESUME_PROFILE" ]; then
                sleep 8  # vLLM keeps loading in the background; clients retry until it is up
            else
                # /activate only accepts the switch. Its outcome is waited for
                # after the other stacks are up, before the record is dropped.
                RESUME_ACCEPTED="$RESUME_PROFILE"
            fi
        else
            log_error "Failed to activate '$LOADOUT_ACTIVE_PROFILE'; GPUs left idle"
            GPU_NOTE="activating '$LOADOUT_ACTIVE_PROFILE' FAILED"
            START_FAILED=1
        fi
    elif [ -z "$down_svcs" ]; then
        GPU_NOTE="loadout '$LOADOUT_ACTIVE_PROFILE' already running, left as is"
        log_step "Loadout '$LOADOUT_ACTIVE_PROFILE' is already running ($LOADOUT_RUNNING_SERVICES); not restarting it."
        # A switch that was interrupted can leave a loadout partly started: what it
        # does not have is not in running_services.
        if [ "$LOADOUT_INTERRUPTED_LOADOUT" = "$LOADOUT_ACTIVE_PROFILE" ]; then
            incomplete=""
            for svc in $LOADOUT_NOT_RUNNING; do
                if ! container_running "$svc" && ! service_disabled "$svc"; then incomplete="$incomplete $svc"; fi
            done
            if [ -n "$incomplete" ]; then
                log_error "Loadout '$LOADOUT_ACTIVE_PROFILE' is incomplete after an interrupted switch; not running:$incomplete"
                log_error "  Stop it (Stop All in the UI), then activate it again."
                GPU_NOTE="loadout '$LOADOUT_ACTIVE_PROFILE' INCOMPLETE; not running:$incomplete"
            fi
        fi
    else
        # Partly up (for example vllm-embed exited and the model is healthy).
        # Re-activating would take down every managed stack and reload the
        # healthy model (minutes of downtime). Start only the stopped
        # containers, with the config they were created with, like the Docker
        # restart policy would. A service with no container at all needs the
        # manager to create it, which is a whole-profile activation: that is
        # left to the operator. Whisper is the exception (#250, #279): it is an
        # optional loadout member with no model to reload, so when the active
        # loadout has it (it is in running_services) and its container is gone,
        # the manager creates it on its own (POST /api/services/whisper-stt/start,
        # which it refuses for a loadout without whisper). A loadout without
        # whisper never gets here with it: it is not in running_services.
        log_step "Loadout '$LOADOUT_ACTIVE_PROFILE' is partly running (up:$up_svcs; down:$down_svcs); starting only the stopped containers."
        missing="" started=""
        for svc in $down_svcs; do
            if [ "$svc" = whisper ] && ! container_exists whisper; then
                log_step "Whisper is in loadout '$LOADOUT_ACTIVE_PROFILE' but has no container; asking the loadout manager to create it."
                if loadout_start_service whisper-stt; then
                    started="$started whisper"
                else
                    log_error "Could not start whisper through the loadout manager"
                    missing="$missing whisper"
                fi
            elif ! container_exists "$svc"; then
                missing="$missing $svc"
            elif docker start "$svc" >/dev/null; then
                started="$started $svc"
            else
                log_error "docker start $svc failed"
                missing="$missing $svc"
            fi
        done
        if [ -n "$missing" ]; then
            log_error "Could not start:$missing (no container, or it failed to start). The healthy part of '$LOADOUT_ACTIVE_PROFILE' was left running."
            log_error "  To re-create the whole loadout (reloads every model): curl -X POST $LOADOUT_API/activate/$LOADOUT_ACTIVE_PROFILE"
            GPU_NOTE="loadout '$LOADOUT_ACTIVE_PROFILE' PARTLY running; not started:$missing"
            START_FAILED=1
        else
            GPU_NOTE="loadout '$LOADOUT_ACTIVE_PROFILE' was partly running; restarted$started, left the rest as is"
        fi
    fi
fi

# 7. Training support services that do not use a GPU. Kohya, JupyterLab and the
# trainers sit behind compose profiles and run only inside a training loadout.
if service_disabled label-studio; then
    log_step "Label Studio is in DISABLED_SERVICES; not starting it."
elif [ -f "$BASE/compose.training.yml" ]; then
    log_step "Starting Label Studio (CPU)..."
    $COMPOSE -f "$BASE/compose.training.yml" up -d label-studio || log_error "Label Studio failed to start (optional)"
    sleep 3
fi

# 9. Start webui and agentic services
start_service "Web UI (Open WebUI, SearXNG)" "compose.webui.yml" || exit 1
log_step "Starting agentic services (n8n, MCP servers)..."
# No --force-recreate (#279): it restarted n8n and the MCP servers on every start,
# cutting off running workflows; compose recreates them when their config changed.
# A failure here is reported and makes the final exit non-zero (#188), but the
# remaining stacks are still started: n8n and the MCP servers are not a
# prerequisite of the web UI, codegen or voice.
agentic_services="n8n"
# mcp-fetch and mcp-browser need Docker 28 for their network (#68). compose creates the
# networks of all the services on one `up` before any container, so naming them to an
# older one could keep n8n down too. Version unreadable: left out, as deploy-phase08.sh.
mcp_docker=0 mcp_left_out="" mcp_running=""
if ! service_disabled mcp-fetch || ! service_disabled mcp-browser; then
    # not reading the version may pass (a busy daemon at boot): ask for a few seconds
    for attempt in 1 2 3 4 5; do
        mcp_docker=0
        docker_isolates_gateway || mcp_docker=$?
        if [ "$mcp_docker" != 2 ] || [ "$attempt" = 5 ]; then break; fi
        sleep 2
    done
fi
for svc in mcp-filesystem mcp-fetch mcp-browser; do
    if service_disabled "$svc"; then
        log_step "  $svc is in DISABLED_SERVICES; not starting it."
    elif [ "$mcp_docker" != 0 ] && [ "$svc" != mcp-filesystem ]; then
        mcp_left_out="${mcp_left_out:+$mcp_left_out and }$svc"
        ! container_running "$svc" || mcp_running="${mcp_running:+$mcp_running and }$svc"
    else
        agentic_services="$agentic_services $svc"
    fi
done
if [ -n "$mcp_left_out" ]; then
    mcp_skip="Not starting $mcp_left_out" mcp_summary="not started"
    if [ -n "$mcp_running" ]; then
        mcp_skip="Leaving $mcp_left_out untouched, not started or recreated (running now: $mcp_running)"
        mcp_summary="left untouched"
    fi
    if [ "$mcp_docker" = 1 ]; then
        log_error "$mcp_skip: Docker 28 or newer is needed, as older ones cannot isolate their network."
    else
        log_error "$mcp_skip: Docker's version, which must be 28 or newer for them, could not be read: docker version --format '{{.Server.Version}}'"
    fi
    log_error "  The same for mcp-egress and mcp-relay, which only serve them. Upgrade Docker, or put both in DISABLED_SERVICES (docker/.env)."
    START_FAILED=1
elif ! service_disabled mcp-fetch || ! service_disabled mcp-browser; then
    agentic_services="$agentic_services mcp-egress mcp-relay"   # the way in and out of those two
fi
# shellcheck disable=SC2086  # one word per service
if ! $COMPOSE -f "$BASE/compose.agentic.yml" up -d $agentic_services; then
    log_error "Agentic services (n8n, MCP servers) failed to start; continuing with the other stacks"
    log_error "  Inspect with: docker compose -f docker/compose.agentic.yml ps  (and: docker logs <service>)"
    AGENTIC_FAILED=1
    START_FAILED=1
fi
if service_disabled openhands; then
    log_step "OpenHands is in DISABLED_SERVICES; not starting it."
else
    log_step "Starting code generation services (OpenHands)..."
    $COMPOSE -f "$BASE/compose.codegen.yml" up -d openhands || echo "Code generation services failed (optional)"
    # The overseer is behind a compose profile, and a stop of the systemd unit removes
    # its container, so it is named here. deploy-phase11.sh creates its data directory.
    if overseer_configured; then
        if [ -d "${OVERSEER_DATA_DIR:-/data/openhands/overseer}" ]; then
            log_step "Starting the OpenHands overseer (it waits for OpenHands to be healthy)..."
            $COMPOSE -f "$BASE/compose.codegen.yml" up -d openhands-overseer \
                || log_error "OpenHands overseer failed to start (optional); see: docker logs openhands-overseer"
        else
            log_error "OVERSEER_API_TOKEN is set, but the overseer is not set up; run: bash scripts/deploy-phase11.sh"
        fi
    fi
    sleep 3
fi

# 10. Start voice services
# Piper is CPU, so it is always on. Whisper (speech-to-text) uses GPU memory, so
# it belongs to the loadouts (compose.inference.yml) and comes up with the
# loadout re-activated above; it is never started here (#250). A `whisper`
# container left in the old ai-voice project is outside every loadout: remove it.
legacy_whisper=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' whisper 2>/dev/null || true)
if [ "$legacy_whisper" = "ai-voice" ]; then
    log_step "Removing the legacy whisper container (ai-voice); whisper now starts with its loadout."
    docker rm -f whisper >/dev/null 2>&1 || log_error "Could not remove the legacy whisper container; it holds GPU memory outside a loadout"
fi
if [ -f "$BASE/compose.voice.yml" ]; then
    voice_services="piper piper-openai"
    log_step "Starting voice services ($voice_services)..."
    if ! $COMPOSE -f "$BASE/compose.voice.yml" up -d $voice_services; then
        log_error "Voice services ($voice_services) failed to start; continuing"
        log_error "  Inspect with: docker compose -f docker/compose.voice.yml ps  (and: docker logs <service>)"
        VOICE_FAILED=1
        START_FAILED=1
    fi
    sleep 2
fi

# The resumed loadout's switch (#406): the record is dropped only once it succeeded.
if [ -n "${RESUME_ACCEPTED:-}" ]; then
    log_step "Waiting for the switch to '$RESUME_ACCEPTED'..."
    switch_rc=0
    loadout_wait_switched "$RESUME_ACCEPTED" || switch_rc=$?
    case "$switch_rc" in
        0) rm -f "$(loadout_resume_file)" ;;
        1) log_error "Resuming '$RESUME_ACCEPTED' FAILED; GPUs not restored. The next start tries once more unless you activate or stop a loadout first."
           log_error "  Retry now: curl -X POST $LOADOUT_API/activate/$RESUME_ACCEPTED"
           GPU_NOTE="activating '$RESUME_ACCEPTED' FAILED"
           START_FAILED=1 ;;
        *) log_step "The switch to '$RESUME_ACCEPTED' has not finished; check $LOADOUT_API/status. The record is kept."
           GPU_NOTE="loadout '$RESUME_ACCEPTED' still switching" ;;
    esac
fi

# 11. Dify, only with DIFY_AT_BOOT=true. Last, after the resumed loadout's wait, and
# time-limited: compose waits for the health conditions between the services named on
# one `up` (dify-api -> worker, beat, web), --no-deps or not, and a dify-api that never
# gets healthy would hold it until systemd killed this script. Its database and Redis
# come first and the database is never recreated; what depends on an unhealthy one is
# not started. (Its keys were added by the MCP_AUTH_TOKEN pre-flight above.)
DIFY_FAILED=0
DIFY_TIME_RESERVE=90   # kept back for the health check and the summary
DIFY_MIN_TIME=60       # with less left than this, Dify is not started at all
if dify_at_boot; then
    # SECONDS: how long this script has run
    dify_left=$((UNIT_START_TIMEOUT - DIFY_TIME_RESERVE - SECONDS))
    # the most the step may take, whatever is left (database wait included)
    dify_budget=$(db_wait_seconds DIFY_START_TIMEOUT 300 1 3600)
    if [ "$dify_left" -lt "$DIFY_MIN_TIME" ]; then
        log_error "Dify not started: the start has taken ${SECONDS}s, too close to the boot unit's ${UNIT_START_TIMEOUT}s limit"
        log_error "  Start it with: bash scripts/start-all.sh  (safe to run again)"
        DIFY_FAILED=1
    else
        [ "$dify_budget" -le "$dify_left" ] || dify_budget=$dify_left
        log_step "Starting Dify (DIFY_AT_BOOT=true, at most ${dify_budget}s)..."
        dify_rc=0
        # `timeout` cannot run a shell function, so a child shell loads what the step
        # needs. DISABLED_SERVICES="": Dify has no optional service; a name listed
        # there is reported above, and update.sh and healthcheck.sh ignore it too.
        # In the background, with the trap: `timeout` puts the step in a process group
        # of its own (to stop all of it), which Ctrl-C at a terminal does not reach.
        (
            export -f log_step log_error
            export RED GREEN NC
            DISABLED_SERVICES="" exec timeout --kill-after=10 "$dify_budget" bash -c '
                for lib in loadout-state optional-services databases; do
                    source "$REPO_ROOT/scripts/lib/$lib.sh"
                done
                up_keeping_databases compose.agentic.yml dify- && [ -z "$UNHEALTHY_DBS" ]'
        ) &
        dify_pid=$!
        trap 'kill "$dify_pid" 2>/dev/null; exit 130' INT
        wait "$dify_pid" || dify_rc=$?
        trap - INT
        case "$dify_rc" in
            0) ;;
            124|137)   # stopped by timeout (137: it needed SIGKILL)
                log_error "Dify did not start within ${dify_budget}s; it may still be starting"
                log_error "  Services that were still waiting (on dify-api, say) are NOT started."
                log_error "  Check: docker logs dify-api (and dify-db). Once healthy: bash scripts/start-all.sh"
                DIFY_FAILED=1 ;;
            *)  log_error "Dify did not start completely; continuing"
                log_error "  Inspect with: docker compose -f docker/compose.agentic.yml ps  (and: docker logs <service>)"
                DIFY_FAILED=1 ;;
        esac
    fi
    [ "$DIFY_FAILED" = 0 ] || START_FAILED=1
fi

echo ""
log_step "=== Startup Complete ==="
echo ""
echo "Service URLs:"
echo "  Open WebUI:     http://${WORKSTATION_HOST}:3000"
echo "  Grafana:        https://ai.local/grafana/ (port 3001 is loopback only)"
echo "  n8n:            https://ai.local/n8n/ (port 5678 is loopback only)"
echo "  Loadout Status: http://${WORKSTATION_HOST}:8800/status"
echo ""
log_step "Running health check..."
bash "$SCRIPT_DIR/healthcheck.sh" || true

echo ""
log_step "GPU loadout: ${GPU_NOTE}"
if [ "${START_FAILED:-0}" = "1" ]; then
    [ -n "$STORAGE_DB_DOWN" ] && log_error "  Unhealthy database(s): $STORAGE_DB_DOWN. Storage services that depend on them were not started."
    [ "${AGENTIC_FAILED:-0}" = "1" ] && log_error "  The agentic stack (n8n, MCP servers) is NOT running."
    [ -n "$mcp_left_out" ] && log_error "  $mcp_left_out: $mcp_summary, because of the Docker version."
    [ "$WAIT_UNFINISHED" = 1 ] && log_error "  The Loadout Manager was not recreated: $LOADOUT_IDLE_WHAT had not finished."
    [ "${VOICE_FAILED:-0}" = "1" ] && log_error "  The voice services (Piper text-to-speech) are NOT fully running."
    [ "$DIFY_FAILED" = "1" ] && log_error "  Dify is NOT fully running."
    log_error "Startup finished with errors (see above)."
    exit 1
fi
log_step "Startup complete. Services may still be initializing — wait 30s before heavy use."
