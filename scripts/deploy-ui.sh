#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# deploy-ui.sh — Build the React UI and redeploy the loadout-manager container.
#
# Usage:
#   ./scripts/deploy-ui.sh              # full build + docker rebuild + restart
#   ./scripts/deploy-ui.sh --build-only # build UI only, skip docker
#   ./scripts/deploy-ui.sh --docker-only # skip UI build, just rebuild + restart
#
# The container is not restarted while the loadout-manager is switching loadouts:
# the script waits up to DEPLOY_UI_SWITCH_WAIT seconds (default 600, also used when
# the value is not a whole number), then refuses.
#
# Requirements: node >= 18, npm, docker, docker compose v2

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
source "$REPO_ROOT/scripts/lib/loadout-state.sh"      # output_has, loadout_read_state
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"       # wait_for_url (#291)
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
      echo "  --docker-only  Skip UI build, just rebuild + restart container"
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
  command -v docker >/dev/null 2>&1 || fail "docker not found"
  docker compose version >/dev/null 2>&1 || fail "docker compose v2 not found"
  [[ -f "$COMPOSE_FILE" ]] || fail "Compose file not found: $COMPOSE_FILE"
  ok "docker $(docker --version | awk '{print $3}' | tr -d ',')"

  # Checked before the build. In the (( )) of step 5 "10m" is an error that counts as
  # "not yet", so the limit would never apply; "0600" would be read as octal.
  switch_wait="${DEPLOY_UI_SWITCH_WAIT:-600}"
  if [[ ! "$switch_wait" =~ ^[0123456789]{1,6}$ ]]; then
    echo "  WARNING: DEPLOY_UI_SWITCH_WAIT is not a number of seconds; using 600" >&2
    switch_wait=600
  fi
  switch_wait=$((10#$switch_wait))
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

  # Never restart the manager in the middle of a loadout switch (#405): that kills
  # its background `down`/`up`, leaves the GPU stacks half switched and the
  # manager reporting the old profile. GET /status needs no API key. Wait up to
  # DEPLOY_UI_SWITCH_WAIT seconds (switch_wait, step 1) for the switch to end, then refuse.
  # A manager that cannot be reached is not switching anything.
  switch_waited=0
  while loadout_read_state && [[ "$LOADOUT_SWITCHING" == "true" ]]; do
    if (( switch_waited >= switch_wait )); then
      fail "a loadout switch is still in progress after ${switch_wait}s; not restarting $SERVICE_NAME (the image is built: rerun with --docker-only once the switch is done)"
    fi
    if (( switch_waited % 30 == 0 )); then
      echo "  A loadout switch is in progress; waiting for it to finish before restarting $SERVICE_NAME (${switch_waited}/${switch_wait}s)..."
    fi
    sleep 5
    switch_waited=$((switch_waited + 5))
  done

  # Bring down existing container (graceful)
  if output_has . docker compose -f "$COMPOSE_FILE" ps --quiet "$SERVICE_NAME" 2>/dev/null; then
    docker compose -f "$COMPOSE_FILE" stop "$SERVICE_NAME"
    ok "Stopped existing container"
  fi

  # compose.loadout.yml joins the external ai-workstation network
  docker network inspect ai-workstation &>/dev/null || docker network create ai-workstation
  docker compose -f "$COMPOSE_FILE" up -d "$SERVICE_NAME"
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
