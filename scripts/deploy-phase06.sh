#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Deploy Phase 06: Loadout Manager
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/deploy-phase06.sh [-h|--help]

Deploys Phase 06, the loadout manager: builds the UI (needs node and npm) and the
loadout-manager image, then starts it (docker/compose.loadout.yml). Creates
/data/loadout-manager with sudo.

A manager that is switching loadouts, or doing other work a restart would cut off
(an image update, a secret rotation, ...), is not restarted: the script waits for
it to end, and stops with an error if it takes too long.

Environment:
  DEPLOY_UI_SWITCH_WAIT  how many seconds to wait, before the restart, for a loadout
                         switch or other work of the manager (default 600)
  WORKSTATION_HOST       address printed for the UI (default: docker/.env)
  LOADOUT_NET_SUBNET     subnet the ai-loadout network must have
                         (default: docker/.env, else the compose default)
  REMOVE_ORPHAN_FORCE=1  remove a running loadout-manager container that belongs
                         to another compose project
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/phase-warnings.sh
source "$REPO_ROOT/scripts/lib/phase-warnings.sh"    # phase_warning
export REPO_ROOT
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"
# shellcheck source=lib/loadout-network.sh
source "$REPO_ROOT/scripts/lib/loadout-network.sh"
# shellcheck source=lib/loadout-state.sh
source "$REPO_ROOT/scripts/lib/loadout-state.sh"    # loadout_wait_idle (#405)
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"     # wait_for_url (#291)
LM_DIR="$REPO_ROOT/loadout-manager"

echo "=== Phase 06: Loadout Manager Deploy ==="
echo ""

# Nothing is applied from a docker/.env that a failed write may have cut short.
env_file_complete "$REPO_ROOT/docker/.env" || exit 1
loadout_idle_wait   # reads DEPLOY_UI_SWITCH_WAIT; before the build, so that a warning is seen early

# ── 1. Verify files ───────────────────────────────────────────────────────────
echo "[1/5] Verifying loadout manager files..."
for f in profiles.yaml main.py requirements.txt Dockerfile; do
    if [[ ! -f "$LM_DIR/$f" ]]; then
        echo "  ✗ Missing: $LM_DIR/$f"
        exit 1
    fi
done
echo "  ✓ All files present"

# ── 2. Verify compose files ───────────────────────────────────────────────────
echo "[2/5] Verifying docker compose files..."
for cf in compose.inference.yml compose.training.yml compose.studio.yml; do
    if [[ ! -f "$REPO_ROOT/docker/$cf" ]]; then
        echo "  ✗ Missing: $REPO_ROOT/docker/$cf (required by loadout profiles)"
        exit 1
    fi
done
echo "  ✓ All compose files present"

# State dir for the persisted active profile (bind-mounted by compose.loadout.yml)
sudo mkdir -p /data/loadout-manager

# ── 3. Build the UI ───────────────────────────────────────────────────────────
# The image COPYs loadout-manager/static/, the Vite build of ui/. static/ is not
# in git, so without this step a first deploy serves no UI on :8800 (#280).
echo "[3/5] Building the UI..."
bash "$REPO_ROOT/scripts/deploy-ui.sh" --build-only
if [[ ! -f "$LM_DIR/static/index.html" ]]; then
    echo "  ✗ $LM_DIR/static/index.html is missing after the UI build; not building an image without a UI"
    exit 1
fi
echo "  ✓ UI built"

# ── 4. Build and start ────────────────────────────────────────────────────────
echo "[4/5] Building loadout manager image..."
docker build -f "$LM_DIR/Dockerfile" -t loadout-manager:latest "$LM_DIR"
echo "  ✓ Image built"

echo "[5/5] Starting loadout manager..."
# Before anything is removed or recreated: never in the middle of a loadout switch (#405)
# or of the manager's other work.
if ! loadout_wait_idle; then
    echo "  ✗ ${LOADOUT_IDLE_WHAT^} is still in progress after ${LOADOUT_IDLE_WAIT}s; not restarting loadout-manager."
    echo "    The image is built: run this script again once it is done."
    exit 1
fi
remove_orphan loadout-manager ai-loadout-mgr
# ai-loadout has a pinned subnet now (#161): stop here, before anything is stopped,
# if the network on this host still has the old one.
check_loadout_network || exit 1
# compose.loadout.yml joins the external ai-workstation network (Alertmanager
# reaches the alert webhook over it); create it if this runs before deploy-all.
ensure_workstation_network
docker compose -f "$REPO_ROOT/docker/compose.loadout.yml" up -d
echo "  Waiting for /health (up to 60s)..."
healthy=false
# wait_for_url counts the time the probes take, so a hung port does not stretch the 60s
wait_for_url http://localhost:8800/health 60 2 && healthy=true

if $healthy; then
    echo "  ✓ Loadout Manager running at http://${WORKSTATION_HOST}:8800"
else
    echo "  ✗ Not responding after 60s — check: docker logs loadout-manager"
    exit 1
fi
if grep -q '<div id="root">' <<< "$(curl -sf --max-time 10 http://localhost:8800/ 2>/dev/null || true)"; then
    echo "  ✓ UI served at http://${WORKSTATION_HOST}:8800/"
else
    phase_warning "  ⚠ /health answers but / does not serve the UI — check: docker logs loadout-manager"
fi

echo ""
echo "=== Deploy complete ==="
echo ""
echo "Available profiles:"
# only a listing: the deploy has succeeded, so a failure here must not fail it
curl -s --max-time 10 http://localhost:8800/loadouts | jq -r '.[] | .description' | sed 's/^/  - /' \
    || echo "  (could not list them: GET /loadouts on :8800 failed)"
echo ""
echo "Test activation (example):"
echo "  curl -X POST http://localhost:8800/activate/inference-4gpu"
echo ""
echo "Monitor switching:"
echo "  watch -n 1 'curl -s http://localhost:8800/status | jq'"
