#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 11 deployment: Code Generation Stack
# Deploys OpenHands autonomous agent, configures Continue.dev IDE integration, model routing

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/deploy-phase11.sh [-h|--help]

Deploys Phase 11, code generation: makes /data/openhands and /data/code-cache
(with sudo), starts OpenHands (docker/compose.codegen.yml), writes the model and
base URL of its container into OpenHands' saved settings (when there are none
yet, says what to save), and starts the OpenHands overseer when docker/.env has
OVERSEER_API_TOKEN (with OVERSEER_SUPERVISOR=bedrock, the BEDROCK_AWS keys too).

Environment:
  DISABLED_SERVICES         with openhands in it, neither OpenHands nor the
                            overseer is started (default: the value in docker/.env)
  PHASE11_OVERSEER_TIMEOUT  seconds to wait for the overseer to be healthy
                            (default 180)
  DOCKER_CALL_TIMEOUT       seconds for Docker to say what state the OpenHands
                            container is in (default 30)
  REMOVE_ORPHAN_FORCE=1     remove a running container of these names that
                            belongs to another compose project
  DEPLOY_WARNINGS_FILE      file the warnings are also added to (deploy-all.sh
                            sets it)

Exit status: 0 done (a warning does not change it; OpenHands that is still
starting is one); 1 an unfinished write of docker/.env, a missing compose file,
an OpenHands that does not answer and whose container is restarting or has
exited, or an overseer that did not come up or whose doctor failed; 2 a bad
argument. Another command that fails stops it with a non-zero status.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/phase-warnings.sh
source "$REPO_ROOT/scripts/lib/phase-warnings.sh"    # phase_warning
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"
# shellcheck source=lib/optional-services.sh
source "$REPO_ROOT/scripts/lib/optional-services.sh"   # DISABLED_SERVICES (#385)
# The relative paths below (docker/, configs/) are the repo's, wherever this is run from.
cd "$REPO_ROOT"

DOCKER_LIMIT=$(wait_seconds "${DOCKER_CALL_TIMEOUT:-30}" 30 DOCKER_CALL_TIMEOUT)
(( DOCKER_LIMIT > 0 )) || DOCKER_LIMIT=30
# "<status> <restart count>" of the openhands container, not of a sandbox
# (openhands-runtime-*) or the overseer; empty when Docker does not say.
openhands_state() {
    timeout --foreground -k 5 "$DOCKER_LIMIT" docker inspect --type container \
        --format '{{.State.Status}} {{.RestartCount}}' openhands 2>/dev/null || true
}

echo "=== Phase 11: Code Generation ==="
echo ""

# Nothing is applied from a docker/.env that a failed write may have cut short.
env_file_complete "$REPO_ROOT/docker/.env" || exit 1

# Verify Phase 06 (Loadout Manager) is running
echo "Checking Phase 06 (Loadout Manager)..."
if ! curl -sf --max-time 10 http://localhost:8800/health > /dev/null 2>&1; then
    echo "WARNING: Loadout Manager not running (optional for Phase 11)"
else
    echo "✓ Loadout Manager running"
fi
echo ""

# The coding model (Qwen3.8-27B on vllm-4gpu) serves OpenHands, Continue.dev
# and Copilot Chat; vllm-embed serves Continue's codebase embeddings.
echo "Checking vLLM coding model (vllm-4gpu :8002) and embeddings (vllm-embed :8003)..."
if curl -sf --max-time 10 http://localhost:8002/v1/models 2>/dev/null | grep -q '"qwen3.8-27b"'; then
    echo "✓ vllm-4gpu serving qwen3.8-27b"
else
    phase_warning "WARNING: vllm-4gpu is not serving qwen3.8-27b, which the IDE tools ask for by name (OpenHands uses the active loadout's chat model by default)."
    echo "  Activate the inference-4gpu loadout, which includes vllm-embed (a switch stops the active loadout):"
    echo "  in the loadout manager UI, or: curl -X POST http://localhost:8800/activate/inference-4gpu"
fi
if curl -sf --max-time 10 http://localhost:8003/v1/models 2>/dev/null | grep -q '"nomic-embed-text"'; then
    echo "✓ vllm-embed serving nomic-embed-text"
else
    phase_warning "WARNING: vllm-embed is not serving nomic-embed-text (Continue codebase search, Open WebUI RAG)"
fi
echo ""

# Verify docker compose file exists
if [ ! -f "docker/compose.codegen.yml" ]; then
    echo "ERROR: docker/compose.codegen.yml not found"
    exit 1
fi

# Create storage directories
echo "Creating storage directories..."
sudo mkdir -p /data/openhands
sudo mkdir -p /data/code-cache
# Only the directories themselves: /data/openhands/state holds OpenHands' saved
# settings (LLM API key) and must not be made world-readable by a re-run (#291).
sudo chmod 755 /data/openhands /data/code-cache
echo "✓ Directories created"
echo ""

# What this run did with OpenHands, for the closing text.
openhands_summary="not started: openhands is in DISABLED_SERVICES"
# Opted out (DISABLED_SERVICES): not created, not started, not waited for, as in
# start-all.sh. A container that already exists is left alone.
if service_disabled openhands; then
    echo "-  openhands is in DISABLED_SERVICES; not starting it"
else
    # Start OpenHands service
    echo "Starting OpenHands..."
    remove_orphan openhands ai-codegen
    ensure_workstation_network
    docker compose -f docker/compose.codegen.yml up -d openhands
    echo "✓ OpenHands container started"
    echo ""
    read -r _ restarts_before <<< "$(openhands_state)"

    # Wait for OpenHands to be ready
    echo "Waiting for OpenHands to initialize..."
    for i in {1..30}; do
        if curl -sf --max-time 5 http://localhost:3003 > /dev/null 2>&1; then
            break
        fi
        if [ $i -eq 30 ]; then
            echo "WARNING: OpenHands still initializing (might take a moment)"
        fi
        sleep 1
    done

    # Verify OpenHands is responding
    echo ""
    echo "Verifying services..."
    if curl -sf --max-time 10 http://localhost:3003 > /dev/null 2>&1; then
        echo "✓ OpenHands responding on :3003"
        openhands_summary="https://openhands.ai.local (http://localhost:3003 on the host; loopback only)"
    else
        # A slow first start is a running container. A crash loop is mostly seen
        # "restarting", or "running" with more restarts than right after `up`.
        read -r state restarts <<< "$(openhands_state)"
        if [[ -n "$state" ]] && { [[ "$state" != running ]] || (( restarts > ${restarts_before:-$restarts} )); }; then
            echo "ERROR: OpenHands does not answer on :3003 and its container is not staying up (status: $state, restarts: $restarts)"
            echo "  Logs: docker logs --tail 50 openhands"
            exit 1
        fi
        phase_warning "⊘ OpenHands initializing (might need more time)"
        openhands_summary="started, but not answering on :3003 yet (docker logs openhands)"
    fi

    # OpenHands keeps its own saved settings in /data/openhands/state, and those
    # win over the LLM_* env vars after the first start. Sync model and base URL
    # into them, as the running container has them: compose.codegen.yml's defaults,
    # or OPENHANDS_LLM_MODEL / OPENHANDS_LLM_BASE_URL from docker/.env (#383).
    # Posting without llm_api_key keeps the stored key.
    WANT_MODEL=$(docker exec openhands printenv LLM_MODEL || true)
    WANT_URL=$(docker exec openhands printenv LLM_BASE_URL || true)
    # The settings, then a line with the HTTP status (404 until some are saved).
    settings_rc=0
    ANSWER=$(curl -sf --max-time 10 -w '\n%{http_code}' http://localhost:3003/api/settings) || settings_rc=$?
    if [ -z "$WANT_MODEL" ] || [ -z "$WANT_URL" ]; then
        phase_warning "WARNING: could not read LLM_MODEL / LLM_BASE_URL from the openhands container; its saved settings were not synced"
    elif [ "$settings_rc" = 0 ]; then
        SETTINGS=${ANSWER%$'\n'*}
        BODY=$(WANT_MODEL="$WANT_MODEL" WANT_URL="$WANT_URL" python3 -c '
import json, os, sys
s = json.load(sys.stdin)
want = {"llm_model": os.environ["WANT_MODEL"], "llm_base_url": os.environ["WANT_URL"]}
if all(s.get(k) == v for k, v in want.items()):
    sys.exit(0)
s.update(want)
drop = {"llm_api_key_set", "search_api_key_set", "provider_tokens_set", "secrets_store", "email", "email_verified"}
print(json.dumps({k: v for k, v in s.items() if v is not None and k not in drop}))
' <<< "$SETTINGS")
        if [ -n "$BODY" ]; then
            curl -sf --max-time 30 -X POST http://localhost:3003/api/settings -H 'Content-Type: application/json' -d "$BODY" > /dev/null \
                && echo "✓ OpenHands saved settings now use $WANT_MODEL via $WANT_URL" \
                || phase_warning "WARNING: could not update OpenHands settings to $WANT_MODEL via $WANT_URL"
        else
            echo "✓ OpenHands saved settings already use $WANT_MODEL via $WANT_URL"
        fi
    elif [ "${ANSWER##*$'\n'}" = 404 ]; then
        # It starts no conversation without them, and its form offers a cloud model.
        phase_warning "-  OpenHands has no saved settings yet. Open it and save them once with model $WANT_MODEL"
        echo "   and base URL $WANT_URL (under Advanced), or save anything and run this again to sync both"
    else
        phase_warning "WARNING: could not read OpenHands' saved settings; they were not synced. Run this again once it answers"
    fi
fi

# ── OpenHands overseer (docs/runbooks/openhands-overseer.md) ─────────────────
# Opt-in. Started only when docker/.env has OVERSEER_API_TOKEN (the container
# refuses to start without one; `bash scripts/init-secrets.sh
# --ensure-overseer-token` adds it), and with OVERSEER_SUPERVISOR=bedrock only
# when the Bedrock credentials are there too. A skip always says why. Once it is
# started, an overseer that does not come up healthy, or whose doctor reports a
# failure, fails the phase (#291). The token is never printed.
echo ""
echo "OpenHands overseer:"
OVERSEER_TIMEOUT=$(wait_seconds "${PHASE11_OVERSEER_TIMEOUT:-180}" 180 PHASE11_OVERSEER_TIMEOUT)
# env_value KEY: the value compose reads for KEY from docker/.env (lib/env-file.sh)
env_value() { env_file_value "$REPO_ROOT/docker/.env" "$1" || true; }
overseer_summary="skipped (opt-in; the reason is under \"OpenHands overseer\" above)"
if service_disabled openhands; then
    # its depends_on would start openhands
    echo "⊘ Overseer skipped: openhands is in DISABLED_SERVICES, and the overseer needs it"
elif [ ! -f docker/.env ]; then
    echo "⊘ Overseer skipped: docker/.env not found (run: bash scripts/init-secrets.sh)"
elif [ ! -r docker/.env ]; then
    echo "⊘ Overseer skipped: docker/.env is not readable by $(id -un); run this phase as the user who owns it"
elif [ -z "$(env_value OVERSEER_API_TOKEN)" ]; then
    echo "⊘ Overseer skipped: no OVERSEER_API_TOKEN in docker/.env (the overseer is opt-in). To turn it on:"
    echo "    bash scripts/init-secrets.sh --ensure-overseer-token && bash scripts/deploy-phase11.sh"
elif [ "$(env_value OVERSEER_SUPERVISOR)" = bedrock ] \
    && { [ -z "$(env_value BEDROCK_AWS_ACCESS_KEY_ID)" ] || [ -z "$(env_value BEDROCK_AWS_SECRET_ACCESS_KEY)" ]; }; then
    echo "⊘ Overseer skipped: OVERSEER_SUPERVISOR=bedrock needs BEDROCK_AWS_ACCESS_KEY_ID and BEDROCK_AWS_SECRET_ACCESS_KEY in docker/.env"
else
    echo "Starting OpenHands overseer..."
    sudo mkdir -p /data/openhands/overseer
    sudo chown 10001:10001 /data/openhands/overseer   # the container's unprivileged user
    remove_orphan openhands-overseer ai-codegen
    # It waits for OpenHands to be healthy (depends_on), so this fails when OpenHands does not come up.
    if ! docker compose -f docker/compose.codegen.yml up -d --build openhands-overseer; then
        echo "ERROR: could not start openhands-overseer (it needs OpenHands healthy first: docker ps --filter name=openhands)"
        exit 1
    fi
    if ! status=$(wait_for_healthy "$OVERSEER_TIMEOUT" openhands-overseer); then
        echo "ERROR: openhands-overseer is not healthy after ${OVERSEER_TIMEOUT}s (status: $status)"
        echo "  Logs: docker logs --tail 50 openhands-overseer"
        exit 1
    fi
    if ! wait_for_url http://localhost:3004/health 30; then
        echo "ERROR: openhands-overseer is healthy but http://localhost:3004/health does not answer on the host"
        exit 1
    fi
    if ! docker exec openhands-overseer python -m overseer doctor; then
        echo "ERROR: the overseer doctor reported failures (see above)"
        exit 1
    fi
    echo "✓ Overseer ready on :3004 (loopback; from the LAN: https://overseer.ai.local with scripts/overseer.py; token: OVERSEER_API_TOKEN in docker/.env)"
    overseer_summary="ready on :3004"
fi

echo ""
echo "=== Setup Complete ==="
echo ""
echo "Code generation stack:"
echo ""
echo "  OpenHands (autonomous agent):      $openhands_summary"
echo "  OpenHands overseer:                $overseer_summary"
echo "  LLM API for LAN clients (#213):    https://ai.local/v1 with LLM_PROXY_LAN_API_KEY as Bearer key"
echo "    (qwen3.8-27b, nomic-embed-text, kovati-chat; the vLLM ports :8002/:8003 are loopback only)"
echo ""
echo "Next steps:"
echo ""
echo "1. Install Continue.dev in your IDE:"
echo "   VS Code:   code --install-extension Continue.continue"
echo "   PyCharm:   Marketplace → search 'Continue'"
echo "   Neovim:    git clone https://github.com/continuedev/continue.git"
echo ""
echo "2. Configure Continue.dev:"
echo "   Copy configs/continue/config.yaml to:"
echo "   ~/.continue/config.yaml"
echo ""
echo "3. Configure VS Code Copilot Chat (Manage Models -> Custom Endpoint):"
echo "   URL https://ai.local/v1, model qwen3.8-27b, tool calling on,"
echo "   API key = LLM_PROXY_LAN_API_KEY from docker/.env (docs/runbooks/stable-llm-endpoint.md)"
echo ""
echo "4. Test Continue.dev:"
echo "   Ctrl+L (VS Code): Start a code chat session"
echo "   Select a code block, run /security-review slash command"
echo ""
echo "5. Test tab autocomplete:"
echo "   Type incomplete code, wait for suggestions (should be instant)"
echo ""
step=6
if ! service_disabled openhands; then
    echo "$step. Test OpenHands:"
    echo "   Visit https://openhands.ai.local (or tunnel: ssh -L 3003:localhost:3003 <host>)"
    echo "   Create workspace and run tasks like:"
    echo "   - 'Implement a FastAPI endpoint for X with tests'"
    echo "   - 'Fix the failing test in test_module.py'"
    echo "   - 'Refactor this function to use async/await'"
    echo ""
    step=$((step + 1))
fi
echo "$step. Run validation:"
echo "   bash scripts/validate-phase11.sh"
