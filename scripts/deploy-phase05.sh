#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Deploy Phase 05: Open WebUI + SearXNG
# Run on the workstation as kasemo.
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/deploy-phase05.sh [-h|--help]

Deploys Phase 05, Open WebUI and SearXNG (docker/compose.webui.yml). Phase 03
must be serving. Re-renders configs/searxng/settings.yml and adds MCP_AUTH_TOKEN
and WEBUI_ADMIN_PASSWORD to docker/.env when they are missing. Fails when Open
WebUI or SearXNG does not answer in time.

Environment:
  PHASE05_WEBUI_TIMEOUT  seconds to wait for Open WebUI (default 180)
  PHASE05_SEARXNG_TIMEOUT
                         seconds to wait for SearXNG after that (default 60)
  WORKSTATION_HOST       address clients use for this host (default: docker/.env)
  REMOVE_ORPHAN_FORCE=1  remove a running open-webui or searxng container that
                         belongs to another compose project
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
source "$REPO_ROOT/scripts/lib/mcp-token.sh"          # MCP_AUTH_TOKEN (#174, #188)
source "$REPO_ROOT/scripts/lib/webui-admin.sh"        # WEBUI_ADMIN_PASSWORD (#245)
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"     # wait_for_url (#291)
# shellcheck source=lib/phase-warnings.sh
source "$REPO_ROOT/scripts/lib/phase-warnings.sh"    # phase_warning
WEBUI_TIMEOUT=$(wait_seconds "${PHASE05_WEBUI_TIMEOUT:-180}" 180 PHASE05_WEBUI_TIMEOUT)
SEARXNG_TIMEOUT=$(wait_seconds "${PHASE05_SEARXNG_TIMEOUT:-60}" 60 PHASE05_SEARXNG_TIMEOUT)

echo "=== Phase 05: Open WebUI Deploy ==="
echo ""

# ── Verify compose file exists ────────────────────────────────────────────────
if [[ ! -f "$REPO_ROOT/docker/compose.webui.yml" ]]; then
    echo "ERROR: Expected compose file at $REPO_ROOT/docker/compose.webui.yml"
    exit 1
fi

# ── 1. Prereq checks ──────────────────────────────────────────────────────────
echo "[1/3] Checking prerequisites..."
# grep reads a here-string, not a pipe: with pipefail, grep -q exiting early
# could fail the pipeline (SIGPIPE to curl) although the model is listed.
if ! grep -q '"qwen3.8-27b"' <<< "$(curl -sf --max-time 10 http://localhost:8002/v1/models || true)"; then
    echo "  ✗ vllm-4gpu is not serving qwen3.8-27b — run Phase 03 first"
    exit 1
fi
echo "  ✓ vllm-4gpu serving qwen3.8-27b"

if ! grep -q '"nomic-embed-text"' <<< "$(curl -sf --max-time 10 http://localhost:8003/v1/models || true)"; then
    echo "  ✗ vllm-embed is not serving nomic-embed-text (required for RAG) — run Phase 03 first"
    exit 1
fi
echo "  ✓ vllm-embed serving nomic-embed-text"

# ── 2. Check SearXNG config ───────────────────────────────────────────────────
echo "[2/3] Checking SearXNG config..."
SEARXNG_CFG="$REPO_ROOT/configs/searxng/settings.yml"
if [[ -f "$SEARXNG_CFG.template" ]]; then
    # Always re-render: keeps an existing secret_key and refreshes base_url from
    # WORKSTATION_HOST, so a host change reaches SearXNG on redeploy (#51).
    if ! (cd "$REPO_ROOT" && bash scripts/init-secrets.sh --render-searxng); then
        if [[ -f "$SEARXNG_CFG" ]]; then
            phase_warning "  ⚠  could not re-render configs/searxng/settings.yml - keeping the existing file"
        else
            echo "  ✗ could not render configs/searxng/settings.yml"; exit 1
        fi
    fi
elif [[ ! -f "$SEARXNG_CFG" ]]; then
    echo "  ✗ configs/searxng/settings.yml (and its .template) not found"
    exit 1
fi
if grep -qE "change-this-to-a-random-32-char-string|@SEARXNG_SECRET_KEY@" "$SEARXNG_CFG"; then
    phase_warning "  ⚠  SearXNG secret_key is still a placeholder."
    echo "     Run: bash scripts/init-secrets.sh --render-searxng --force"
fi

# ── 3. Start services ─────────────────────────────────────────────────────────
echo "[3/3] Starting Open WebUI and SearXNG..."
# Adds MCP_AUTH_TOKEN (the MCP servers need it) when missing, never rotates an
# existing one (#188). Open WebUI is given no MCP token, but this also stops here on
# a docker/.env that is missing or cannot be written, before anything is started.
export REPO_ROOT
ensure_mcp_token || exit 1
# With WEBUI_ADMIN_PASSWORD, Open WebUI creates its admin at start while it has no users
# (#245); without it the first visitor becomes admin. Compose does not need it: carry on.
ensure_webui_admin || phase_warning "  WARNING: WEBUI_ADMIN_PASSWORD is not set; the first visitor to Open WebUI becomes admin"
# a write above that did not finish: apply nothing from a cut-short docker/.env
env_file_complete "$REPO_ROOT/docker/.env" || exit 1
remove_orphan open-webui ai-webui
remove_orphan searxng ai-webui
ensure_workstation_network
docker compose -f "$REPO_ROOT/docker/compose.webui.yml" up -d
down=()
echo "  Waiting for Open WebUI (up to ${WEBUI_TIMEOUT}s)..."
if wait_for_url http://localhost:3000/ "$WEBUI_TIMEOUT" 3; then
    echo "  ✓ Open WebUI running at http://${WORKSTATION_HOST}:3000"
else
    echo "  ✗ Open WebUI not responding after ${WEBUI_TIMEOUT}s — check: docker logs open-webui"
    down+=(open-webui)
fi
# Without it chat works, but every web search in Open WebUI fails.
echo "  Waiting for SearXNG (up to ${SEARXNG_TIMEOUT}s)..."
if wait_for_url http://localhost:8080/healthz "$SEARXNG_TIMEOUT" 3; then
    echo "  ✓ SearXNG running (web search for Open WebUI)"
else
    echo "  ✗ SearXNG not responding after ${SEARXNG_TIMEOUT}s — check: docker logs searxng"
    down+=(searxng)
fi
if (( ${#down[@]} )); then
    echo "" >&2
    echo "=== Phase 05 FAILED: not responding: ${down[*]} (the containers are left running) ===" >&2
    exit 1
fi

echo ""
echo "=== Deploy complete ==="
echo ""
echo "Next steps (in browser at http://${WORKSTATION_HOST}:3000):"
echo "  1. Sign in as the admin: WEBUI_ADMIN_EMAIL (default admin@kovati.local) and the initial"
echo "     WEBUI_ADMIN_PASSWORD in docker/.env, or your existing account if there already was one."
echo "     (No password set there: the first sign-up becomes admin.)"
echo "  2. Admin → Settings → General: verify WEBUI_SECRET_KEY entropy"
echo "  3. Verify models visible: Admin → Settings → Connections"
echo "  4. Test chat with qwen3.8-27b"
echo "  5. Test image generation: type /image a red cat in the chat"
echo "  6. Settings → Documents: verify chunk size 1000, overlap 100"
echo ""
echo "Continue.dev config for client machines:"
echo "  Copy configs/continue/config.yaml to ~/.continue/config.yaml"
echo "  Install VS Code extension: code --install-extension Continue.continue"
