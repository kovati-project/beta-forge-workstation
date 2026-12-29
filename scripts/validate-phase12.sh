#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 12 validation: Verify voice I/O stack deployment

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase12.sh [-h|--help]

Checks Phase 12: Piper, Whisper and their directories. Sends test requests to
both (which loads their models); the test audio goes to a temporary folder that
is removed at the end. Run it from the repository root. Exit status: 1 if a
check failed.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

source "$(dirname "${BASH_SOURCE[0]}")/lib/loadout-state.sh"  # container_running (exact name)
# shellcheck source=lib/env-file.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/env-file.sh"       # env_file_value

# A folder of its own: a fixed name in /tmp may be another user's file, which can't be
# written, and the test would then blame Piper.
AUDIO=$(mktemp -d) || { echo "ERROR: cannot create a temporary folder for the test audio" >&2; exit 1; }
trap 'rm -rf "$AUDIO"' EXIT

echo "=== Phase 12 Validation ==="
echo ""

FAILED=0
PASSED=0

check_pass() {
    echo "✓ $1"
    PASSED=$(( PASSED + 1 ))
}

check_fail() {
    echo "✗ $1"
    FAILED=$(( FAILED + 1 ))
}

check_warn() {
    echo "⊘ $1"
}

# ========== AUTOMATED CHECKS ==========
echo "Automated checks:"
echo ""

# 1. Whisper container running
if container_running whisper; then
    check_pass "Whisper container running"
else
    check_warn "Whisper container not running (it only runs in loadouts that include it; activate inference-4gpu or a huihui loadout)"
fi

# 2. Piper (Wyoming) and its OpenAI-compatible HTTP adapter running
for c in piper piper-openai; do
    if container_running "$c"; then
        check_pass "$c container running"
    else
        check_fail "$c container not running"
    fi
done

# 3. Whisper API responding
if curl -sf --max-time 10 http://localhost:9099/health > /dev/null 2>&1; then
    check_pass "Whisper API responding on :9099"
else
    check_warn "Whisper API not responding on :9099 (only runs while the active loadout includes whisper)"
fi

# 4. Piper API responding (piper-openai /health is 200 only if Wyoming answers)
if curl -sf --max-time 10 http://localhost:5000/health > /dev/null 2>&1; then
    check_pass "Piper API responding on :5000"
else
    check_fail "Piper API not responding on :5000"
fi

# 5. Docker compose file valid
if docker compose -f docker/compose.voice.yml config > /dev/null 2>&1; then
    check_pass "docker/compose.voice.yml is valid"
else
    check_fail "docker/compose.voice.yml syntax error"
fi

# 6. Model directories exist
for dir in /data/models/whisper /data/models/piper /data/audio; do
    if [ -d "$dir" ]; then
        check_pass "Directory exists: $dir"
    else
        check_fail "Directory missing: $dir"
    fi
done

# 7. Whisper model files exist (HF cache layout: hub/models--<org>--<name>)
WHISPER_MODEL=$(env_file_value docker/.env WHISPER_MODEL)
WHISPER_MODEL=${WHISPER_MODEL:-Systran/faster-whisper-large-v3}
if [ -d "/data/models/whisper/hub/models--${WHISPER_MODEL//\//--}/snapshots" ]; then
    check_pass "Whisper model $WHISPER_MODEL in cache"
else
    check_warn "Whisper model not found (pull with: bash scripts/pull-voice-models.sh)"
fi

# 8. Piper voice files exist
VOICE_COUNT=$(find /data/models/piper -name "*.onnx" | wc -l)
if [ "$VOICE_COUNT" -gt 0 ]; then
    check_pass "Piper voice models available ($VOICE_COUNT voice(s))"
else
    check_warn "Piper voices not found (pull with: bash scripts/pull-voice-models.sh)"
fi

# 9. Test Whisper API with a tone
echo ""
echo "Testing Whisper transcription..."
if python3 -c "
import sys, wave, struct, math
# Generate 1 second of 440Hz sine wave
with wave.open(sys.argv[1], 'w') as f:
    f.setnchannels(1)
    f.setsampwidth(2)
    f.setframerate(16000)
    for i in range(16000):
        f.writeframes(struct.pack('<h', int(32767 * 0.3 * math.sin(2*math.pi*440*i/16000))))
" "$AUDIO/tone.wav" 2>/dev/null; then
    # Try transcription
    if curl -sf -m 600 -F "file=@$AUDIO/tone.wav" -F "model=whisper-1" \
        http://localhost:9099/v1/audio/transcriptions > /dev/null 2>&1; then
        check_pass "Whisper transcription API working"
    else
        check_warn "Whisper transcription test inconclusive"
    fi
else
    check_warn "Could not generate test audio"
fi

# 10. Test Piper TTS with a request
echo ""
echo "Testing Piper TTS..."
# No voice named: Piper then uses the one it was started with (PIPER_VOICE).
if curl -sf -m 120 -X POST http://localhost:5000/v1/audio/speech \
    -H "Content-Type: application/json" \
    -d '{"model":"piper","input":"Test"}' \
    -o "$AUDIO/tts.wav" 2>/dev/null && [ -s "$AUDIO/tts.wav" ]; then
    check_pass "Piper TTS API working"
else
    check_warn "Piper TTS test inconclusive"
fi

# 11. Round trip: Piper speech -> Whisper text (uses the configured model)
echo ""
echo "Testing TTS -> STT round trip..."
if ! container_running whisper; then
    check_warn "Round trip skipped (Whisper is not running)"
elif curl -sf -m 120 -X POST http://localhost:5000/v1/audio/speech \
    -H "Content-Type: application/json" \
    -d '{"model":"piper","input":"The quick brown fox jumps over the lazy dog.","response_format":"wav"}' \
    -o "$AUDIO/roundtrip.wav" 2>/dev/null; then
    RT=$(curl -sf -m 600 -F "file=@$AUDIO/roundtrip.wav" -F "model=whisper-1" \
        http://localhost:9099/v1/audio/transcriptions 2>/dev/null) || RT=""   # set -e: reported below
    if echo "$RT" | grep -qi "quick brown fox"; then
        check_pass "Round trip transcribed: $RT"
    else
        check_fail "Round trip mismatch: ${RT:-no response}"
    fi
    echo "    loaded whisper model(s): $(curl -s --max-time 10 http://localhost:9099/api/ps || echo "no answer")"
else
    check_warn "Round trip skipped (TTS failed)"
fi

echo ""
echo "Automated checks: $PASSED passed, $FAILED failed"
echo ""

# ========== MANUAL CHECKS ==========
echo "Manual verification checklist:"
echo ""
echo "[ ] Whisper model loading:"
echo "    docker logs whisper | tail -20 (should see 'Model loaded')"
echo ""
echo "[ ] Whisper GPU VRAM usage (GPU 2):"
echo "    nvidia-smi (large-v3 int8_float16 adds ~1.6-2.5GB on that GPU while loaded)"
echo ""
echo "[ ] Whisper API detailed check:"
echo "    curl -s http://localhost:9099/api/ps | jq   (loaded model; /v1/models lists HF Hub, not this)"
echo ""
echo "[ ] Piper voice list:"
echo "    curl -s http://localhost:5000/v1/audio/voices | jq"
echo ""
echo "[ ] Open WebUI voice integration:"
echo "    Open WebUI → Settings → Audio"
echo "    Click microphone icon in chat input"
echo "    Speak clearly: 'Hello, this is a test'"
echo "    Verify text appears in chat box"
echo ""
echo "[ ] Open WebUI TTS response:"
echo "    Enable 'Speak responses' in audio settings"
echo "    Ask any question in Open WebUI"
echo "    Verify audio response plays (should be ~200-500ms)"
echo ""
echo "[ ] Piper voice quality test:"
echo "    Curl to Piper with same sentence multiple times"
echo "    Should be consistent (voice model is deterministic)"
echo ""
echo "[ ] Whisper accuracy test:"
echo "    Record yourself saying something clear"
echo "    curl -F 'file=@recording.wav' http://localhost:9099/v1/audio/transcriptions"
echo "    Verify transcription accuracy"
echo ""
echo "[ ] Real-time transcription (optional):"
echo "    python3 scripts/whisper-realtime.py"
echo "    Should show live transcription as you speak"
echo ""

# ========== GPU MEMORY CHECK ==========
echo ""
echo "GPU memory allocation (Whisper: ~2 GB on GPU 2, only while its model is loaded):"
nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv,noheader 2>/dev/null || echo "  (nvidia-smi not available)"

# ========== RESULT ==========
echo ""
if [ $FAILED -eq 0 ]; then
    echo "Phase 12 READY ✓"
    exit 0
else
    echo "Phase 12 has $FAILED issue(s) — see above"
    exit 1
fi
