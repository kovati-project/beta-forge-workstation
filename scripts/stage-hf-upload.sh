#!/usr/bin/env bash
# Build a Hugging Face upload folder for a converted model without touching the
# served copy. Weights are hard-linked (same filesystem, no extra disk). Runs in
# a container because /data/models is root-owned.
#
# Arguments and environment: bash scripts/stage-hf-upload.sh --help
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/stage-hf-upload.sh <model-dir> <org/repo> <card.md> <source-repo>@<rev>

  model-dir    directory under MODELS_DIR, e.g. huihui-qwen3.8-27b-coder390-abliterated-fp8
  org/repo     target repo id; replaces {{REPO_ID}} in the card
  card.md      model card (configs/hf-model-cards/...); becomes README.md
  source@rev   HF repo id and commit of the BF16 source, recorded in CONVERSION.json

Builds STAGE_DIR/<repo> in a container, replacing what is there: the weights as
hard links, the card, CONVERSION.json, convert-fp8-block.py and LICENSE. A card
that still has {{...}} placeholders is refused. Nothing is uploaded; afterwards,
as yourself (needs `hf auth login` with a write token):
  hf upload <org/repo> STAGE_DIR/<repo> . --repo-type model

Environment:
  MODELS_DIR    converted models (default /data/models/vllm)
  STAGE_DIR     output (default /data/models/hf-upload); a directory of its own under
                the parent of MODELS_DIR: not in MODELS_DIR, and new, empty, used by
                this script before, or named hf-upload
  LICENSE_FROM  model in MODELS_DIR whose LICENSE is copied (default qwen3.8-27b-fp8)
  IMAGE         container image used (default vllm/vllm-openai:VLLM_TAG)
  VLLM_TAG      tag for the default image (else VLLM_TAG in docker/.env, else v0.23.0)
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
help_arg "$@"
for arg in "$@"; do [[ "$arg" != -* ]] || usage_error "unknown argument: $arg"; done
[ $# -eq 4 ] || usage_error "expected 4 arguments, got $#"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODELS_DIR="${MODELS_DIR:-/data/models/vllm}"
STAGE_DIR="${STAGE_DIR:-/data/models/hf-upload}"
LICENSE_FROM="${LICENSE_FROM:-qwen3.8-27b-fp8}"
# shellcheck source=lib/vllm-image.sh
source "$REPO/scripts/lib/vllm-image.sh"   # vllm_image
IMAGE="${IMAGE:-$(vllm_image "$REPO")}"

MODEL="${1%/}" REPO_ID="$2" CARD="$3" SOURCE="$4"
NAME="${REPO_ID#*/}"
# NAME becomes a directory that is deleted and rebuilt: never empty, "." or "..".
id='[A-Za-z0-9_][A-Za-z0-9._-]*'
[[ $REPO_ID =~ ^$id/$id$ ]] || { echo "ERROR: repo id must be org/name" >&2; exit 1; }
[[ $SOURCE =~ ^$id/$id@$id$ ]] || { echo "ERROR: source must be org/repo@commit" >&2; exit 1; }
[[ -d $MODELS_DIR/$MODEL && -f $MODELS_DIR/$MODEL/CONVERSION.json ]] \
  || { echo "ERROR: $MODELS_DIR/$MODEL is not a converted model (no CONVERSION.json)" >&2; exit 1; }
[[ -f $MODELS_DIR/$LICENSE_FROM/LICENSE ]] || { echo "ERROR: no LICENSE in $MODELS_DIR/$LICENSE_FROM" >&2; exit 1; }
[[ -f $CARD ]] || { echo "ERROR: card $CARD not found" >&2; exit 1; }

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
sed "s|{{REPO_ID}}|$REPO_ID|g" "$CARD" > "$tmp/README.md"
if grep -n '{{[A-Za-z0-9_]*}}' "$tmp/README.md"; then
  echo "ERROR: card still has placeholders (above)" >&2; exit 1
fi
cp "$REPO/scripts/convert-fp8-block.py" "$tmp/"

# Hard links can't cross bind mounts, so mount the common parent of MODELS_DIR
# and STAGE_DIR once (default: /data/models) and address both inside it.
MODELS_DIR="$(realpath "$MODELS_DIR")"
PARENT="$(dirname "$MODELS_DIR")"
STAGE_DIR="$(realpath -m "$STAGE_DIR")"
# Not PARENT itself and not in MODELS_DIR: STAGE_DIR/<repo> is deleted first, and
# could then be a served model or all of them.
case "$STAGE_DIR/" in
  "$PARENT/" | "$MODELS_DIR"/*)
    echo "ERROR: STAGE_DIR must be a directory of its own beside $MODELS_DIR, not $STAGE_DIR" >&2; exit 1 ;;
  "$PARENT"/*) STAGE_REL="${STAGE_DIR#"$PARENT"/}" ;;
  *) echo "ERROR: STAGE_DIR must be under $PARENT (same filesystem as the models)" >&2; exit 1 ;;
esac
mkdir -p "$STAGE_DIR" 2>/dev/null || true
MODELS_REL="$(basename "$MODELS_DIR")"

docker run --rm --network none \
  -v "$PARENT:/d" -v "$tmp:/extra:ro" \
  -e NAME="$NAME" -e MODEL="$MODEL" -e LICENSE_FROM="$LICENSE_FROM" \
  -e SRC_ID="${SOURCE%@*}" -e SRC_REV="${SOURCE#*@}" \
  -e MREL="$MODELS_REL" -e SREL="$STAGE_REL" \
  --entrypoint sh "$IMAGE" -euc '
    ln -s "/d/$MREL" /models
    # Other served models can be beside MODELS_DIR: only delete in a directory of ours.
    stage="/d/$SREL"; mark="$stage/.hf-upload-staging"
    if [ "${SREL##*/}" != hf-upload ] && [ ! -e "$mark" ] && [ -d "$stage" ] && [ -n "$(ls -A "$stage")" ]; then
      echo "ERROR: STAGE_DIR holds files that this script did not put there, or an older version did." >&2
      echo "Use a new directory, or if all of it is staged uploads: sudo touch STAGE_DIR/.hf-upload-staging" >&2
      exit 1
    fi
    mkdir -p "$stage"; : > "$mark"
    out="$stage/$NAME"; rm -rf "$out"; mkdir -p "$out"
    cp -al "/models/$MODEL/." "$out/"
    # Never edit a staged weight in place: it is the same file as the served one.
    # The files written below are unlinked first and replaced, not modified.
    rm -f "$out/README.md" "$out/CONVERSION.json" "$out/LICENSE" "$out/convert-fp8-block.py"
    cp /extra/README.md /extra/convert-fp8-block.py "$out/"
    cp "/models/$LICENSE_FROM/LICENSE" "$out/LICENSE"
    sed -e "s|\"source\": \"[^\"]*\"|\"source\": \"$SRC_ID@$SRC_REV\"|" \
        -e "s|\"reference\": \"[^\"]*\"|\"reference\": \"Qwen3.8-27B-FP8 (official)\"|" \
        "/models/$MODEL/CONVERSION.json" > "$out/CONVERSION.json"
    chmod a+rX "$out"; chmod a+r "$out"/README.md "$out"/CONVERSION.json "$out"/LICENSE "$out"/convert-fp8-block.py
    ls -la "$out" | grep -v safetensors
    stat -c "%h links  %n" "$out"/*.safetensors | head -3
  '
echo
echo "Staged: $STAGE_DIR/$NAME"
echo "Upload: hf upload $REPO_ID $STAGE_DIR/$NAME . --repo-type model"
