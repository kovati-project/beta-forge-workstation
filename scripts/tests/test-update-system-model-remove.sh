#!/usr/bin/env bash
# Test harness for `scripts/update-system.sh model-remove`. Runs the real script
# against a stub `docker` on PATH and a temporary VLLM_MODELS, so it needs no
# daemon and no /data. What it can NOT prove: that the real `docker inspect`
# prints Mounts/Args the way the stub does.
#
# Usage: bash scripts/tests/test-update-system-model-remove.sh   (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$(cd "$HERE/.." && pwd)/update-system.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}

# docker stub. Knobs (env):
#   STUB_DOCKER_DOWN=1     `docker ps` fails like a stopped daemon
#   STUB_CONTAINERS="a b"  ids `docker ps -q` prints
#   STUB_INSPECT_<id>=...  what `docker inspect --format` prints for <id>,
#                          in the script's "name|image|src:dst |args " shape
STUB="$WORK/bin"
mkdir -p "$STUB"
cat > "$STUB/docker" <<'EOS'
#!/usr/bin/env bash
case "$1" in
  ps)
    if [ -n "${STUB_DOCKER_DOWN:-}" ]; then
      echo "Cannot connect to the Docker daemon" >&2; exit 1
    fi
    for c in ${STUB_CONTAINERS:-}; do echo "$c"; done ;;
  inspect)
    v="STUB_INSPECT_${!#}"
    [ -n "${!v:-}" ] || { echo "Error: No such object" >&2; exit 1; }
    echo "${!v}" ;;
  *) echo "stub docker: unhandled: $*" >&2; exit 99 ;;
esac
EOS
chmod +x "$STUB/docker"

N=0
# new_env: fresh VLLM_MODELS with models alpha, beta, gamma and slot current -> alpha
new_env() {
    N=$((N + 1))
    M="$WORK/case$N/vllm"
    mkdir -p "$M/alpha" "$M/beta" "$M/gamma"
    echo w > "$M/alpha/w.bin"; echo w > "$M/beta/w.bin"; echo w > "$M/gamma/w.bin"
    ln -s alpha "$M/current"
    unset STUB_CONTAINERS STUB_INSPECT_c1 STUB_INSPECT_c2 STUB_INSPECT_c3 STUB_DOCKER_DOWN
}

# run_rm <args...>: answers "yes" to the prompt; sets RC and OUT
run_rm() {
    OUT=$(echo yes | PATH="$STUB:$PATH" VLLM_MODELS="$M" bash "$SCRIPT" model-remove "$@" 2>&1)
    RC=$?
}

echo "model-remove: unused model, no containers"
new_env
run_rm beta
check "exits 0" [ "$RC" -eq 0 ]
check "removes the directory" [ ! -e "$M/beta" ]

echo "model-remove: slot symlink target"
new_env
run_rm alpha
check "exits 1" [ "$RC" -eq 1 ]
check "names the symlink" grep -q "symlink $M/current" <<<"$OUT"
check "keeps the directory" [ -d "$M/alpha" ]
run_rm alpha --force
check "--force does not override" [ "$RC" -eq 1 ] && [ -d "$M/alpha" ]

echo "model-remove: non-slot symlink target"
new_env
ln -s "$M/gamma" "$M/registered"
run_rm gamma
check "exits 1" [ "$RC" -eq 1 ]
check "names the symlink" grep -q "symlink $M/registered" <<<"$OUT"

echo "model-remove: container mounts the model dir directly"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M/beta:/model |--model /model "
run_rm beta
check "exits 1" [ "$RC" -eq 1 ]
check "names the container" grep -q "container vllm-x mounts $M/beta" <<<"$OUT"
check "keeps the directory" [ -d "$M/beta" ]
run_rm beta --force
check "--force does not override" [ "$RC" -eq 1 ] && [ -d "$M/beta" ]
run_rm gamma
check "other model is removable" [ "$RC" -eq 0 ] && [ ! -e "$M/gamma" ]

echo "model-remove: container mounts the parent dir, --model names the subdir"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |--model /models/beta --port 8000 "
run_rm beta
check "refuses the served model" [ "$RC" -eq 1 ] && [ -d "$M/beta" ]
check "says what serves it" grep -q "container vllm-x serves /models/beta" <<<"$OUT"
run_rm gamma
check "removes a model it does not serve" [ "$RC" -eq 0 ] && [ ! -e "$M/gamma" ]

echo "model-remove: --model=<path> form"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |--model=/models/beta "
run_rm beta
check "refuses the served model" [ "$RC" -eq 1 ] && [ -d "$M/beta" ]

echo "model-remove: parent mount, --model goes through a slot symlink"
new_env
ln -sfn beta "$M/current"
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |--model /models/current "
run_rm beta
check "refuses (slot and container)" [ "$RC" -eq 1 ] && [ -d "$M/beta" ]
check "names the container" grep -q "container vllm-x serves /models/current" <<<"$OUT"

echo "model-remove: the loadout-manager mounts the models root (every real deployment)"
new_env
M_PARENT=$(dirname "$M")
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/loadout-manager|kovati/loadout-manager:latest|$M:/data/models/vllm $M_PARENT:/data/models |--reload "
run_rm beta
check "a non-serving container with a parent mount does not need --force" [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]
check "no 'cannot confirm' refusal"                          bash -c '! grep -q "Cannot confirm" <<<"$0"' "$OUT"

echo "model-remove: realistic deployment (manager + vLLM serving through a slot + embed)"
new_env
ln -sfn alpha "$M/large"
export STUB_CONTAINERS="c1 c2 c3"
M_PARENT=$(dirname "$M")
export STUB_INSPECT_c1="/loadout-manager|kovati/loadout-manager:latest|$M:/data/models/vllm $M_PARENT:/data/models |--reload "
export STUB_INSPECT_c2="/vllm-4gpu|vllm/vllm-openai:v0.23.0|$M:/models $WORK/hf:/root/.cache/huggingface |/models/large --served-model-name x "
export STUB_INSPECT_c3="/vllm-embed|vllm/vllm-openai:v0.23.0|$WORK/hf:/root/.cache/huggingface |--model nomic-ai/nomic-embed-text-v1.5 "
run_rm beta
check "an unused model is removable without --force"        [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]
run_rm alpha
check "the model served through the slot is refused"         [ "$RC" -eq 1 ] && [ -d "$M/alpha" ]
check "names the serving container"                          grep -q "container vllm-4gpu serves /models/large" <<<"$OUT"
run_rm alpha --force
check "--force does not override a served model"             [ "$RC" -eq 1 ] && [ -d "$M/alpha" ]

echo "model-remove: vLLM container serving another model through a parent mount"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |/models/gamma --port 8000 "
run_rm beta
check "does not block removing a different model"           [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]

echo "model-remove: vLLM container, parent mount, HF repo id (nothing local is served)"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |--model Qwen/Qwen3-8B "
run_rm beta
check "removable"                                            [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]

echo "model-remove: vLLM container, parent mount, args name no model (unsure)"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |--port 8000 "
run_rm beta
check "exits 1"                                              [ "$RC" -eq 1 ]
check "asks for --force"                                     grep -q -- "--force" <<<"$OUT"
check "prints what is using it"                              grep -q "vLLM container vllm-x mounts parent" <<<"$OUT"
check "keeps the directory"                                  [ -d "$M/beta" ]
run_rm beta --force
check "--force removes it"                                   [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]

echo "model-remove: one container is unsure, another definitely serves it"
new_env
export STUB_CONTAINERS="c1 c2"
export STUB_INSPECT_c1="/vllm-x|vllm/vllm-openai:v0.23.0|$M:/models |--port 8000 "
export STUB_INSPECT_c2="/vllm-y|vllm/vllm-openai:v0.23.0|$M:/models |/models/beta "
run_rm beta --force
check "--force still refuses the definite one"               [ "$RC" -eq 1 ] && [ -d "$M/beta" ]

echo "model-remove: unrelated container"
new_env
export STUB_CONTAINERS="c1" STUB_INSPECT_c1="/redis|redis:7|$WORK/other:/data |--save "
run_rm beta
check "removes the model" [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]

echo "model-remove: docker unreachable (unsure)"
new_env
export STUB_DOCKER_DOWN=1
run_rm beta
check "refuses" [ "$RC" -eq 1 ] && [ -d "$M/beta" ]
check "says docker cannot be queried" grep -q "cannot query docker" <<<"$OUT"
run_rm beta --force
check "--force removes it" [ "$RC" -eq 0 ] && [ ! -e "$M/beta" ]

echo
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
