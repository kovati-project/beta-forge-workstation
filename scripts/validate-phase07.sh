#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Validate Phase 07: Training Pipeline
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase07.sh [-h|--help]

Checks Phase 07: directories, Label Studio, JupyterLab, the training compose file
and configs. Changes nothing.
Exit status: the number of failed checks.

Environment (each read from docker/.env when unset):
  DISABLED_SERVICES  label-studio in it: skipped while it has no container running
  JUPYTER_TOKEN      empty or "changeme": JupyterLab is not expected to run
Without a readable docker/.env (and no exported JUPYTER_TOKEN) a JupyterLab that
does not answer cannot be judged, and that is a failed check.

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
source "$REPO_ROOT/scripts/lib/jupyter-token.sh"      # jupyter_token_usable
source "$REPO_ROOT/scripts/lib/jupyter-gpu.sh"        # jupyter_gpu0_free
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

echo "=== Phase 07 Validation ==="
echo ""

docker_ask || check "$DOCKER_WHY" false
compose_ask || check "$COMPOSE_WHY" false
need_tools curl || check "$TOOLS_WHY" false

# Directories
check "Dataset directories exist" "[[ -d /data/datasets/images && -d /data/datasets/text ]]"
check "Checkpoint directories exist" "[[ -d /data/checkpoints/kohya && -d /data/checkpoints/axolotl ]]"
check "Notebooks directory exists" "[[ -d /data/notebooks ]]"

# Services
echo ""
# Opted out and not there: nothing to check (as healthcheck.sh).
LABEL_STUDIO_SKIP=0
if service_disabled label-studio && ! container_running label-studio 2>/dev/null; then
    LABEL_STUDIO_SKIP=1
    echo "-  Label Studio is in DISABLED_SERVICES; not checked"
else
    docker_check "Label Studio container running" "container_running label-studio"
    http_check "Label Studio HTTP responding" "curl -sf --max-time 10 http://localhost:8081/"
fi
# Without a readable docker/.env there is no saying whether it has a token.
ENV_WHY=""
if [[ -z "${JUPYTER_TOKEN+set}" ]]; then
    if [[ ! -f "$REPO_ROOT/docker/.env" ]]; then
        ENV_WHY="there is no docker/.env (run: bash scripts/init-secrets.sh)"
    elif [[ ! -r "$REPO_ROOT/docker/.env" ]]; then
        ENV_WHY="docker/.env is not readable by $(id -un) (run this as the user who owns it)"
    fi
fi
# Absent for a reason deploy-phase07.sh does not start it for: nothing to check.
JUPYTER_SKIP=""
if ! jupyter_token_usable; then
    # it may be restarting by design, which `docker ps` still lists
    curl -sf --max-time 5 -o /dev/null http://localhost:8888/jupyter/login 2>/dev/null \
        || JUPYTER_SKIP="JUPYTER_TOKEN is empty or 'changeme' in docker/.env, so it refuses to start"
elif (( DOCKER_ANSWERS )) && ! container_running jupyterlab && ! jupyter_gpu0_free; then
    JUPYTER_SKIP="not running, $JUPYTER_GPU0_REASON"
fi
if [[ -n "$JUPYTER_SKIP" && -n "$ENV_WHY" ]]; then
    check "JupyterLab not checked: $ENV_WHY" false
elif [[ -n "$JUPYTER_SKIP" ]]; then
    echo "-  JupyterLab not checked: $JUPYTER_SKIP"
else
    docker_check "JupyterLab container running" "container_running jupyterlab"
    JUPYTER_FAIL_BEFORE=$FAIL
    http_check "JupyterLab HTTP responding" "curl -sf --max-time 10 http://localhost:8888/jupyter/login"
    # A running container from before the /jupyter base URL answers 404 there for
    # good, as deploy-phase07.sh detects (#455, #469): say how to fix it.
    if (( FAIL > JUPYTER_FAIL_BEFORE && DOCKER_ANSWERS )) && container_running jupyterlab; then
        jupyter_code=$(curl -s --max-time 5 -o /dev/null -w '%{http_code}' http://localhost:8888/jupyter/login 2>/dev/null) || true
        if [[ "$jupyter_code" == 404 ]]; then
            echo "   JupyterLab answers 404 at /jupyter/login: its container was created before the"
            echo "   /jupyter base URL. Recreate it (ends running notebook kernels; files in"
            echo "   /data/notebooks are kept):"
            echo "     docker compose -f docker/compose.training.yml up -d --force-recreate jupyterlab"
        fi
    fi
fi

# Compose validation
echo ""
compose_check "compose.training.yml is valid" "docker compose -f docker/compose.training.yml config > /dev/null"
compose_check "Kohya service defined" "output_has 'kohya' docker compose -f docker/compose.training.yml config"
compose_check "Axolotl service defined" "output_has 'axolotl' docker compose -f docker/compose.training.yml config"
(( LABEL_STUDIO_SKIP )) || docker_check "Label Studio volume mounted" "output_has 'label-studio-data' docker inspect label-studio"

# Configs
echo ""
check "Kohya config template exists" "[[ -f configs/kohya/sdxl_lora.toml ]]"
check "Axolotl config template exists" "[[ -f configs/axolotl/qlora_4gpu.yml ]]"
check "Dataset converter script exists" "[[ -f scripts/convert_labelstudio_to_alpaca.py ]]"

# GPU assignment verification
echo ""
warn "Kohya has GPU 1,2 assigned — verify: docker inspect kohya | grep NVIDIA_VISIBLE"
warn "Axolotl has GPU 0,1,2,3 assigned — verify: docker inspect axolotl | grep NVIDIA_VISIBLE"
warn "JupyterLab has GPU 0 assigned — verify: docker inspect jupyterlab | grep NVIDIA_VISIBLE"

# Manual checks
echo ""
if (( ! LABEL_STUDIO_SKIP )); then
    warn "Label Studio login works with admin@local.dev and LABEL_STUDIO_PASSWORD from docker/.env"
    warn "Can access uploaded dataset files from Label Studio UI"
fi
warn "JupyterLab login works with JUPYTER_TOKEN from docker/.env"
warn "PyTorch and CUDA available in JupyterLab container"
warn "Kohya and Unsloth images can be pulled (on-demand)"
warn "Axolotl image can be pulled (on-demand)"

echo ""
echo "Result: ${PASS} passed, ${FAIL} failed, ${WARN} manual checks"
[[ $FAIL -eq 0 ]] && echo -e "${GREEN}Phase 07 READY${NC}" || echo -e "${RED}Phase 07 NOT READY — fix failures above${NC}"
exit $FAIL
