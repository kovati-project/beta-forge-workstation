#!/usr/bin/env bash
# Convert a BF16 model under /data/models/vllm to block FP8 that loads on the
# A5500s, using scripts/convert-fp8-block.py inside the vLLM image (CPU only,
# no GPUs, no network). See docs/runbooks/fp8-block-conversion.md.
#
#   bash scripts/convert-fp8-block.sh <src-dir> [dst-dir] [--check] [--overwrite]
#
# --check validates against the reference and test-quantizes one tensor of
# each kind, with the models mounted read-only. Nothing is written.
#
# Directory names are relative to MODELS_DIR. dst defaults to <src>-fp8.
#
# Env:
#   MODELS_DIR       host model root            (default /data/models/vllm)
#   REFERENCE        working FP8 model dir name (default qwen3.8-27b-fp8)
#   VLLM_IMAGE       image providing torch      (default vllm/vllm-openai:VLLM_TAG)
#   VLLM_TAG         tag for the default image  (else VLLM_TAG in docker/.env, else v0.23.0)
#   CONVERT_THREADS  torch CPU threads          (default: half the cores)
#   CONVERT_CPUS     docker --cpus limit        (default: same as threads)
set -euo pipefail

usage() { awk 'NR>1 && !/^#/ {exit} NR>1 {sub(/^# ?/, ""); print}' "$0"; exit "${1:-1}"; }
[[ ${1:-} == -h || ${1:-} == --help ]] && usage 0
[[ $# -ge 1 ]] || usage

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODELS_DIR="${MODELS_DIR:-/data/models/vllm}"
REFERENCE="${REFERENCE:-qwen3.8-27b-fp8}"
# shellcheck source=lib/vllm-image.sh
source "$REPO/scripts/lib/vllm-image.sh"   # vllm_image
VLLM_IMAGE="${VLLM_IMAGE:-$(vllm_image "$REPO")}"
THREADS="${CONVERT_THREADS:-$(( $(nproc) / 2 ))}"
CPUS="${CONVERT_CPUS:-$THREADS}"

SRC="${1%/}"; shift
DST="${SRC}-fp8"
if [[ $# -gt 0 && $1 != --* ]]; then DST="${1%/}"; shift; fi
EXTRA=("$@")
MOUNT_MODE=rw
for a in "$@"; do [[ $a == --check ]] && MOUNT_MODE=ro; done

for name in "$SRC" "$DST" "$REFERENCE"; do
  [[ $name != */* && $name != .* && -n $name ]] || { echo "ERROR: '$name' must be a plain directory name under $MODELS_DIR" >&2; exit 1; }
done
[[ -d "$MODELS_DIR/$SRC" ]]       || { echo "ERROR: $MODELS_DIR/$SRC not found" >&2; exit 1; }
[[ -d "$MODELS_DIR/$REFERENCE" ]] || { echo "ERROR: reference $MODELS_DIR/$REFERENCE not found" >&2; exit 1; }

# Need roughly half the source size free (FP8 weights + BF16 embeddings/lm_head).
# --check writes nothing, so a full disk doesn't matter to it.
if [[ $MOUNT_MODE == rw ]]; then
  need_kb=$(( $(du -sk "$MODELS_DIR/$SRC" | cut -f1) * 6 / 10 ))
  free_kb=$(df -Pk "$MODELS_DIR" | awk 'NR==2 {print $4}')
  (( free_kb > need_kb )) || { echo "ERROR: need ~$((need_kb/1048576)) GB free in $MODELS_DIR, have $((free_kb/1048576)) GB" >&2; exit 1; }
fi

echo "convert: $MODELS_DIR/$SRC -> $MODELS_DIR/$DST"
echo "         reference $REFERENCE, image $VLLM_IMAGE, $THREADS threads, --cpus $CPUS"

# /data/models/vllm is root-owned, so the container (root) does the writing.
# No --gpus: this must not touch the GPUs that are serving.
exec docker run --rm --network none \
  --name "fp8-convert-${SRC//[^a-zA-Z0-9_.-]/-}" \
  --cpus "$CPUS" \
  -e CONVERT_THREADS="$THREADS" \
  -v "$MODELS_DIR:/models:$MOUNT_MODE" \
  -v "$REPO/scripts/convert-fp8-block.py:/convert.py:ro" \
  --entrypoint nice "$VLLM_IMAGE" -n 10 python3 /convert.py \
    --src "/models/$SRC" --dst "/models/$DST" --reference "/models/$REFERENCE" \
    ${EXTRA[@]+"${EXTRA[@]}"}
