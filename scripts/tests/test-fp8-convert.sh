#!/usr/bin/env bash
# Run scripts/tests/test_fp8_convert.py. Uses local python3 if it has torch and
# safetensors, otherwise the vLLM image (CPU only, no network).
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
if python3 -c 'import torch, safetensors' 2>/dev/null; then
  exec python3 "$REPO/scripts/tests/test_fp8_convert.py"
fi
IMAGE="${VLLM_IMAGE:-vllm/vllm-openai:${VLLM_TAG:-v0.23.0}}"
exec docker run --rm --network none -v "$REPO/scripts:/scripts:ro" \
  --entrypoint python3 "$IMAGE" /scripts/tests/test_fp8_convert.py
