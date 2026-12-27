#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 12 deployment: Voice I/O Stack
# Deploys Piper TTS (OpenAI-compatible API) and checks the Whisper STT setup.
# Whisper uses GPU memory, so it is part of the loadouts (compose.inference.yml)
# and starts with a loadout that includes it, never from here (#250).

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/deploy-phase12.sh [-h|--help]

Deploys Phase 12, voice: starts Piper TTS and its OpenAI-compatible adapter
(docker/compose.voice.yml). Whisper is not started here; loadouts include it.
Creates /data/models/whisper, /data/models/piper and /data/audio with sudo, sets
/data/audio to mode 755 (recursively), and removes a stopped whisper, piper or
piper-openai container left by another compose project.

Environment:
  PHASE12_TIMEOUT        seconds to wait for Piper (default 300)
  REMOVE_ORPHAN_FORCE=1  also remove such a container while it is running
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"    # wait_for_url (#291)
# shellcheck source=lib/phase-warnings.sh
source "$REPO_ROOT/scripts/lib/phase-warnings.sh"    # phase_warning
PIPER_TIMEOUT="${PHASE12_TIMEOUT:-300}"
# set -u takes a word in an arithmetic context for a variable name and ends the script
# ([0-9] would match more than ASCII digits in some locales)
if [[ "$PIPER_TIMEOUT" =~ ^[[:space:]]*([0123456789]{1,6})[[:space:]]*$ ]]; then
    PIPER_TIMEOUT=$((10#${BASH_REMATCH[1]}))
else
    echo "WARNING: PHASE12_TIMEOUT is not a whole number of seconds; using 300"
    PIPER_TIMEOUT=300
fi
# The relative paths below (docker/, configs/) are the repo's, wherever this is run from.
cd "$REPO_ROOT"

echo "=== Phase 12: Voice I/O ==="
echo ""

# Nothing is applied from a docker/.env that a failed write may have cut short.
env_file_complete "$REPO_ROOT/docker/.env" || exit 1

# Verify Phase 03 (vLLM) and Phase 05 (Open WebUI) for context
echo "Checking dependencies..."

if ! curl -sf --max-time 10 http://localhost:8002/v1/models > /dev/null 2>&1; then
    phase_warning "WARNING: vllm-4gpu not answering on :8002 (optional, but recommended for voice agent)"
else
    echo "✓ vllm-4gpu running"
fi

if ! curl -sf --max-time 10 http://localhost:3000 > /dev/null 2>&1; then
    phase_warning "WARNING: Open WebUI not answering on :3000 (needed for voice integration)"
else
    echo "✓ Open WebUI running"
fi
echo ""

# Verify docker compose file
if [ ! -f "docker/compose.voice.yml" ]; then
    echo "ERROR: docker/compose.voice.yml not found"
    exit 1
fi

# Create storage directories
echo "Creating storage directories..."
sudo mkdir -p /data/models/whisper
sudo mkdir -p /data/models/piper
sudo mkdir -p /data/audio
sudo chmod -R 755 /data/audio
echo "✓ Directories created"
echo ""

# Check if models are available
if [ -z "$(ls -d /data/models/whisper/hub/models--* 2>/dev/null)" ]; then
    phase_warning "WARNING: Whisper model not found"
    echo "Pull models first: bash scripts/pull-voice-models.sh"
fi

if [ -z "$(ls /data/models/piper/*.onnx 2>/dev/null)" ]; then
    echo "NOTE: no Piper voice in /data/models/piper yet; piper downloads PIPER_VOICE on first start"
fi
echo ""

# Validate docker compose
echo "Validating compose file..."
if docker compose -f docker/compose.voice.yml config > /dev/null 2>&1; then
    echo "✓ docker/compose.voice.yml valid"
else
    echo "✗ docker/compose.voice.yml has errors"
    exit 1
fi
echo ""

# Start voice services
echo "Starting Piper (TTS)..."
# compose.voice.yml has no whisper any more: it is a loadout member and starts with a
# loadout that includes it. A `whisper` container outside the ai-inference project
# (the old ai-voice one) sits outside every loadout and holds GPU memory: it must go
# (it also clashes with the loadout's own container name).
remove_orphan whisper ai-inference
remove_orphan piper ai-voice
remove_orphan piper-openai ai-voice
ensure_workstation_network
docker compose -f docker/compose.voice.yml up -d
echo "✓ Piper TTS starting (Whisper STT is not started here: it comes with a loadout that includes it)"
echo ""

echo ""
echo "Waiting for Piper (up to ${PIPER_TIMEOUT}s; the first start downloads the voice)..."
PIPER_UP=0
# /health on the adapter answers only while piper itself does.
wait_for_url http://localhost:5000/health "$PIPER_TIMEOUT" 2 && PIPER_UP=1

echo ""
echo "Verifying services..."
# Whisper is not this phase's to start, so its absence is not a failure.
if curl -sf --max-time 10 http://localhost:9099/health > /dev/null 2>&1; then
    echo "✓ Whisper STT responding on :9099 (the active loadout includes it)"
else
    echo "⊘ Whisper STT not answering on :9099: it only runs in loadouts that include it (inference-4gpu, huihui, ...)"
fi

if [ "$PIPER_UP" -eq 1 ]; then
    echo "✓ Piper TTS (piper-openai adapter) responding on :5000"
else
    echo "✗ Piper TTS not responding on :5000 after ${PIPER_TIMEOUT}s. Check: docker logs piper; docker logs piper-openai"
    echo "" >&2
    echo "=== Phase 12 FAILED: Piper is not serving (the containers are left as they are) ===" >&2
    exit 1
fi

echo ""
echo "=== Setup Complete ==="
echo ""
echo "Voice I/O services ready:"
echo ""
echo "  Whisper STT (transcription):  http://localhost:9099 (loopback only, #213; only while a loadout that includes it is active)"
echo "  Piper TTS (synthesis):        http://localhost:5000 (loopback only; Open WebUI uses piper-openai:8000)"
echo ""
echo "Next steps:"
echo ""
echo "1. Test Whisper (speech-to-text; needs a loadout that includes it, e.g. inference-4gpu):"
echo "   curl http://localhost:9099/api/ps   # loaded model (after one request)"
echo ""
echo "2. Test Piper (text-to-speech):"
echo "   curl -X POST http://localhost:5000/v1/audio/speech -H 'Content-Type: application/json' -d '{\"input\":\"hello\"}' -o hello.wav"
echo ""
echo "3. Open WebUI voice is pre-wired in docker/compose.webui.yml"
echo "   (STT http://whisper:8000/v1, TTS http://piper-openai:8000/v1)."
echo "   Recreate open-webui after this deploy so it picks the env up. It needs"
echo "   MCP_AUTH_TOKEN in docker/.env (empty bearer token otherwise), so first:"
echo "     bash scripts/init-secrets.sh --ensure-mcp-token"
echo "     docker compose -f docker/compose.webui.yml up -d open-webui"
echo "   If Admin → Settings → Audio was ever saved, set the same values there:"
echo "     STT: OpenAI, http://whisper:8000/v1, key EMPTY, model whisper-1"
echo "     TTS: OpenAI, http://piper-openai:8000/v1, key EMPTY, model piper"
echo ""
echo "4. Test voice in Open WebUI:"
echo "   Click microphone icon → speak → verify transcription"
echo "   Enable voice response to hear TTS"
echo ""
echo "5. Run validation:"
echo "   bash scripts/validate-phase12.sh"
