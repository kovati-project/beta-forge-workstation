#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 09 validation: Verify storage stack deployment
# Checks: MinIO, Qdrant, PostgreSQL, Langfuse, buckets, collections

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase09.sh [-h|--help]

Checks Phase 09: MinIO, Qdrant, PostgreSQL, Langfuse, the compose file and the
directories. Changes nothing.
Langfuse has to have a running container that is not unhealthy and answer on
:3002. One that is still starting, or is unhealthy while its page already
answers, is waited for; the check fails if that does not change in time.

Environment:
  PHASE09_TIMEOUT    seconds to wait for Langfuse (default 120)
  DISABLED_SERVICES  with langfuse in it, Langfuse is not checked unless its
                     container is running (default: the value in docker/.env)

Exit status: 1 if a check failed.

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

# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"        # wait_seconds, wait_for_url
# shellcheck source=lib/loadout-state.sh
source "$REPO_ROOT/scripts/lib/loadout-state.sh"       # container_running
# shellcheck source=lib/optional-services.sh
source "$REPO_ROOT/scripts/lib/optional-services.sh"   # DISABLED_SERVICES (#385)
source "$REPO_ROOT/scripts/lib/validate-docker.sh"  # time limit, Ctrl-C, docker_ask
# The compose and config files below are the repo's, wherever this is run from.
repo_cd "$REPO_ROOT"
LANGFUSE_WAIT=$(wait_seconds "${PHASE09_TIMEOUT:-120}" 120 PHASE09_TIMEOUT)   # as deploy-phase09.sh

echo "=== Phase 09 Validation ==="
echo ""

FAILED=0
PASSED=0

# Helper functions
check_pass() {
    echo "✓ $1"
    PASSED=$(( PASSED + 1 ))
}

check_fail() {
    echo "✗ $1"
    FAILED=$(( FAILED + 1 ))
}

check_warn() {
    echo "⊘ $1"
}

# what_answered <url>: for a failed check, what the url answers with
what_answered() {
    local code
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$1" 2>/dev/null) || true
    case "$code" in
        [1-9][0-9][0-9]) echo "HTTP $code" ;;
        *) echo "no answer" ;;
    esac
}

# "<status> <health, or none>"; fails without the container or an answer from docker
langfuse_state() {
    docker inspect --type container -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' langfuse 2>/dev/null
}

check_langfuse() {
    local state waited="" elapsed=0 started said=""
    # Just after a start (deploy-all.sh --validate) the health state lags behind the
    # page: "starting" until the first check has run, and "unhealthy" after a long first
    # start until a check passes again. Wait for it, within one limit.
    while :; do
        started=$SECONDS
        state=$(langfuse_state) || state=""
        case "$state" in
            "running starting") ;;
            "running unhealthy")
                curl -sf --max-time 10 http://localhost:3002 > /dev/null 2>&1 || break ;;
            *) break ;;
        esac
        elapsed=$(( elapsed + SECONDS - started ))
        (( elapsed < LANGFUSE_WAIT )) || break
        [[ -n "$said" ]] || echo "  Langfuse is ${state#running }: waiting up to ${LANGFUSE_WAIT}s for its health check"
        said=1
        sleep 2
        elapsed=$(( elapsed + 2 ))
    done
    # Without a health check only the page tells; then look at the container again.
    if [[ "$state" == "running none" ]]; then
        wait_for_url http://localhost:3002 "$LANGFUSE_WAIT" 2 || waited=" after ${LANGFUSE_WAIT}s"
        state=$(langfuse_state) || state=""
    fi
    case "$state" in
        "running healthy"|"running none")
            # the page, and the health route of docker/compose.storage.yml
            if ! http_answer http://localhost:3002; then
                check_fail "${ANSWER_WHY:-Langfuse not responding on :3002 ($(what_answered http://localhost:3002)$waited; check: docker logs langfuse)}"
            elif ! http_answer http://localhost:3002/api/public/health '"status": ?"OK"'; then
                check_fail "${ANSWER_WHY:-Langfuse: http://localhost:3002/api/public/health does not pass ($(what_answered http://localhost:3002/api/public/health); check: docker logs langfuse)}"
            else
                check_pass "Langfuse responding on :3002"
            fi ;;
        "running starting")
            check_fail "Langfuse is still starting after ${LANGFUSE_WAIT}s: wait a minute, then run this again (if it stays so: docker logs langfuse)" ;;
        "running unhealthy")
            check_fail "Langfuse is unhealthy: its container fails its health check (check: docker logs --tail 50 langfuse)" ;;
        restarting\ *)
            check_fail "Langfuse keeps restarting (check: docker logs --tail 50 langfuse)" ;;
        "")
            if docker ps -q > /dev/null 2>&1; then
                check_fail "Langfuse container is missing (deploy it: bash scripts/deploy-phase09.sh)"
            else
                check_fail "Langfuse not checked: cannot query docker (try: docker ps)"
            fi ;;
        "created "*)   # never started: it has no log
            check_fail "Langfuse container is created, not running (deploy it: bash scripts/deploy-phase09.sh)" ;;
        "paused "*)
            check_fail "Langfuse container is paused, not running (run: docker unpause langfuse)" ;;
        *)
            check_fail "Langfuse container is ${state%% *}, not running (check: docker logs --tail 50 langfuse)" ;;
    esac
}

# ========== AUTOMATED CHECKS ==========
echo "Automated checks:"
echo ""

docker_ask || check_fail "$DOCKER_WHY"
compose_ask || check_fail "$COMPOSE_WHY"
need_tools curl || check_fail "$TOOLS_WHY"

# 1. MinIO API responding
if lacks_tool "MinIO API on :9000" curl; then
    :
elif curl -sf --max-time 10 http://localhost:9000/minio/health/live > /dev/null 2>&1; then
    check_pass "MinIO API responding on :9000"
else
    check_fail "MinIO API not responding on :9000"
fi

# 2. MinIO console responding
if lacks_tool "MinIO Console on :9001" curl; then
    :
elif http_answer http://localhost:9001; then
    check_pass "MinIO Console responding on :9001"
else
    check_warn "${ANSWER_WHY:-MinIO Console not responding (takes time to initialize)}"
fi

# 3. Qdrant REST API responding
if lacks_tool "Qdrant REST API on :6333" curl; then
    :
elif http_answer http://localhost:6333/collections '"collections": ?\['; then
    check_pass "Qdrant REST API responding on :6333"
else
    QDRANT_SAW=$(what_answered http://localhost:6333/collections)
    case "$QDRANT_SAW" in
        "HTTP 2"*) check_fail "${ANSWER_WHY:-Qdrant REST API not responding on :6333 ($QDRANT_SAW; check: docker logs qdrant)}" ;;
        "HTTP 401"|"HTTP 403")
            check_fail "Qdrant REST API on :6333 gives no access ($QDRANT_SAW)"
            # as deploy-phase09.sh: no part of this stack sends Qdrant a key
            echo "  It wants an API key. This stack sets none, and its scripts can't send one: look for"
            echo "  QDRANT__SERVICE__API_KEY, ...READ_ONLY_API_KEY or ...ALT_API_KEY in the container's"
            echo "  settings, or api_key in its config file. Or another server uses that port" ;;
        *) check_fail "Qdrant REST API not responding on :6333 ($QDRANT_SAW; check: docker logs qdrant)" ;;
    esac
fi

# 4. Qdrant health check
if lacks_tool "Qdrant health (:6333/healthz)" curl; then
    :
elif http_answer http://localhost:6333/healthz; then
    check_pass "Qdrant health check passing"
else
    check_fail "${ANSWER_WHY:-Qdrant health check failing (:6333/healthz)}"
fi

# 5. PostgreSQL responding: asked inside the container, as the host need not have
# the PostgreSQL client (as deploy-phase09.sh)
PG_RC=0
(( ! DOCKER_ANSWERS )) \
    || docker_within 1 docker exec postgres pg_isready -h 127.0.0.1 -U admin > /dev/null 2>&1 || PG_RC=$?
if (( ! DOCKER_ANSWERS )); then
    check_fail "PostgreSQL not checked: cannot query docker"
elif (( PG_RC == 0 )); then
    check_pass "PostgreSQL accepting connections"
elif [[ -n "$DOCKER_SILENT" ]]; then
    check_fail "PostgreSQL not checked: docker exec gave no answer in $DOCKER_SILENT s (check: docker logs --tail 50 postgres)"
else
    check_fail "PostgreSQL not accepting connections (check: docker logs postgres)"
fi

# 6. Langfuse: its container, the container's health check and its page. Opted out
# and not running: nothing to check (as healthcheck.sh and validate-phase07.sh).
LANGFUSE_SKIP=0
if service_disabled langfuse && ! container_running langfuse 2> /dev/null; then
    LANGFUSE_SKIP=1
    echo "-  Langfuse is in DISABLED_SERVICES; not checked"
else
    FAILED_BEFORE=$FAILED
    lacks_tool "Langfuse" curl || check_langfuse
    if service_disabled langfuse && (( FAILED > FAILED_BEFORE )); then
        echo "  It is in DISABLED_SERVICES but its container runs; after \"docker stop langfuse\" it is not checked"
    fi
fi

# 7. Docker compose file valid, 8. all services defined in it
if (( ! COMPOSE_ANSWERS )); then
    check_fail "docker/compose.storage.yml not checked: docker compose does not answer"
elif docker compose -f docker/compose.storage.yml config > /dev/null 2>&1; then
    check_pass "docker/compose.storage.yml is valid"
else
    check_fail "docker/compose.storage.yml syntax error"
fi

COMPOSE_SERVICES=(minio qdrant postgres langfuse)
(( COMPOSE_ANSWERS )) || COMPOSE_SERVICES=()
for service in ${COMPOSE_SERVICES[@]+"${COMPOSE_SERVICES[@]}"}; do
    if docker compose -f docker/compose.storage.yml config --services 2>/dev/null | grep -qx "$service"; then
        check_pass "Service defined: $service"
    else
        check_fail "Service not defined: $service"
    fi
done

# 9. Storage directories exist
for dir in /data/minio /data/documents/{research,code,security}; do
    if [ -d "$dir" ]; then
        check_pass "Directory exists: $dir"
    else
        check_fail "Directory missing: $dir"
    fi
done

# 10. Config files exist
for file in configs/postgres/init.sql scripts/sync-checkpoints.sh scripts/setup-qdrant.py scripts/ingest-documents.py; do
    if [ -f "$file" ]; then
        check_pass "File exists: $file"
    else
        check_fail "File missing: $file"
    fi
done

echo ""
echo "Automated checks: $PASSED passed, $FAILED failed"
echo ""

# ========== MANUAL CHECKS ==========
echo "Manual verification checklist:"
echo ""
echo "[ ] MinIO buckets created:"
echo "    - mc ls local/ (should show: models, loras, datasets, outputs, backups)"
echo ""
echo "[ ] PostgreSQL databases created:"
echo "    - docker exec postgres psql -U admin -d postgres -c '\\l' | grep -E 'langfuse|n8n|dify'"
echo ""
echo "[ ] Qdrant collections created:"
echo "    - curl http://localhost:6333/collections | jq"
echo "    - Should list: documents, code, research, security"
echo ""
if (( ! LANGFUSE_SKIP )); then
    echo "[ ] Langfuse accessible:"
    echo "    - Open https://langfuse.ai.local in browser"
    echo "    - Should show the sign-in page (sign-up is off by default, #474)"
    echo ""
fi
echo "[ ] Document ingestion working:"
echo "    - python3 scripts/setup-qdrant.py (initialize collections)"
echo "    - python3 -m venv ~/.local/share/beta-forge/ingest-venv"
echo "    - ~/.local/share/beta-forge/ingest-venv/bin/pip install requests qdrant-client pypdf cryptography"
echo "    - ~/.local/share/beta-forge/ingest-venv/bin/python scripts/ingest-documents.py (ingest sample docs)"
echo "    - curl http://localhost:6333/collections/research | jq '.result.points_count' (or code, security)"
echo ""
echo "[ ] Checkpoint sync working:"
echo "    - bash scripts/sync-checkpoints.sh (should complete without errors)"
echo ""
echo "[ ] Open WebUI RAG integration:"
echo "    - Nothing to set: docker/compose.webui.yml gives it http://qdrant:6333 and the model"
echo "      nomic-embed-text (localhost would be the Open WebUI container itself)"
echo "    - docker exec open-webui printenv VECTOR_DB QDRANT_URI RAG_EMBEDDING_MODEL"
echo "    - With a loadout active that runs vllm-embed: Workspace → Knowledge, upload a"
echo "      test PDF, then ask about it with # in a chat"
echo ""

# ========== RESULT ==========
echo ""
if [ $FAILED -eq 0 ]; then
    echo "Phase 09 READY ✓"
    exit 0
else
    echo "Phase 09 has $FAILED issue(s) — see above"
    exit 1
fi
