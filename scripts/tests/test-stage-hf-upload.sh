#!/usr/bin/env bash
# Stub tests for scripts/stage-hf-upload.sh. A copy of the script runs with
# /data/models replaced by a temp directory. docker is a stub that checks the
# command line and then runs the container's shell script in a temp directory
# that stands for the container, so what is linked, replaced and deleted is real.
# PATH holds only the stubs and links to the few tools used. No daemon, network,
# root or model needed.
#
# What this can NOT prove: that the real image has these tools, or that Docker
# mounts the directories as the stub does.
#
# Usage: bash scripts/tests/test-stage-hf-upload.sh   (exit 0 = all passed)

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)" || exit 1
trap 'rm -rf "$WORK"' EXIT
WORK="$(realpath "$WORK")" || exit 1

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; sed 's/^/       /' <<<"${OUT:-}" | tail -12; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}
says()  { grep -qF -- "$1" <<<"$OUT"; }
lacks() { ! says "$1"; }
logged() { grep -qF -- "$1" "$WORK/log"; }
no_docker() { ! grep -q '^docker' "$WORK/log"; }
holds() { [ "$(cat "$1" 2>/dev/null)" = "$2" ]; } # FILE CONTENT
same_file() { [ "$1" -ef "$2" ]; }

STUB="$WORK/bin"
TOOLS="$WORK/tools"
TMP="$WORK/tmp"
COPY="$WORK/repo"
mkdir -p "$STUB" "$TOOLS" "$TMP" "$WORK/home" "$COPY/scripts"
for t in bash sh env printenv cat cp chmod rm ln ls mkdir mktemp dirname basename realpath sed grep head stat; do
    ln -s "$(command -v "$t")" "$TOOLS/$t"
done

cp -R "$REPO/scripts/lib" "$COPY/scripts/"
sed "s|/data/models|$WORK/data/models|g" "$REPO/scripts/stage-hf-upload.sh" > "$COPY/scripts/stage-hf-upload.sh"
if grep -qF ':-/data/' "$COPY/scripts/stage-hf-upload.sh"; then
    echo "FAIL could not redirect the script away from /data; not running it" >&2
    exit 1
fi
echo "the converter" > "$COPY/scripts/convert-fp8-block.py"

# STUB_DOCKER_RC: the run fails with this code and does nothing.
cat > "$STUB/docker" <<'STUB_DOCKER'
#!/usr/bin/env bash
refuse() { echo "stub docker: unexpected: $*" >&2; exit 99; }
[ "${1-} ${2-} ${3-} ${4-}" = "run --rm --network none" ] || refuse "$*"
echo "docker run --network none" >> "$STUB_LOG"
shift 4
parent="" extra="" image="" vars=()
while [ $# -gt 0 ]; do
    case "$1" in
        -v) case "$2" in
                *:/d) parent=${2%:/d} ;;
                *:/extra:ro) extra=${2%:/extra:ro} ;;
                *) refuse "mount $2" ;;
            esac
            echo "mount $2" >> "$STUB_LOG"; shift 2 ;;
        -e) vars+=("$2"); shift 2 ;;
        --entrypoint) [ "$2" = sh ] || refuse "entrypoint $2"; image=$3; shift 3; break ;;
        *) refuse "option $1" ;;
    esac
done
[ $# -eq 2 ] && [ "$1" = -euc ] || refuse "command $*"
echo "image $image" >> "$STUB_LOG"
[ -z "${STUB_DOCKER_RC:-}" ] || exit "$STUB_DOCKER_RC"
case "$parent" in "$STUB_WORK"/*) ;; *) refuse "mount of $parent" ;; esac
case "$extra" in "$STUB_WORK"/*) ;; *) refuse "mount of $extra" ;; esac
# The container: a directory with d/ and extra/ as mounted, and the script's
# absolute paths made relative to it.
root=$(mktemp -d "$STUB_WORK/container.XXXXXX") || exit 99
ln -s "$parent" "$root/d"
ln -s "$extra" "$root/extra"
script=${2//\/models/.\/models}
script=${script//\"\/d\//\"d/}
script=${script//\/extra\//extra/}
if grep -qE "(^|[[:space:]=])[\"']?/[[:alnum:]_]" <<<"$script"; then refuse "an absolute path in the script"; fi
cd "$root" || exit 99
env -i PATH="$PATH" "${vars[@]}" sh -euc "$script"
rc=$?
rm -rf "$root"
exit "$rc"
STUB_DOCKER
printf '#!/usr/bin/env bash\necho "stub hf: nothing is uploaded by this script" >&2\necho hf >> "$STUB_LOG"\nexit 99\n' > "$STUB/hf"
printf '#!/usr/bin/env bash\necho "stub sudo: unexpected: $*" >&2\nexit 99\n' > "$STUB/sudo"
chmod +x "$STUB/docker" "$STUB/hf" "$STUB/sudo"

MODEL=coder-fp8
# data/models with a converted model and the model the LICENSE comes from.
models() { # [VLLM_DIR]
    V=${1:-$WORK/data/models/vllm}
    S="$(dirname "$V")/hf-upload"
    rm -rf "$WORK/data"
    mkdir -p "$V/$MODEL" "$V/qwen3.8-27b-fp8"
    echo weights-1 > "$V/$MODEL/model-00001.safetensors"
    echo weights-2 > "$V/$MODEL/model-00002.safetensors"
    echo '{}' > "$V/$MODEL/config.json"
    echo "served readme" > "$V/$MODEL/README.md"
    printf '{\n "source": "/local/path",\n "reference": "/other/path",\n "blocks": 8\n}\n' > "$V/$MODEL/CONVERSION.json"
    echo "the license" > "$V/qwen3.8-27b-fp8/LICENSE"
}
CARD="$WORK/my cards/card.md"
mkdir -p "$(dirname "$CARD")"
printf '# {{REPO_ID}}\nhf download {{REPO_ID}}\n' > "$CARD"

run() { # [VAR=value...] [-- ARGS...]; without -- the usual four arguments
    local vars=() args=(--usual)
    while [ $# -gt 0 ] && [ "$1" != -- ]; do vars+=("$1"); shift; done
    [ $# -eq 0 ] || { shift; args=("$@"); }
    [ "${args[0]-}" != --usual ] || args=("$MODEL" kovati-ai/coder "$CARD" org/base@abc123)
    : > "$WORK/log"
    OUT=$(cd "$WORK" && umask 077 && env -i PATH="$STUB:$TOOLS" HOME="$WORK/home" TMPDIR="$TMP" \
        STUB_LOG="$WORK/log" STUB_WORK="$WORK" "${vars[@]}" \
        bash "$COPY/scripts/stage-hf-upload.sh" "${args[@]}" 2>&1)
    RC=$?
}
tmp_is_empty() { [ -z "$(ls -A "$TMP")" ]; }

echo "staging"
models
O="$S/coder"
chmod 600 "$V/$MODEL/model-00001.safetensors"
run
check "exit 0" [ "$RC" -eq 0 ]
check "the first weight file is a hard link to the served one" \
    same_file "$O/model-00001.safetensors" "$V/$MODEL/model-00001.safetensors"
check "...and the second" same_file "$O/model-00002.safetensors" "$V/$MODEL/model-00002.safetensors"
check "...and a weight's mode is not changed" [ "$(stat -c %a "$V/$MODEL/model-00001.safetensors")" = 600 ]
check "the other model files are there" [ -f "$O/config.json" ]
check "the card is the README, with the repo id" holds "$O/README.md" "# kovati-ai/coder
hf download kovati-ai/coder"
check "CONVERSION.json records source and revision" grep -qF '"source": "org/base@abc123",' "$O/CONVERSION.json"
check "...the official reference, not a local path" grep -qF '"reference": "Qwen3.8-27B-FP8 (official)",' "$O/CONVERSION.json"
check "...and keeps the rest" grep -qF '"blocks": 8' "$O/CONVERSION.json"
check "the LICENSE of LICENSE_FROM" holds "$O/LICENSE" "the license"
check "the converter" holds "$O/convert-fp8-block.py" "the converter"
check "the served README is untouched" holds "$V/$MODEL/README.md" "served readme"
check "the served CONVERSION.json is untouched" grep -qF '"source": "/local/path"' "$V/$MODEL/CONVERSION.json"
check "the folder and what was written are readable by all" \
    [ "$(cd "$O" 2>/dev/null && stat -c %a . README.md CONVERSION.json LICENSE convert-fp8-block.py | grep -c '[4-7]$')" = 5 ]
check "the container has no network" logged "docker run --network none"
check "...the models' parent is mounted" logged "mount $WORK/data/models:/d"
check "...and the extras read-only" grep -q "^mount $TMP/.*:/extra:ro$" "$WORK/log"
# the one default of ${VLLM_TAG:-...} in compose.inference.yml
COMPOSE_TAG=$(sed -n 's|^ *image: vllm/vllm-openai:\${VLLM_TAG:-\([^}]*\)}$|\1|p' \
    "$REPO/docker/compose.inference.yml" | sort -u)
check "...the default image is compose's default" grep -qx "image vllm/vllm-openai:$COMPOSE_TAG" "$WORK/log"
check "...and nothing is said about a missing docker/.env" eval 'lacks WARNING && lacks docker/.env'
check "the temporary folder is removed" tmp_is_empty
check "says where it staged" says "Staged: $S/coder"
check "...and how to upload" says "Upload: hf upload kovati-ai/coder $S/coder . --repo-type model"
check "...without uploading" eval '! grep -qx hf "$WORK/log"'

echo stale > "$O/stale.txt"
mkdir -p "$S/another"
run -- "$MODEL/" kovati-ai/coder "$CARD" org/base@abc123
check "again, model-dir with a trailing slash: exit 0" [ "$RC" -eq 0 ]
check "...the folder is replaced" [ ! -e "$O/stale.txt" ]
check "...other staged folders stay" [ -d "$S/another" ]
check "...no model folder inside the staged one" [ ! -e "$O/$MODEL" ]

run VLLM_TAG=v9
check "VLLM_TAG picks the image tag" logged "image vllm/vllm-openai:v9"
run IMAGE=local/img:1 VLLM_TAG=v9
check "IMAGE wins" logged "image local/img:1"
ENV_FILE="$COPY/docker/.env"
mkdir -p "$COPY/docker"
printf 'VLLM_TAG="v7" # pinned\n' > "$ENV_FILE"
run
check "VLLM_TAG of docker/.env picks the image tag" logged "image vllm/vllm-openai:v7"
run VLLM_TAG=v9
check "...the environment wins over it" logged "image vllm/vllm-openai:v9"
run VLLM_TAG=
check "...an empty one in the environment too: the default" logged "image vllm/vllm-openai:$COMPOSE_TAG"
run IMAGE=local/img:1
check "...IMAGE wins over it" logged "image local/img:1"
printf 'VLLM_TAG=\n' > "$ENV_FILE"
run
check "an empty VLLM_TAG in docker/.env: the default" logged "image vllm/vllm-openai:$COMPOSE_TAG"
if [ "$EUID" -ne 0 ]; then
    printf 'VLLM_TAG=v7\n' > "$ENV_FILE"
    chmod 000 "$ENV_FILE"
    run
    check "unreadable docker/.env: exit 0, the default" eval '[ "$RC" -eq 0 ] && logged "image vllm/vllm-openai:$COMPOSE_TAG"'
    check "...and says so" says "cannot read $ENV_FILE"
fi
rm -f "$ENV_FILE"
run STAGE_DIR="$WORK/data/models/out dir"
check "STAGE_DIR with a space: exit 0" [ "$RC" -eq 0 ]
check "...staged there" [ -f "$WORK/data/models/out dir/coder/README.md" ]
models "$WORK/data/my models/vllm"
run MODELS_DIR="$V" STAGE_DIR="$S"
check "MODELS_DIR with a space: exit 0" [ "$RC" -eq 0 ]
check "...staged beside it" [ -f "$S/coder/model-00001.safetensors" ]

echo "refused, and docker is not run"
models
refused() { # <description> <exit code> <words> [VAR=value...] [-- ARGS...]
    local desc=$1 rc=$2 words=$3
    shift 3
    run "$@"
    check "$desc: exit $rc" [ "$RC" -eq "$rc" ]
    check "...says why" says "$words"
    check "...docker not run, nothing left in TMPDIR" eval 'no_docker && tmp_is_empty'
}
refused "no arguments" 2 "expected 4 arguments" --
refused "three arguments" 2 "expected 4 arguments" -- "$MODEL" o/n "$CARD"
refused "an option" 2 "unknown argument" -- "$MODEL" o/n "$CARD" --force
refused "a repo id without an organisation" 1 "org/name" -- "$MODEL" coder "$CARD" o/s@1
refused "a repo id with two slashes" 1 "org/name" -- "$MODEL" a/b/c "$CARD" o/s@1
refused "a source without a revision" 1 "org/repo@commit" -- "$MODEL" o/n "$CARD" org/base
refused "a source without an organisation" 1 "org/repo@commit" -- "$MODEL" o/n "$CARD" base@1
refused "a model that does not exist" 1 "not a converted model" -- nothing o/n "$CARD" o/s@1
refused "a model without CONVERSION.json" 1 "not a converted model" -- qwen3.8-27b-fp8 o/n "$CARD" o/s@1
refused "no LICENSE to copy" 1 "no LICENSE" LICENSE_FROM=nothing
refused "a card that does not exist" 1 "not found" -- "$MODEL" o/n "$WORK/no.md" o/s@1
printf '# {{REPO_ID}}\n{{BASE_MODEL}}\n' > "$WORK/unfilled.md"
refused "a card with a placeholder left" 1 "placeholders" -- "$MODEL" o/n "$WORK/unfilled.md" o/s@1
refused "STAGE_DIR outside the models' parent" 1 "STAGE_DIR must be under" STAGE_DIR="$WORK/elsewhere"
refused "...also by way of .." 1 "STAGE_DIR must be under" STAGE_DIR="$WORK/data/models/../out"
check "nothing was staged" [ ! -e "$S/coder" ]

run STUB_DOCKER_RC=7
check "a failed container: its exit code" [ "$RC" -eq 7 ]
check "...no success message" lacks "Staged:"
check "...the temporary folder is removed" tmp_is_empty

echo "the served models and other staged folders are safe"
models
echo "model's own license" > "$V/$MODEL/LICENSE"
echo "model's own converter" > "$V/$MODEL/convert-fp8-block.py"
run
check "a model that has these files is staged" [ "$RC" -eq 0 ]
check "...with the LICENSE of LICENSE_FROM" holds "$S/coder/LICENSE" "the license"
check "the served LICENSE is not written through its hard link" holds "$V/$MODEL/LICENSE" "model's own license"
check "...nor the served converter" holds "$V/$MODEL/convert-fp8-block.py" "model's own converter"

mkdir -p "$S/another"
for id in kovati-ai/ kovati-ai/. kovati-ai/.. /coder "o/a b"; do
    refused "repo id '$id'" 1 "org/name" -- "$MODEL" "$id" "$CARD" org/base@abc123
done
check "...other staged folders stay" [ -d "$S/another" ]

ln -s vllm "$WORK/data/models/link"
for dir in vllm vllm/ vllm/sub "vllm/$MODEL" link . hf-upload/..; do
    refused "STAGE_DIR '$dir'" 1 "a directory of its own" STAGE_DIR="$WORK/data/models/$dir" \
        -- "$MODEL" "kovati-ai/$MODEL" "$CARD" org/base@abc123
done
check "...the served model stays" holds "$V/$MODEL/model-00001.safetensors" weights-1
check "...and no folder is made in it" [ ! -e "$V/sub" ]

mkdir -p "$WORK/data/models/comfyui/checkpoints"
echo served > "$WORK/data/models/comfyui/checkpoints/a.safetensors"
run STAGE_DIR="$WORK/data/models/comfyui" -- "$MODEL" o/checkpoints "$CARD" org/base@abc123
check "STAGE_DIR with other files in it: exit 1" [ "$RC" -eq 1 ]
check "...says why" says "did not put there"
check "...the files stay" holds "$WORK/data/models/comfyui/checkpoints/a.safetensors" served
models
mkdir -p "$S/another"
run
check "hf-upload with folders of an older version of the script: exit 0" [ "$RC" -eq 0 ]
mkdir "$WORK/data/models/staging"
run STAGE_DIR="$WORK/data/models/staging"
check "an empty STAGE_DIR: exit 0" [ "$RC" -eq 0 ]
run STAGE_DIR="$WORK/data/models/staging"
check "...and again, when it is no longer empty" [ "$RC" -eq 0 ]
check "...the marker is not in the folder that is uploaded" [ ! -e "$WORK/data/models/staging/coder/.hf-upload-staging" ]

echo "unusual paths"
models
mv "$V/qwen3.8-27b-fp8" "$V/license from"
run LICENSE_FROM="license from"
check "LICENSE_FROM with a space" holds "$S/coder/LICENSE" "the license"
models
mv "$WORK/data/models" "$WORK/data/disk"
ln -s "$WORK/data/disk" "$WORK/data/models"
run
check "a models directory reached by a symlink: exit 0" [ "$RC" -eq 0 ]
check "...the folder is where the script says" [ -f "$S/coder/README.md" ]
rm "$WORK/data/models"

models
mv "$V/$MODEL" "$V/coder fp8"
run -- "coder fp8" kovati-ai/coder "$CARD" org/base@abc123
check "a model directory with a space: exit 0" [ "$RC" -eq 0 ]
check "...is staged" same_file "$S/coder/model-00001.safetensors" "$V/coder fp8/model-00001.safetensors"

models
printf '# {{REPO_ID}}\n{{SHA256}} {{revision}}\n' > "$WORK/unfilled.md"
refused "a placeholder with lower case or digits" 1 "placeholders" -- "$MODEL" o/n "$WORK/unfilled.md" o/s@1
refused "an empty revision" 1 "org/repo@commit" -- "$MODEL" o/n "$CARD" org/base@

echo
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
