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
export REPO_ROOT
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
source "$REPO_ROOT/scripts/lib/loadout-state.sh"      # active loadout (#123)
source "$REPO_ROOT/scripts/lib/n8n-key.sh"            # n8n key cleanup (#134)
source "$REPO_ROOT/scripts/lib/langfuse-salt.sh"       # LANGFUSE_SALT (#197)
source "$REPO_ROOT/scripts/lib/mcp-token.sh"          # MCP_AUTH_TOKEN (#174)
source "$REPO_ROOT/scripts/lib/jupyter-token.sh"       # JUPYTER_TOKEN (compose.training.yml has no default)
source "$REPO_ROOT/scripts/lib/webui-admin.sh"          # WEBUI_ADMIN_PASSWORD (#245)
source "$REPO_ROOT/scripts/lib/databases.sh"            # DB_SERVICES, never recreated (#233)
source "$REPO_ROOT/scripts/lib/boot-services.sh"       # caddy_disabled; update.sh mirrors this script
source "$REPO_ROOT/scripts/lib/optional-services.sh"    # DISABLED_SERVICES (#385)

unknown_disabled=$(unknown_disabled_services)
[ -z "$unknown_disabled" ] || log_error "DISABLED_SERVICES names no optional service: $unknown_disabled (optional: $OPTIONAL_SERVICES)"

# Verify docker is running
if ! docker info &>/dev/null; then
    log_error "Docker is not running"
    exit 1
fi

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
n8n_retire_env_key "$REPO_ROOT/docker/.env"

# ── Pre-flight: ghcr.io login for auth-gated images (e.g. kohya-ss) ─────────
# Only the optional kohya image needs it. A failed login (expired PAT, ghcr down,
# DNS not up yet at boot) is a warning, never a reason to start nothing (#405).
if grep -q "^GHCR_TOKEN=" "$REPO_ROOT/docker/.env" 2>/dev/null; then
    GHCR_TOKEN=$(grep "^GHCR_TOKEN=" "$REPO_ROOT/docker/.env" | cut -d= -f2-)
    GHCR_USER=$(grep "^GHCR_USER=" "$REPO_ROOT/docker/.env" | cut -d= -f2-)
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

# wait_db_healthy <container>: give a database that was just started its
# healthcheck before its clients start (they are started with --no-deps, so
# compose does not wait for them). DB_WAIT_TIMEOUT seconds, default 180.
wait_db_healthy() {
    local name="$1" waited=0 health limit="${DB_WAIT_TIMEOUT:-180}"
    while true; do
        health=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$name" 2>/dev/null) || return 0
        case "$health" in starting|unhealthy) ;; *) return 0 ;; esac
        [ "$waited" -lt "$limit" ] || return 1
        sleep 2
        waited=$((waited + 2))
    done
}

# up_keeping_databases <compose file>: `up -d` on the file's default services, except
# that a database container is only created when it is missing and started when it is
# stopped, never recreated (#233, #406). update.sh leaves a new database image or
# definition for the operator to apply after a backup; a start must not do it instead.
up_keeping_databases() {
    local file="$1" full="$BASE/$1" all svc container
    local -a kept_dbs=() new_dbs=() with_init=() others=()
    all=$($COMPOSE -f "$full" config --services) || return 1
    for svc in $all; do
        if service_disabled "$svc"; then
            log_step "  $svc is in DISABLED_SERVICES; not starting it."
        elif is_db_service "$file" "$svc"; then
            if container_exists "$(container_of "$file" "$svc")"; then kept_dbs+=("$svc")
            else new_dbs+=("$svc"); fi
        elif [[ "$svc" == *-init-permissions ]] && grep -qx -- "${svc%-init-permissions}" <<< "$all"; then
            continue  # a one-shot that runs with its service (#68), never on its own
        elif grep -qx -- "$svc-init-permissions" <<< "$all"; then with_init+=("$svc")
        else others+=("$svc"); fi
    done

    # A new database gets its dependencies: qdrant's init has to hand it its volume.
    # An existing one does not (--no-deps), which keeps that init away from a
    # container that may predate the non-root qdrant.
    if [ "${#kept_dbs[@]}" -gt 0 ]; then
        $COMPOSE -f "$full" up -d --no-recreate --no-deps "${kept_dbs[@]}" || return 1
    fi
    if [ "${#new_dbs[@]}" -gt 0 ]; then
        $COMPOSE -f "$full" up -d --no-recreate "${new_dbs[@]}" || return 1
    fi
    for svc in "${kept_dbs[@]}" "${new_dbs[@]}"; do
        container=$(container_of "$file" "$svc")
        if ! wait_db_healthy "$container"; then
            log_error "$container is not healthy yet; check: docker logs $container"
            START_FAILED=1
        fi
    done
    # Init-backed services without --no-deps, so compose runs the init first (their
    # only dependency). Everything else with it, so no database is recreated on the way.
    if [ "${#with_init[@]}" -gt 0 ]; then
        $COMPOSE -f "$full" up -d "${with_init[@]}" || return 1
    fi
    if [ "${#others[@]}" -gt 0 ]; then
        $COMPOSE -f "$full" up -d --no-deps "${others[@]}" || return 1
    fi
}

# 1. Storage layer (everything depends on this)
# compose recreates a container only when its config or image changed (#279), so a
# start does not restart langfuse every time. Databases are never recreated.
log_step "Starting Storage stack (MinIO, Qdrant, PostgreSQL, Langfuse)..."
up_keeping_databases compose.storage.yml || exit 1
sleep 5

# 2. Monitoring (start early to catch startup metrics)
start_service "Monitoring stack (Prometheus, Grafana, DCGM)" "compose.monitoring.yml" || exit 1
sleep 3

# 3. Authentication (before user-facing services)
log_step "Starting Authentication (Authentik)..."
up_keeping_databases compose.auth.yml || { log_error "Failed to start Authentication (Authentik)"; exit 1; }

# Wait for Authentik to be healthy (replaces a blind sleep; cold start can take ~60s).
# Uses the container healthcheck from compose.auth.yml when present, otherwise
# falls back to an HTTP probe on the published port (9080 -> 9000).
# Override the timeout with AUTHENTIK_WAIT_TIMEOUT (seconds, default 180).
AUTHENTIK_WAIT_TIMEOUT="${AUTHENTIK_WAIT_TIMEOUT:-180}"
AUTHENTIK_WAIT_INTERVAL=5
log_step "Waiting for Authentik to be healthy (timeout ${AUTHENTIK_WAIT_TIMEOUT}s)..."
authentik_waited=0
authentik_ready=false
while [ "$authentik_waited" -lt "$AUTHENTIK_WAIT_TIMEOUT" ]; do
    health=$(docker inspect authentik --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' 2>/dev/null || echo "missing")
    if [ "$health" = "healthy" ]; then
        authentik_ready=true
        break
    elif [ "$health" = "none" ] && curl -sf http://localhost:9080/-/health/ready/ &>/dev/null; then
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
log_step "Starting Loadout Manager (GPU orchestrator)..."
$COMPOSE -f "$BASE/compose.loadout.yml" up -d || {
    log_error "Failed to start Loadout Manager"
    exit 1
}
sleep 3

# 5. Verify Loadout Manager is ready
log_step "Waiting for Loadout Manager to be ready..."
for i in {1..30}; do
    if curl -sf http://localhost:8800/health &>/dev/null; then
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
LOADOUT_SWITCH_WAIT="${LOADOUT_SWITCH_WAIT:-$(sed -nE 's/^[[:space:]]*(export[[:space:]]+)?LOADOUT_SWITCH_WAIT[[:space:]]*=//p' "$BASE/.env" 2>/dev/null | tail -n 1 | tr -d '\r"'"'" | sed 's/[[:space:]]#.*//; s/^[[:space:]]*//; s/[[:space:]]*$//')}"
GPU_NOTE=""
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
if [ "$STATE_READ" = 0 ]; then
    GPU_NOTE="loadout state unreadable (no /status, no $LOADOUT_STATE_FILE)"
    log_step "No GPU loadout restored: $GPU_NOTE. Nothing started on the GPUs."
elif [ "$LOADOUT_SWITCHING" = "true" ]; then
    GPU_NOTE="a loadout switch is already in progress"
    log_step "Loadout manager is mid-switch; leaving the GPUs alone."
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
        if container_running "$svc"; then up_svcs="$up_svcs $svc"; else down_svcs="$down_svcs $svc"; fi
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
for svc in mcp-filesystem mcp-fetch mcp-browser; do
    if service_disabled "$svc"; then
        log_step "  $svc is in DISABLED_SERVICES; not starting it."
    else
        agentic_services="$agentic_services $svc"
    fi
done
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
    $COMPOSE -f "$BASE/compose.codegen.yml" up -d || echo "Code generation services failed (optional)"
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
    $COMPOSE -f "$BASE/compose.voice.yml" up -d $voice_services || log_error "Voice services failed to start"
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

echo ""
log_step "=== Startup Complete ==="
echo ""
echo "Service URLs:"
echo "  Open WebUI:     http://${WORKSTATION_HOST}:3000"
echo "  Grafana:        http://${WORKSTATION_HOST}:3001"
echo "  n8n:            https://ai.local/n8n/ (port 5678 is loopback only)"
echo "  Loadout Status: http://${WORKSTATION_HOST}:8800/status"
echo ""
log_step "Running health check..."
bash "$SCRIPT_DIR/healthcheck.sh" || true

echo ""
log_step "GPU loadout: ${GPU_NOTE}"
if [ "${START_FAILED:-0}" = "1" ]; then
    [ "${AGENTIC_FAILED:-0}" = "1" ] && log_error "  The agentic stack (n8n, MCP servers) is NOT running."
    log_error "Startup finished with errors (see above)."
    exit 1
fi
log_step "Startup complete. Services may still be initializing — wait 30s before heavy use."
