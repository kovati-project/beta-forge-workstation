#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Validate Phase 08: Agentic Workflows & MCP
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase08.sh [-h|--help]

Checks Phase 08: n8n, the MCP servers (an initialize request with and without
the token, sent from inside each container), the agentic compose file and the
n8n directories. Changes nothing.
Exit status: the number of failed checks.

Environment:
  DISABLED_SERVICES  an MCP server in it: skipped while it has no container
                     running (default: docker/.env)

Docker is asked first. When it cannot be asked (not allowed, not running, not
installed), that is a failed check with Docker's reason, what needs Docker is "not
checked", and the other checks still run. A Docker that does not answer within
DOCKER_CALL_TIMEOUT seconds (default 30) ends the run with exit status 1.
A tool that is not installed is a failed check too, and what needs it is "not
checked".
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"
REPO_ROOT="$(CDPATH="" cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

source "$REPO_ROOT/scripts/lib/loadout-state.sh"  # container_running, output_has (no `docker ... | grep -q` under pipefail)
source "$REPO_ROOT/scripts/lib/optional-services.sh"  # DISABLED_SERVICES (#385)
source "$REPO_ROOT/scripts/lib/validate-docker.sh"  # time limit, Ctrl-C, docker_ask
# The compose and config files below are the repo's, wherever this is run from.
repo_cd "$REPO_ROOT"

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
# Inside, one line says what was seen, and nothing of the token or an answer:
# "mcp <HTTP code with the token|none|notoken> <without it|none> <serverInfo yes|no>".
mcp_auth_init() {
    if [[ "${3:-python}" == node ]]; then
        docker_within 2 docker exec -i "$1" node - "$2" "$INIT_BODY" <<'JS'
const [port, body] = [Number(process.argv[2]), process.argv[3]];
const post = async (token) => {
  const headers = { 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream' };
  if (token) headers.Authorization = 'Bearer ' + token;
  let status = 'none', text = '';
  try {
    const r = await fetch(`http://localhost:${port}/mcp`, { method: 'POST', headers, body, signal: AbortSignal.timeout(10000) });
    status = r.status;
    text = await r.text();
  } catch {}
  return [status, text];
};
(async () => {
  const token = process.env.MCP_AUTH_TOKEN;
  const [ok, text] = token ? await post(token) : ['notoken', ''];
  const [denied] = token ? await post('') : ['none'];
  const info = text.includes('"serverInfo"');
  console.log(`mcp ${ok} ${denied} ${info ? 'yes' : 'no'}`);
  process.exit(ok === 200 && info && denied === 401 ? 0 : 1);
})().catch(() => process.exit(1));
JS
    else
        docker_within 2 docker exec -i "$1" python3 - "$2" "$INIT_BODY" <<'PY'
import http.client, os, sys
port, body = int(sys.argv[1]), sys.argv[2]
def post(token):
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    status, text = "none", ""
    try:
        if token:
            h["Authorization"] = "Bearer " + token
        c = http.client.HTTPConnection("localhost", port, timeout=10)
        c.request("POST", "/mcp", body, h)
        r = c.getresponse()
        status = r.status
        text = r.read().decode(errors="replace")
    except Exception:   # not printed: it can quote the header
        pass
    return status, text
token = os.environ.get("MCP_AUTH_TOKEN", "")
ok, text = post(token) if token else ("notoken", "")
denied = post("")[0] if token else "none"
info = '"serverInfo"' in text
print("mcp", ok, denied, "yes" if info else "no")
sys.exit(0 if ok == 200 and info and denied == 401 else 1)
PY
    fi
}

echo "=== Phase 08 Validation ==="
echo ""

# container_state <container>: "running", "restarting" and so on, or "missing".
container_state() {
    local state
    state=$(docker inspect --type container -f '{{.State.Status}}' "$1" 2>/dev/null) || state=""
    echo "${state:-missing}"
}

# mcp_why <container> <port> <line from the container> <exit status>: what was seen and
# one next step, for a failed initialize check.
mcp_why() {
    local name=$1 port=$2 state ok denied info
    local logs="check: docker logs --tail 50 $1"
    if (( $4 == 124 )); then
        echo "docker exec gave no answer in $(( DOCKER_LIMIT * 2 )) s ($logs)"
        return
    fi
    state=$(container_state "$name")
    case "$state" in
        running) ;;
        missing) echo "there is no $name container (deploy it: bash scripts/deploy-phase08.sh)"; return ;;
        *) echo "the $name container is $state, not running ($logs)"; return ;;
    esac
    if ! [[ "$3" =~ ^mcp\ ([0-9]{3}|none|notoken)\ ([0-9]{3}|none)\ (yes|no)$ ]]; then
        echo "the request could not be made inside the container (docker exec exit $4; $logs)"
        return
    fi
    ok=${BASH_REMATCH[1]} denied=${BASH_REMATCH[2]} info=${BASH_REMATCH[3]}
    local seen="with the token HTTP $ok, without it HTTP $denied"
    seen=${seen//HTTP none/no answer}
    local recreate="recreate it: docker compose -f docker/compose.agentic.yml up -d --force-recreate $name"
    if [[ "$ok" == notoken ]]; then
        echo "the container has no MCP_AUTH_TOKEN ($recreate)"
    elif [[ "$ok" == none && "$denied" != none ]]; then
        echo "no answer to the request with the token, without it HTTP $denied: is MCP_AUTH_TOKEN one line of plain ASCII? ($logs)"
    elif [[ "$ok" == none ]]; then
        echo "no answer on :$port inside the container; $seen ($logs)"
    elif [[ "$ok" == 401 || "$ok" == 403 ]]; then
        echo "the server refuses its own token; $seen ($recreate)"
    elif [[ "$ok" != 200 ]]; then
        echo "$seen ($logs)"
    elif [[ "$info" != yes ]]; then
        echo "HTTP 200 with the token, but the answer is no MCP initialize result ($logs)"
    else
        echo "a request without the token is not refused with 401; $seen ($recreate)"
    fi
}

# mcp_check <name> <what> <container> <port> [node]: the initialize check of one server.
mcp_check() {
    local seen rc=0
    if (( ! DOCKER_ANSWERS )); then
        docker_check "$1: $2" false
        return
    fi
    seen=$(mcp_auth_init "$3" "$4" "${5:-}" 2>/dev/null) || rc=$?
    check "$1: $2" "(( $rc == 0 ))"
    (( rc == 0 )) || echo "   $(mcp_why "$3" "$4" "$seen" "$rc")"
}

# healthy_check <container> <description>: its health check says healthy, else why not.
healthy_check() {
    local health state
    health=$(docker inspect -f '{{.State.Health.Status}}' "$1" 2>/dev/null) || health=""
    check "$2" "[[ '$health' == healthy ]]"
    [[ "$health" != healthy ]] || return 0
    state=$(container_state "$1")
    case "$state" in
        missing) echo "   there is no $1 container (deploy it: bash scripts/deploy-phase08.sh)" ;;
        running) echo "   its health is ${health:-unknown} (check: docker logs --tail 50 $1)" ;;
        *) echo "   the container is $state, not running (check: docker logs --tail 50 $1)" ;;
    esac
}

docker_ask || check "$DOCKER_WHY" false
compose_ask || check "$COMPOSE_WHY" false
need_tools curl || check "$TOOLS_WHY" false

# opted_out <service>: in DISABLED_SERVICES and not there, so nothing to check
# (as healthcheck.sh).
opted_out() {
    service_disabled "$1" && ! container_running "$1" 2>/dev/null || return 1
    echo "-  $1 is in DISABLED_SERVICES; not checked"
}

# Services running
docker_check "n8n container running" "container_running n8n"
http_check "n8n HTTP responding" "curl -sf --max-time 10 http://localhost:5678/"
opted_out mcp-filesystem || mcp_check "MCP filesystem" "initialize with the token works, without it 401 (3100, not published)" mcp-filesystem 3100
opted_out mcp-fetch || mcp_check "MCP fetch" "initialize with the token works, without it 401 (3103, not published)" mcp-fetch 3103
opted_out mcp-browser || mcp_check "MCP browser" "initialize with the token works, without it 401 (3101, not published)" mcp-browser 3101 node
# Both sit on an internal network (#68): in through mcp-relay, out through mcp-egress.
if (( ! DOCKER_ANSWERS )); then
    check "mcp-relay and mcp-egress: not checked, cannot query docker" false
elif container_running mcp-fetch || container_running mcp-browser; then
    healthy_check mcp-relay "mcp-relay healthy (the way in to MCP fetch and browser)"
    healthy_check mcp-egress "mcp-egress healthy (their way out)"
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
