#!/usr/bin/env bash
# Build a Hugging Face upload folder for a converted model without touching the
# served copy. Weights are hard-linked (same filesystem, no extra disk). Runs in
# a container because /data/models is root-owned.
#
#   bash scripts/stage-hf-upload.sh <model-dir> <org/repo> <card.md> <source-repo>@<rev>
#
#   model-dir    directory under MODELS_DIR, e.g. huihui-qwen3.8-27b-coder390-abliterated-fp8
#   org/repo     target repo id; replaces {{REPO_ID}} in the card
#   card.md      model card (configs/hf-model-cards/...); becomes README.md
#   source@rev   HF repo id and commit of the BF16 source, recorded in CONVERSION.json
#
# Output: $STAGE_DIR/<repo> (default /data/models/hf-upload/<repo>). Also adds
# convert-fp8-block.py and LICENSE (copied from LICENSE_FROM, default the
# reference model dir). Refuses to stage a card that still has {{...}} placeholders.
#
# Upload afterwards, as yourself (needs `hf auth login` with a write token):
#   hf upload <org/repo> $STAGE_DIR/<repo> . --repo-type model
set -euo pipefail

[[ $# -eq 4 ]] || { awk 'NR>1 && !/^#/ {exit} NR>1 {sub(/^# ?/, ""); print}' "$0"; exit 1; }
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODELS_DIR="${MODELS_DIR:-/data/models/vllm}"
STAGE_DIR="${STAGE_DIR:-/data/models/hf-upload}"
LICENSE_FROM="${LICENSE_FROM:-qwen3.8-27b-fp8}"
IMAGE="${IMAGE:-vllm/vllm-openai:${VLLM_TAG:-v0.23.0}}"

MODEL="${1%/}" REPO_ID="$2" CARD="$3" SOURCE="$4"
NAME="${REPO_ID#*/}"
[[ $REPO_ID == */* && $NAME != */* ]] || { echo "ERROR: repo id must be org/name" >&2; exit 1; }
[[ $SOURCE == */*@* ]] || { echo "ERROR: source must be org/repo@commit" >&2; exit 1; }
[[ -d $MODELS_DIR/$MODEL && -f $MODELS_DIR/$MODEL/CONVERSION.json ]] \
  || { echo "ERROR: $MODELS_DIR/$MODEL is not a converted model (no CONVERSION.json)" >&2; exit 1; }
[[ -f $MODELS_DIR/$LICENSE_FROM/LICENSE ]] || { echo "ERROR: no LICENSE in $MODELS_DIR/$LICENSE_FROM" >&2; exit 1; }
[[ -f $CARD ]] || { echo "ERROR: card $CARD not found" >&2; exit 1; }

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
sed "s|{{REPO_ID}}|$REPO_ID|g" "$CARD" > "$tmp/README.md"
if grep -n '{{[A-Z_]*}}' "$tmp/README.md"; then
  echo "ERROR: card still has placeholders (above)" >&2; exit 1
fi
cp "$REPO/scripts/convert-fp8-block.py" "$tmp/"

# Hard links can't cross bind mounts, so mount the common parent of MODELS_DIR
# and STAGE_DIR once (default: /data/models) and address both inside it.
MODELS_DIR="$(realpath "$MODELS_DIR")"
mkdir -p "$STAGE_DIR" 2>/dev/null || true
PARENT="$(dirname "$MODELS_DIR")"
case "$(realpath -m "$STAGE_DIR")/" in
  "$PARENT"/*) STAGE_REL="${STAGE_DIR#"$PARENT"/}" ;;
  *) echo "ERROR: STAGE_DIR must be under $PARENT (same filesystem as the models)" >&2; exit 1 ;;
esac
MODELS_REL="$(basename "$MODELS_DIR")"

docker run --rm --network none \
  -v "$PARENT:/d" -v "$tmp:/extra:ro" \
  -e NAME="$NAME" -e MODEL="$MODEL" -e LICENSE_FROM="$LICENSE_FROM" \
  -e SRC_ID="${SOURCE%@*}" -e SRC_REV="${SOURCE#*@}" \
  -e MREL="$MODELS_REL" -e SREL="$STAGE_REL" \
  --entrypoint sh "$IMAGE" -euc '
    ln -s "/d/$MREL" /models
    out="/d/$SREL/$NAME"; rm -rf "$out"; mkdir -p "$out"
    cp -al /models/$MODEL/. "$out/"
    # Never edit a staged weight in place: it is the same file as the served one.
    # README/CONVERSION.json are unlinked and replaced, not modified.
    rm -f "$out/README.md" "$out/CONVERSION.json"
    cp /extra/README.md /extra/convert-fp8-block.py "$out/"
    cp /models/$LICENSE_FROM/LICENSE "$out/LICENSE"
    sed -e "s|\"source\": \"[^\"]*\"|\"source\": \"$SRC_ID@$SRC_REV\"|" \
        -e "s|\"reference\": \"[^\"]*\"|\"reference\": \"Qwen3.8-27B-FP8 (official)\"|" \
        /models/$MODEL/CONVERSION.json > "$out/CONVERSION.json"
    chmod a+rX "$out"; chmod a+r "$out"/README.md "$out"/CONVERSION.json "$out"/LICENSE "$out"/convert-fp8-block.py
    ls -la "$out" | grep -v safetensors
    stat -c "%h links  %n" "$out"/*.safetensors | head -3
  '
echo
echo "Staged: $STAGE_DIR/$NAME"
echo "Upload: hf upload $REPO_ID $STAGE_DIR/$NAME . --repo-type model"
