#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Validate Phase 08: Agentic Workflows & MCP
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase08.sh [-h|--help]

Checks Phase 08: n8n, the MCP servers (an initialize request with and without
the token, sent from inside each container), the agentic compose file and the
n8n directories. Changes nothing. Run it from the repository root.
Exit status: the number of failed checks.

Environment:
  DISABLED_SERVICES  an MCP server in it: skipped while it has no container
                     running (default: docker/.env)

Docker is asked first. When it cannot be asked (not allowed, not running, not
installed), that is a failed check with Docker's reason, what needs Docker is "not
checked", and the other checks still run. A Docker that does not answer within
DOCKER_CALL_TIMEOUT seconds (default 30) ends the run with exit status 1.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

source "$(dirname "${BASH_SOURCE[0]}")/lib/loadout-state.sh"  # container_running, output_has (no `docker ... | grep -q` under pipefail)
source "$(dirname "${BASH_SOURCE[0]}")/lib/optional-services.sh"  # DISABLED_SERVICES (#385)
source "$(dirname "${BASH_SOURCE[0]}")/lib/validate-docker.sh"  # time limit, Ctrl-C, docker_ask

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
PASS=0; FAIL=0; WARN=0

check() {
    local desc="$1"; shift
    if eval "$@" &>/dev/null; then
        echo -e "${GREEN}✓${NC} $desc"
        PASS=$((PASS + 1))
    else
        echo -e "${RED}✗${NC} $desc"
        FAIL=$((FAIL + 1))
    fi
}

warn() {
    echo -e "${YELLOW}?${NC} $1 — manual verification needed"
    WARN=$((WARN + 1))
}

INIT_BODY='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"validate-phase08","version":"1"}}}'

# None of the MCP servers is published on the host and all of them need the
# bearer token (#138, #164), so each check runs inside the container: the token
# is in its environment, so it never shows up in this script's arguments or
# output. mcp_auth_init CONTAINER PORT [node]: MCP initialize with the token
# must succeed and without it must be refused with 401. The images have
# python3, except mcp-browser (Playwright's image), which has node: pass "node".
mcp_auth_init() {
    if [[ "${3:-python}" == node ]]; then
        docker_within 2 docker exec -i "$1" node - "$2" "$INIT_BODY" <<'JS'
const [port, body] = [Number(process.argv[2]), process.argv[3]];
const post = async (token) => {
  const headers = { 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream' };
  if (token) headers.Authorization = 'Bearer ' + token;
  const r = await fetch(`http://localhost:${port}/mcp`, { method: 'POST', headers, body, signal: AbortSignal.timeout(10000) });
  return [r.status, await r.text()];
};
(async () => {
  const [ok, text] = await post(process.env.MCP_AUTH_TOKEN);
  const [denied] = await post('');
  process.exit(ok === 200 && text.includes('"serverInfo"') && denied === 401 ? 0 : 1);
})().catch(() => process.exit(1));
JS
    else
        docker_within 2 docker exec -i "$1" python3 - "$2" "$INIT_BODY" <<'PY'
import http.client, os, sys
port, body = int(sys.argv[1]), sys.argv[2]
def post(token):
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        h["Authorization"] = "Bearer " + token
    c = http.client.HTTPConnection("localhost", port, timeout=10)
    c.request("POST", "/mcp", body, h)
    r = c.getresponse()
    return r.status, r.read().decode()
ok, text = post(os.environ["MCP_AUTH_TOKEN"])
denied, _ = post("")
sys.exit(0 if ok == 200 and '"serverInfo"' in text and denied == 401 else 1)
PY
    fi
}

echo "=== Phase 08 Validation ==="
echo ""

# mcp_check <name> <what> <container> <port> [node]: the initialize check of one server.
mcp_check() {
    DOCKER_SILENT=""
    docker_check "$1: $2" "mcp_auth_init $3 $4 ${5:-}"
    [[ -z "$DOCKER_SILENT" ]] || echo "   docker exec gave no answer in $DOCKER_SILENT s (check: docker logs --tail 50 $3)"
}

docker_ask || check "$DOCKER_WHY" false

# opted_out <service>: in DISABLED_SERVICES and not there, so nothing to check
# (as healthcheck.sh).
opted_out() {
    service_disabled "$1" && ! container_running "$1" 2>/dev/null || return 1
    echo "-  $1 is in DISABLED_SERVICES; not checked"
}

# Services running
docker_check "n8n container running" "container_running n8n"
check "n8n HTTP responding" "curl -sf --max-time 10 http://localhost:5678/"
opted_out mcp-filesystem || mcp_check "MCP filesystem" "initialize with the token works, without it 401 (3100, not published)" mcp-filesystem 3100
opted_out mcp-fetch || mcp_check "MCP fetch" "initialize with the token works, without it 401 (3103, not published)" mcp-fetch 3103
opted_out mcp-browser || mcp_check "MCP browser" "initialize with the token works, without it 401 (3101, not published)" mcp-browser 3101 node
# Both sit on an internal network (#68): in through mcp-relay, out through mcp-egress.
if (( ! DOCKER_ANSWERS )); then
    check "mcp-relay and mcp-egress: not checked, cannot query docker" false
elif container_running mcp-fetch || container_running mcp-browser; then
    check "mcp-relay healthy (the way in to MCP fetch and browser)" "output_has '^healthy$' docker inspect -f '{{.State.Health.Status}}' mcp-relay"
    check "mcp-egress healthy (their way out)" "output_has '^healthy$' docker inspect -f '{{.State.Health.Status}}' mcp-egress"
fi
if (( ! DOCKER_ANSWERS )); then
    check "MCP code-exec: not checked, cannot query docker" false
elif container_running mcp-code-exec; then
    mcp_check "MCP code-exec" "initialize with the token works, without it 401 (3102, not published)" mcp-code-exec 3102
else
    echo "  - MCP code-exec is not running, not checked (it is off unless deployed with ENABLE_MCP_CODE_EXEC=1)"
fi

# Docker compose validation
echo ""
compose_check "compose.agentic.yml is valid" "docker compose -f docker/compose.agentic.yml config > /dev/null"
compose_check "n8n service defined" "output_has 'n8n' docker compose -f docker/compose.agentic.yml config"
compose_check "MCP services defined" "output_has 'mcp-filesystem' docker compose -f docker/compose.agentic.yml config"

# Configuration files
echo ""
# A bind mount (compose.agentic.yml), not a named volume.
docker_check "n8n data directory /data/n8n mounted" "output_has '^/data/n8n /home/node/\\.n8n\$' docker inspect --type container --format '{{range .Mounts}}{{.Source}} {{.Destination}}{{println}}{{end}}' n8n"
check "n8n files directory exists" "[[ -d /data/n8n-files ]]"

# Manual checks
echo ""
warn "n8n owner account created (visit https://ai.local/n8n/)"
warn "n8n LLM credential configured (OpenAI, http://loadout-manager:8801/v1, model kovati-chat)"
warn "Can create and save n8n workflows"
warn "MCP tool calls work (docs/validation/TASK-101-mcp-filesystem.md, re-run section)"
warn "First n8n workflow executes end-to-end"

echo ""
echo "Result: ${PASS} passed, ${FAIL} failed, ${WARN} manual checks"
[[ $FAIL -eq 0 ]] && echo -e "${GREEN}Phase 08 READY${NC}" || echo -e "${RED}Phase 08 NOT READY — fix failures above${NC}"
exit $FAIL
