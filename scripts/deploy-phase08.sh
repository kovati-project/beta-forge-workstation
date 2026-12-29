#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Deploy Phase 08: Agentic Workflows & MCP
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/deploy-phase08.sh [-h|--help]

Deploys Phase 08, agentic workflows: creates /data/n8n-files, documents,
datasets, outputs and notebooks with sudo, adds missing MCP tokens and Dify
keys to docker/.env, then builds and starts n8n and the MCP servers. Phase 06
must be running. mcp-fetch and mcp-browser need Docker 28 or newer. Dify is not
started. A stopped container of the same name from another compose project is
removed.
Exit status: 1 if it did not finish or a service is not up.

Environment:
  PHASE08_TIMEOUT          seconds to wait for the services (default 120)
  ENABLE_MCP_CODE_EXEC=1   also start mcp-code-exec
  DISABLED_SERVICES        mcp-filesystem, mcp-fetch or mcp-browser in it: not
                           started (default: docker/.env)
  REMOVE_ORPHAN_FORCE=1    remove such a container even while it runs
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"    # wait_for_url, wait_for_containers (#291), wait_steady_containers
# shellcheck source=lib/optional-services.sh
source "$REPO_ROOT/scripts/lib/optional-services.sh"   # DISABLED_SERVICES (#385)
# shellcheck source=lib/phase13-networks.sh
source "$REPO_ROOT/scripts/lib/phase13-networks.sh"    # docker_isolates_gateway (#68)
AGENTIC_TIMEOUT=$(wait_seconds "${PHASE08_TIMEOUT:-120}" 120 PHASE08_TIMEOUT)

echo "=== Phase 08: Agentic Workflows & MCP Deploy ==="
echo ""

# ── 1. Verify Phase 06 (Loadout Manager) ──────────────────────────────────────
echo "[1/4] Checking Loadout Manager..."
if ! curl -sf --max-time 10 http://localhost:8800/health &>/dev/null; then
    echo "  ✗ Loadout Manager not answering on :8800 — Phase 06 required"
    exit 1
fi
echo "  ✓ Loadout Manager available"

if ! service_disabled mcp-fetch || ! service_disabled mcp-browser; then
    _rc=0
    docker_isolates_gateway || _rc=$?
    if [ "$_rc" -ne 0 ]; then
        echo "  ✗ mcp-fetch and mcp-browser need Docker 28 or newer: older ones cannot isolate their network (#68)" >&2
        [ "$_rc" -ne 2 ] || echo "    The version could not be read: docker version --format '{{.Server.Version}}'" >&2
        echo "    Upgrade Docker, or put both in DISABLED_SERVICES (docker/.env)" >&2
        exit 1
    fi
fi

# ── 2. Create n8n files directory ─────────────────────────────────────────────
echo "[2/4] Setting up directories..."
sudo mkdir -p /data/n8n-files
# mcp-filesystem mounts only these (read-only) as its /data sandbox
sudo mkdir -p /data/documents /data/datasets /data/outputs /data/notebooks
echo "  ✓ n8n files and MCP sandbox directories ready"

# ── 3. Start agentic services ─────────────────────────────────────────────────
echo "[3/4] Starting agentic services..."
# All four MCP servers refuse to start without MCP_AUTH_TOKEN (#138, #164).
# Hosts set up before that need one added to docker/.env; no-op when set.
bash "$REPO_ROOT/scripts/init-secrets.sh" --ensure-mcp-token
# mcp-code-exec is behind the "code-exec" compose profile until the sandbox
# fixes from the PR #93 review land; ENABLE_MCP_CODE_EXEC=1 opts in.
# Opted out (DISABLED_SERVICES): not created, not started, not waited for, as in
# start-all.sh. A container that already exists is left alone.
SERVICES=(n8n)
PROFILE_ARGS=()
for _c in mcp-filesystem mcp-fetch mcp-browser; do
    if service_disabled "$_c"; then
        echo "  -  $_c is in DISABLED_SERVICES; not starting it"
    else
        SERVICES+=("$_c")
    fi
done
# The way in and out of those two (#68).
if ! service_disabled mcp-fetch || ! service_disabled mcp-browser; then
    SERVICES+=(mcp-egress mcp-relay)
fi
if [ "${ENABLE_MCP_CODE_EXEC:-0}" = 1 ]; then
    SERVICES+=(mcp-code-exec)
    PROFILE_ARGS=(--profile code-exec)
else
    echo "  (mcp-code-exec disabled; set ENABLE_MCP_CODE_EXEC=1 to start it)"
fi
for _c in "${SERVICES[@]}"; do
    remove_orphan "$_c" ai-agentic
done
ensure_workstation_network
# --build: the MCP images are built locally from docker/mcp/* (pinned versions)
docker compose -f "$REPO_ROOT/docker/compose.agentic.yml" "${PROFILE_ARGS[@]}" up -d --build \
  "${SERVICES[@]}"
echo "  Waiting for the containers and n8n (up to ${AGENTIC_TIMEOUT}s)..."
wait_for_containers "$AGENTIC_TIMEOUT" "${SERVICES[@]}" || true
wait_for_url http://localhost:5678/healthz "$AGENTIC_TIMEOUT" 3 || true

# ── 4. Verify startup ─────────────────────────────────────────────────────────
echo "[4/4] Verifying services..."

READY=0
wait_steady_containers "${SERVICES[@]}" || true   # a crash loop is not running
for svc in "${SERVICES[@]}"; do
    if [[ " $NOT_STEADY " != *" $svc "* ]]; then
        echo "  ✓ $svc running"
        READY=$(( READY + 1 ))
    else
        echo "  ✗ $svc not running (or restarting) — check: docker logs $svc"
    fi
done
if curl -sf --max-time 5 -o /dev/null http://localhost:5678/healthz; then
    echo "  ✓ n8n answering on :5678"
    N8N_UP=1
else
    echo "  ✗ n8n not answering on :5678/healthz — check: docker logs n8n"
    N8N_UP=0
fi
if (( READY < ${#SERVICES[@]} || N8N_UP == 0 )); then
    echo ""
    echo "=== Phase 08 FAILED: ${READY}/${#SERVICES[@]} services running (the containers are left as they are) ===" >&2
    exit 1
fi

echo ""
echo "=== Deploy complete ==="
echo ""
echo "Services deployed (${READY}/${#SERVICES[@]}):"
echo "  n8n              → https://ai.local/n8n/ (port 5678 is loopback only)"
service_disabled mcp-filesystem || echo "  MCP filesystem   → mcp-filesystem:3100/mcp (Docker network only, bearer token)"
service_disabled mcp-fetch      || echo "  MCP fetch        → mcp-fetch:3103/mcp (Docker network only, bearer token)"
service_disabled mcp-browser    || echo "  MCP browser      → mcp-browser:3101/mcp (Docker network only, bearer token)"
# only when started: it is behind ENABLE_MCP_CODE_EXEC (#469)
[[ " ${SERVICES[*]} " == *" mcp-code-exec "* ]] && echo "  MCP code-exec    → mcp-code-exec:3102/mcp (Docker network only, bearer token)"
echo ""
echo "Next steps:"
echo "  1. Visit https://ai.local/n8n/ and create the owner account at once"
echo "  2. Configure the LLM: Credentials → OpenAI, base URL http://loadout-manager:8801/v1 (model kovati-chat, docs/runbooks/stable-llm-endpoint.md)"
echo "  3. Add MCP server connections in n8n credentials"
echo "  4. Build first workflow: Health Monitor (check Loadout Manager every 5 min)"
echo ""
echo "Optional: Deploy Dify"
echo "  docker compose -f docker/compose.agentic.yml up -d dify-api dify-worker dify-beat dify-web dify-plugin-daemon dify-sandbox dify-ssrf-proxy dify-db dify-redis"
echo "  Then create the Dify admin at once: https://dify.ai.local/install asks for DIFY_INIT_PASSWORD (docker/.env) first (#329)"
