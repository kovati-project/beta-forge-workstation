#!/usr/bin/env bash
# Test harness for scripts/convert-fp8-block.sh, the host wrapper that runs
# scripts/convert-fp8-block.py in the vLLM image. (The converter itself is
# tested by test-fp8-convert.sh / test_fp8_convert.py with torch.)
#
# docker is a stub that records its arguments, so what is checked is the
# `docker run` line: no GPUs, no network, the models mount read-only for
# --check, the directory names, the image and CPU limits. df and nproc are
# stubs too (free space and core count); MODELS_DIR is a scratch directory.
# The script runs from a copy of the repository's parts it needs, so that the
# docker/.env it reads is the test's. test-fp8-convert.sh picks the image the
# same way and is run here too, with python3 stubbed to have no torch.
#
# Usage: bash scripts/tests/test-convert-fp8-block.sh   (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)" || exit 1
[[ -n "$WORK" && -d "$WORK" ]] || { echo "mktemp -d gave no directory" >&2; exit 1; }
trap 'rm -rf "$WORK"' EXIT
COPY="$WORK/repo"
mkdir -p "$COPY/scripts/tests" "$COPY/docker"
cp -R "$ROOT/scripts/lib" "$COPY/scripts/"
cp "$ROOT/scripts/convert-fp8-block.sh" "$COPY/scripts/"
cp "$ROOT/scripts/tests/test-fp8-convert.sh" "$COPY/scripts/tests/"
SCRIPT="$COPY/scripts/convert-fp8-block.sh"
ENV_FILE="$COPY/docker/.env"

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; sed 's/^/       /' <<<"${OUT:-}" | tail -12;
        [[ -s "$ARGS" ]] && sed 's/^/       arg: /' "$ARGS"; fi
}
says()     { grep -qF -- "$1" <<<"$OUT"; }
lacks()    { ! grep -qF -- "$1" <<<"$OUT"; }
rc_is()    { [[ "$RC" -eq "$1" ]]; }
has_arg()  { grep -qxF -- "$1" "$ARGS"; }
lacks_arg() { ! grep -qxF -- "$1" "$ARGS"; }
# arg_after <flag> <value>: <value> is the argument right after <flag>.
arg_after() { awk -v f="$1" -v v="$2" 'p && $0 == v {ok=1} {p = ($0 == f)} END {exit !ok}' "$ARGS"; }
no_docker() { [[ ! -e "$ARGS" ]]; }

# ── stubs ─────────────────────────────────────────────────────────────────────
#   docker: writes each argument on its own line to $ARGS, exits $STUB_DOCKER_RC
#   df:     reports $STUB_FREE_KB available (default 100 GiB)
#   nproc:  prints $STUB_NPROC (default 16)
BIN="$WORK/bin"
ARGS="$WORK/docker.args"
mkdir -p "$BIN"
cat > "$BIN/docker" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$@" > "$ARGS"
exit "\${STUB_DOCKER_RC:-0}"
EOF
cat > "$BIN/df" <<'EOF'
#!/usr/bin/env bash
echo "Filesystem     1024-blocks      Used Available Capacity Mounted on"
echo "/dev/stub      999999999  1 ${STUB_FREE_KB:-104857600} 1% /"
EOF
cat > "$BIN/nproc" <<'EOF'
#!/usr/bin/env bash
echo "${STUB_NPROC:-16}"
EOF
for c in sudo nvidia-smi; do
    printf '#!/usr/bin/env bash\necho "%s $*" >> "%s"\nexit 1\n' "$c" "$WORK/host.log" > "$BIN/$c"
done
chmod +x "$BIN"/*

MODELS="$WORK/models"
mkdir -p "$MODELS/qwen-bf16" "$MODELS/qwen3.8-27b-fp8" "$MODELS/other-ref" "$MODELS/Model+v2"
head -c 20480 /dev/zero > "$MODELS/qwen-bf16/model.safetensors"   # 20 KiB: needs ~12 KiB free

run() { # run [VAR=value ...] -- <args>: sets OUT and RC
    local envs=()
    while [[ $# -gt 0 && "$1" != -- ]]; do envs+=("$1"); shift; done
    [[ "${1:-}" == -- ]] && shift
    rm -f "$ARGS"
    OUT=$(env -u VLLM_IMAGE -u VLLM_TAG -u REFERENCE -u CONVERT_THREADS -u CONVERT_CPUS \
        HOME="$WORK" PATH="$BIN:$PATH" MODELS_DIR="$MODELS" ${envs[@]+"${envs[@]}"} \
        timeout 60 bash "$SCRIPT" "$@" 2>&1 </dev/null)
    RC=$?
}

# the one default of ${VLLM_TAG:-...} in compose.inference.yml
COMPOSE_TAG=$(sed -n 's|^ *image: vllm/vllm-openai:\${VLLM_TAG:-\([^}]*\)}$|\1|p' \
    "$ROOT/docker/compose.inference.yml" | sort -u)
check "compose.inference.yml has one default vLLM tag" eval '[[ -n $COMPOSE_TAG && $COMPOSE_TAG != *[[:space:]]* ]]'

echo "convert-fp8-block.sh: usage"
run -- --help
check "--help exits 0"                       rc_is 0
check "--help shows the synopsis"            says "bash scripts/convert-fp8-block.sh <src-dir> [dst-dir] [--check] [--overwrite]"
check "--help lists the env knobs"           says "CONVERT_CPUS"
check "--help prints no code"                lacks "set -euo"
check "--help runs nothing"                  no_docker
run -- -h
check "-h exits 0"                           rc_is 0
run --
check "no arguments: exits 1"                rc_is 1
check "  prints the usage"                   says "<src-dir> [dst-dir]"
check "  runs nothing"                       no_docker

echo "convert-fp8-block.sh: conversion"
run -- qwen-bf16
check "exits with docker's status (0)"       rc_is 0
check "says what it converts"                says "convert: $MODELS/qwen-bf16 -> $MODELS/qwen-bf16-fp8"
check "runs a throwaway container"           has_arg "--rm"
check "with no network"                      arg_after --network none
check "with no GPUs"                         bash -c '! grep -q -- "--gpus\|NVIDIA_VISIBLE_DEVICES\|--runtime" "$1"' _ "$ARGS"
check "named after the source"               arg_after --name fp8-convert-qwen-bf16
check "models mounted read-write"            has_arg "$MODELS:/models:rw"
check "the converter mounted read-only"      has_arg "$COPY/scripts/convert-fp8-block.py:/convert.py:ro"
check "default image is compose's default"   has_arg "vllm/vllm-openai:$COMPOSE_TAG"
check "runs under nice -n 10"                arg_after --entrypoint nice
check "--src"                                arg_after --src /models/qwen-bf16
check "--dst defaults to <src>-fp8"          arg_after --dst /models/qwen-bf16-fp8
check "--reference defaults to qwen3.8-27b-fp8" arg_after --reference /models/qwen3.8-27b-fp8
check "half the cores as threads (16 -> 8)"  has_arg "CONVERT_THREADS=8"
check "--cpus follows the threads"           arg_after --cpus 8
check "no extra flags passed"                lacks_arg "--check"
check "never sudo or nvidia-smi"             [ ! -e "$WORK/host.log" ]

run -- qwen-bf16/ qwen-out/
check "an explicit dst, trailing / dropped"  arg_after --dst /models/qwen-out
check "  src trailing / dropped"             arg_after --src /models/qwen-bf16

run -- qwen-bf16 --check
check "--check: exits 0"                     rc_is 0
check "--check: models mounted read-only"    has_arg "$MODELS:/models:ro"
check "--check: passed to the converter"     has_arg "--check"
check "--check: dst still defaults"          arg_after --dst /models/qwen-bf16-fp8

run -- qwen-bf16 qwen-out --overwrite
check "--overwrite passed through"           has_arg "--overwrite"
check "--overwrite keeps the mount writable" has_arg "$MODELS:/models:rw"

run REFERENCE=other-ref VLLM_TAG=v9.9.9 CONVERT_THREADS=3 CONVERT_CPUS=2.5 -- qwen-bf16
check "REFERENCE overrides the reference"    arg_after --reference /models/other-ref
check "VLLM_TAG picks the image tag"         has_arg "vllm/vllm-openai:v9.9.9"
check "CONVERT_THREADS"                      has_arg "CONVERT_THREADS=3"
check "CONVERT_CPUS"                         arg_after --cpus 2.5
run VLLM_IMAGE=registry.invalid/vllm:x -- qwen-bf16
check "VLLM_IMAGE wins"                      has_arg "registry.invalid/vllm:x"

run -- Model+v2
check "an odd source name is safe in the container name" arg_after --name fp8-convert-Model-v2

echo "convert-fp8-block.sh: the image tag, as compose resolves VLLM_TAG"
image_is() { has_arg "vllm/vllm-openai:$1"; }
dotenv() { printf "$1" > "$ENV_FILE"; } # printf format
run -- qwen-bf16
check "no docker/.env: exit 0, no noise"     eval '[[ $RC -eq 0 ]] && lacks WARNING && lacks .env'
dotenv 'VLLM_TAG=v1.0.0\nOTHER=x\nVLLM_TAG=v2.0.0\n'
run -- qwen-bf16
check "VLLM_TAG of docker/.env, last wins"   image_is v2.0.0
run VLLM_TAG=v9.9.9 -- qwen-bf16
check "the environment wins over docker/.env" image_is v9.9.9
run VLLM_TAG= -- qwen-bf16
check "an empty VLLM_TAG exported: the default, not docker/.env" image_is "$COMPOSE_TAG"
run VLLM_IMAGE=registry.invalid/vllm:x VLLM_TAG=v9.9.9 -- qwen-bf16
check "VLLM_IMAGE wins over both"            has_arg "registry.invalid/vllm:x"
dotenv '\texport VLLM_TAG = "v3.0.0" # pinned\r\n'
run -- qwen-bf16
check "export, quotes, comment, CRLF"        image_is v3.0.0
dotenv 'VLLM_TAG=v3.1.0   # pinned\n'
run -- qwen-bf16
check "unquoted with a trailing comment"     image_is v3.1.0
dotenv 'BASE=v4.0.0\nVLLM_TAG=${BASE}\n'
run -- qwen-bf16
check "a reference is expanded"              image_is v4.0.0
for empty in 'VLLM_TAG=\n' 'VLLM_TAG=""\n' 'VLLM_TAG=v1\nVLLM_TAG=\n' '# VLLM_TAG=v1\n'; do
    dotenv "$empty"
    run -- qwen-bf16
    check "docker/.env '$empty': the default" image_is "$COMPOSE_TAG"
done
if [[ $EUID -ne 0 ]]; then
    dotenv 'VLLM_TAG=v5.0.0\n'
    chmod 000 "$ENV_FILE"
    run -- qwen-bf16
    check "unreadable docker/.env: still runs" rc_is 0
    check "  with the default"               image_is "$COMPOSE_TAG"
    check "  and says so"                    says "cannot read $ENV_FILE"
    run VLLM_TAG=v9.9.9 -- qwen-bf16
    check "  not when VLLM_TAG is exported"  lacks "cannot read"
    chmod 600 "$ENV_FILE"
fi

echo "test-fp8-convert.sh: the image of its container"
mkdir -p "$WORK/notorch"
printf '#!/usr/bin/env bash\nexit 1\n' > "$WORK/notorch/python3"
chmod +x "$WORK/notorch/python3"
SCRIPT="$COPY/scripts/tests/test-fp8-convert.sh"
dotenv 'VLLM_TAG=v6.0.0\n'
run PATH="$WORK/notorch:$BIN:$PATH" --
check "VLLM_TAG of docker/.env"              image_is v6.0.0
run PATH="$WORK/notorch:$BIN:$PATH" VLLM_TAG=v9.9.9 --
check "the environment wins"                 image_is v9.9.9
rm "$ENV_FILE"
run PATH="$WORK/notorch:$BIN:$PATH" --
check "no docker/.env: compose's default"    image_is "$COMPOSE_TAG"
SCRIPT="$COPY/scripts/convert-fp8-block.sh"

echo "fp8-block-conversion.md: the load test"
RUNBOOK="$ROOT/docs/runbooks/fp8-block-conversion.md"
check "starts the stack's image"             grep -qF '"$(vllm_image "$PWD")"' "$RUNBOOK"
check "  and no fixed tag"                   eval '! grep -q "vllm/vllm-openai:v[0-9]" "$RUNBOOK"'

echo "convert-fp8-block.sh: refusals"
for bad in "a/b" "../qwen-bf16" ".hidden" "/abs"; do
    run -- "$bad"
    check "src '$bad' refused (exit 1)"      rc_is 1
    check "  says it must be a plain name"   says "must be a plain directory name under $MODELS"
    check "  runs nothing"                   no_docker
done
run -- qwen-bf16 ../escape
check "dst '../escape' refused"              rc_is 1
check "  runs nothing"                       no_docker
run REFERENCE=../ref -- qwen-bf16
check "REFERENCE '../ref' refused"           rc_is 1
run -- missing-model
check "a missing source: exit 1"             rc_is 1
check "  says which"                         says "$MODELS/missing-model not found"
check "  runs nothing"                       no_docker
run REFERENCE=missing-ref -- qwen-bf16
check "a missing reference: exit 1"          rc_is 1
check "  says which"                         says "reference $MODELS/missing-ref not found"
# The script wants 6/10 of the source's size free: one KiB more passes, exactly that fails.
NEED_KB=$(( $(du -sk "$MODELS/qwen-bf16" | cut -f1) * 6 / 10 ))
run STUB_FREE_KB=$((NEED_KB + 1)) -- qwen-bf16
check "free space just over 6/10 of the source: runs" rc_is 0
run STUB_FREE_KB="$NEED_KB" -- qwen-bf16
check "free space of exactly 6/10: refused"        rc_is 1
check "  runs nothing"                             no_docker
run STUB_FREE_KB=4 -- qwen-bf16
check "too little free space: exit 1"        rc_is 1
check "  says so"                            says "GB free in $MODELS"
check "  runs nothing"                       no_docker
run STUB_FREE_KB=0 -- qwen-bf16 --check
check "a full disk: --check still runs"      rc_is 0
check "  with the models read-only"          has_arg "$MODELS:/models:ro"

echo "convert-fp8-block.sh: docker failures"
run STUB_DOCKER_RC=125 -- qwen-bf16
check "docker failing: its status is the exit status" rc_is 125
NODOCKER="$WORK/nodocker"
mkdir -p "$NODOCKER"
cp "$BIN/df" "$BIN/nproc" "$NODOCKER/"
for t in bash awk du cut dirname env printenv; do
    p=$(command -v "$t") && printf '#!%s\nexec %q "$@"\n' "$(command -v sh)" "$p" > "$NODOCKER/$t"
done
chmod +x "$NODOCKER"/*
rm -f "$ARGS"
OUT=$(cd "$WORK" && env -i HOME="$WORK" PATH="$NODOCKER" MODELS_DIR="$MODELS" "$(command -v bash)" "$SCRIPT" qwen-bf16 2>&1 </dev/null)
RC=$?
check "docker missing: exit 127"             rc_is 127
check "  says docker is not found"           says "docker"

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
