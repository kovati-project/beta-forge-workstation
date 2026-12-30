#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# deploy-ui.sh — Build the React UI and redeploy the loadout-manager container.
#
# Usage:
#   ./scripts/deploy-ui.sh              # full build + docker rebuild + restart
#   ./scripts/deploy-ui.sh --build-only # build UI only, skip docker
#   ./scripts/deploy-ui.sh --docker-only # skip UI build, just rebuild + restart
#
# Run it as your own user, not as root or with sudo. Unless --build-only, it checks
# the settings file (docker/.env) first; --docker-only also needs the UI build
# (loadout-manager/static/index.html).
#
# The container is not restarted while the loadout-manager is switching loadouts or
# doing other work a restart would cut off (an image update, a secret rotation, ...):
# the script waits up to DEPLOY_UI_SWITCH_WAIT seconds (default 600, also used when
# the value is not a whole number), then refuses.
#
# Requirements: node >= 18, npm, docker, docker compose v2

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
source "$REPO_ROOT/scripts/lib/loadout-state.sh"      # output_has, loadout_wait_idle
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"       # wait_for_url (#291)
# shellcheck source=lib/storage-owner.sh
source "$REPO_ROOT/scripts/lib/storage-owner.sh"      # checkout_root_note
export REPO_ROOT
UI_DIR="$REPO_ROOT/ui"
LM_DIR="$REPO_ROOT/loadout-manager"
STATIC_DIR="$LM_DIR/static"
COMPOSE_FILE="$REPO_ROOT/docker/compose.loadout.yml"
SERVICE_NAME="loadout-manager"
PORT=8800

# ── Argument parsing ──────────────────────────────────────────────────────────
BUILD_UI=true
BUILD_DOCKER=true

for arg in "$@"; do
  case "$arg" in
    --build-only)  BUILD_DOCKER=false ;;
    --docker-only) BUILD_UI=false ;;
    --help|-h)
      echo "Usage: $0 [--build-only | --docker-only]"
      echo "  --build-only   Build React UI only (no docker rebuild)"
      echo "  --docker-only  Skip UI build, just rebuild + restart container (needs the UI build)"
      echo "Run as your own user, not root. Unless --build-only, docker/.env is checked first."
      exit 0
      ;;
    *)
      echo "Unknown argument: $arg  (use --help for usage)"
      exit 1
      ;;
  esac
done

# ── Helpers ───────────────────────────────────────────────────────────────────
step() { echo ""; echo "── $* ──────────────────────────────────────────"; }
ok()   { echo "  ✓ $*"; }
fail() { echo "  ✗ $*" >&2; exit 1; }
# What to say of the manager if the run ends before `up` has returned; else empty.
NOT_UP=""
left_down() {
  set +e
  [[ -n "$NOT_UP" ]] || return 0
  echo "" >&2
  echo "  ✗ $SERVICE_NAME $NOT_UP. Start it with:" >&2
  printf '      docker compose -f %q up -d %s\n' "$COMPOSE_FILE" "$SERVICE_NAME" >&2
}

# As in phase 02. What a build as root leaves here, your own user cannot rebuild.
[[ $EUID -ne 0 ]] || { checkout_root_note "$REPO_ROOT" >&2; exit 1; }

echo "╔══════════════════════════════════════════════════╗"
echo "║           Kovati  —  UI Deploy Script            ║"
echo "╚══════════════════════════════════════════════════╝"
echo "  Repo:     $REPO_ROOT"
echo "  UI:       $UI_DIR"
echo "  Output:   $STATIC_DIR"
echo "  Compose:  $COMPOSE_FILE"
echo ""

# ── Step 1: Pre-flight checks ─────────────────────────────────────────────────
step "Pre-flight checks"

if $BUILD_UI; then
  command -v node >/dev/null 2>&1 || fail "node not found — install Node.js >= 18"
  command -v npm  >/dev/null 2>&1 || fail "npm not found"
  NODE_VER=$(node --version | sed 's/v//' | cut -d. -f1)
  [[ $NODE_VER -ge 18 ]] || fail "Node.js >= 18 required (found v$NODE_VER)"
  ok "node $(node --version), npm $(npm --version)"

  [[ -f "$UI_DIR/package.json" ]] || fail "package.json not found at $UI_DIR"
  ok "UI source found"
fi

if $BUILD_DOCKER; then
  # The container is not (re)created from a docker/.env that a failed write may have
  # cut short (env_file_complete: lib/env-file.sh, sourced by workstation-host.sh).
  env_file_complete "$REPO_ROOT/docker/.env" || exit 1
  # Check the settings file first, as deploy-all.sh does.
  [[ -f "$REPO_ROOT/docker/.env" ]] \
    || fail "docker/.env not found. Put it back, or on a new host run: bash scripts/init-secrets.sh"
  [[ -r "$REPO_ROOT/docker/.env" ]] || fail "docker/.env is not readable by $(id -un)"
  # Without the build the image has no web page (a full run has just made it).
  $BUILD_UI || [[ -s "$STATIC_DIR/index.html" ]] \
    || fail "No UI build (loadout-manager/static/index.html is missing or empty): run bash scripts/deploy-ui.sh --build-only, then this again"
  command -v docker >/dev/null 2>&1 || fail "docker not found"
  docker compose version >/dev/null 2>&1 || fail "docker compose v2 not found"
  [[ -f "$COMPOSE_FILE" ]] || fail "Compose file not found: $COMPOSE_FILE"
  ok "docker $(docker --version | awk '{print $3}' | tr -d ',')"

  # Stopped already, by a run that failed or by hand: a run that fails from here says so.
  trap left_down EXIT
  # Ctrl-C from here on, also one that docker or npm caught: see step 5.
  trap 'trap - INT; kill -INT $$' INT
  if running=$(docker compose -f "$COMPOSE_FILE" ps --quiet "$SERVICE_NAME" 2>/dev/null) && [[ -z "$running" ]]; then
    NOT_UP="is not running"
  fi

  loadout_idle_wait   # reads DEPLOY_UI_SWITCH_WAIT; before the build, so that a warning is seen early
fi

[[ -f "$LM_DIR/Dockerfile" ]]     || fail "Dockerfile not found at $LM_DIR"
[[ -f "$LM_DIR/main.py" ]]        || fail "main.py not found at $LM_DIR"
[[ -f "$LM_DIR/profiles.yaml" ]]  || fail "profiles.yaml not found at $LM_DIR"
ok "loadout-manager source found"

# ── Step 2: Install npm dependencies ─────────────────────────────────────────
if $BUILD_UI; then
  step "Installing npm dependencies"
  cd "$UI_DIR"

  if [[ -f "package-lock.json" ]]; then
    npm ci --silent
    ok "npm ci complete"
  else
    npm install --silent
    ok "npm install complete"
  fi
fi

# ── Step 3: Build React UI ────────────────────────────────────────────────────
if $BUILD_UI; then
  step "Building React UI"
  cd "$UI_DIR"

  # Vite outputs to ../loadout-manager/static (configured in vite.config.js)
  npm run build

  # Verify output
  [[ -d "$STATIC_DIR" ]]          || fail "Build output missing: $STATIC_DIR"
  [[ -f "$STATIC_DIR/index.html" ]] || fail "index.html missing from build output"

  ASSET_COUNT=$(find "$STATIC_DIR" -type f | wc -l)
  BUILD_SIZE=$(du -sh "$STATIC_DIR" | cut -f1)
  ok "Build complete — $ASSET_COUNT files, $BUILD_SIZE total → $STATIC_DIR"
fi

# ── Step 4: Rebuild Docker image ──────────────────────────────────────────────
if $BUILD_DOCKER; then
  step "Building Docker image"
  cd "$REPO_ROOT"

  docker compose -f "$COMPOSE_FILE" build \
    --build-arg BUILDKIT_INLINE_CACHE=1 \
    "$SERVICE_NAME"

  ok "Image built: loadout-manager:latest"
fi

# ── Step 5: Restart container ─────────────────────────────────────────────────
if $BUILD_DOCKER; then
  step "Restarting container"
  cd "$REPO_ROOT"

  # ai-loadout has a pinned subnet now (#161); compose would stop the container and
  # then fail to replace an old-subnet network, so check before stopping anything.
  # shellcheck source=lib/loadout-network.sh
  source "$REPO_ROOT/scripts/lib/loadout-network.sh"
  check_loadout_network || fail "ai-loadout network needs a one-time recreate (see above)"

  # Never restart the manager in the middle of a loadout switch (#405) or of its other work.
  loadout_wait_idle \
    || fail "$LOADOUT_IDLE_WHAT is still in progress after ${LOADOUT_IDLE_WAIT}s; not restarting $SERVICE_NAME (the image is built: rerun with --docker-only once it is done)"

  # compose.loadout.yml joins the external ai-workstation network. Before the stop:
  # a failure here leaves the running manager alone.
  docker network inspect ai-workstation &>/dev/null || docker network create ai-workstation

  # `up` leaves a container alone when neither its image nor its settings changed, so
  # the stop is what makes this a restart (VERSION, for one, is a single mounted file).
  # Until `up` has returned, every way out says that the manager is stopped. A signal
  # still ends the script as that signal: a caller such as update.sh then stops too,
  # also when docker caught the Ctrl-C and exited by itself.
  for sig in HUP INT TERM; do
    # shellcheck disable=SC2064  # the name of the signal, now
    trap "trap - $sig; kill -$sig \$\$" "$sig"
  done
  if output_has . docker compose -f "$COMPOSE_FILE" ps --quiet "$SERVICE_NAME" 2>/dev/null; then
    NOT_UP="was stopped for the restart and may still be stopped"
    docker compose -f "$COMPOSE_FILE" stop "$SERVICE_NAME"
    ok "Stopped existing container"
  fi

  docker compose -f "$COMPOSE_FILE" up -d "$SERVICE_NAME"
  NOT_UP=""
  trap - HUP INT TERM
  ok "Container started"

  # ── Step 6: Health check ─────────────────────────────────────────────────
  step "Waiting for health check"
  # wait_for_url counts the time the probes take, so a hung port does not stretch the limit
  HEALTH_WAIT=40
  echo "  Waiting for /health (up to ${HEALTH_WAIT}s)..."
  if ! wait_for_url "http://localhost:$PORT/health" "$HEALTH_WAIT" 2; then
    echo ""
    echo "  ✗ Health check failed after ${HEALTH_WAIT}s"
    echo "  Logs:"
    docker compose -f "$COMPOSE_FILE" logs --tail=30 "$SERVICE_NAME"
    exit 1
  fi
  ok "Service is healthy"
fi

# ── Done ──────────────────────────────────────────────────────────────────────
echo ""
echo "╔══════════════════════════════════════════════════╗"
echo "║                  Deploy complete                 ║"
echo "╚══════════════════════════════════════════════════╝"
if $BUILD_DOCKER; then
  echo "  UI:   http://${WORKSTATION_HOST}:$PORT"
  echo "  API:  http://${WORKSTATION_HOST}:$PORT/api"
  echo "  Logs: docker compose -f docker/compose.loadout.yml logs -f"
fi
echo ""
