#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 12 validation: Verify voice I/O stack deployment

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase12.sh [-h|--help]

Checks Phase 12: Piper, Whisper and their directories. Sends test requests to
both (which loads their models); the test audio goes to a temporary folder that
is removed at the end.

Piper is always checked: speech that fails or is not WAV audio fails the check.
Whisper is checked when the active loadout has it, and skipped when it does not.
When the Loadout Manager does not say (no answer, no loadout active), it is
checked while its container runs. During a loadout switch the check fails: run
it again.

A speech request may take 2 minutes and a transcription 10 (the first one loads
the model). After a transcription that did not answer, no other is sent.

Exit status: 0 no check failed (warnings and skipped checks do not fail), 1 a
check failed, 2 a bad argument.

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

source "$REPO_ROOT/scripts/lib/loadout-state.sh"  # container_running, loadout_read_scope
# shellcheck source=lib/env-file.sh
source "$REPO_ROOT/scripts/lib/env-file.sh"       # env_file_value
source "$REPO_ROOT/scripts/lib/validate-docker.sh"  # time limit, Ctrl-C, docker_ask
# The compose and config files below are the repo's, wherever this is run from.
repo_cd "$REPO_ROOT"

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

# request <body file> <seconds> <curl argument>...: 0 on HTTP 200. Else SEEN says
# what came instead (never the body), and CURL_RC is curl's exit status.
request() {
    local out=$1 limit=$2 code
    shift 2
    CURL_RC=0
    code=$(curl -s --max-time "$limit" -o "$out" -w '%{http_code}' "$@" 2>/dev/null) || CURL_RC=$?
    case "$CURL_RC" in
        0) [[ "$code" != 200 ]] || return 0
           SEEN="HTTP $code" ;;
        7) SEEN="no connection" ;;
        28) SEEN="no answer in $limit s" ;;
        *) SEEN="no complete answer (curl exit $CURL_RC)" ;;
    esac
    return 1
}

# healthy <url> [<regex>]: 0 on HTTP 200 with a body that matches, else SEEN.
healthy() {
    request "$AUDIO/health" 10 "$1" || return 1
    if [[ ! -s "$AUDIO/health" ]]; then
        SEEN="an empty answer"
    elif [[ -n "${2:-}" ]] && ! grep -Eq "$2" "$AUDIO/health"; then
        SEEN="HTTP 200, but not as this service answers"
    else
        return 0
    fi
    return 1
}

# speech <WAV file> <request JSON>: 0 when the answer is audio, else SEEN.
# No voice is named: Piper then uses the one it was started with (PIPER_VOICE).
speech() {
    request "$1" 120 -X POST http://localhost:5000/v1/audio/speech \
        -H "Content-Type: application/json" -d "$2" || return 1
    # piper-openai answers WAV for every format but pcm: RIFF....WAVE, a header of 44 bytes
    if [[ ! -s "$1" ]]; then
        SEEN="an empty answer"
    elif [[ "$(od -An -tx1 -N12 "$1" | tr -d ' \n')" != 52494646????????57415645 ]]; then
        SEEN="HTTP 200, but not WAV audio"
    elif (( $(wc -c < "$1") <= 44 )); then
        SEEN="a WAV file with no audio in it"
    else
        return 0
    fi
    return 1
}

# transcribe <WAV file> <body file>: 0 on HTTP 200 with a body, else SEEN.
transcribe() {
    request "$2" 600 -F "file=@$1" -F "model=whisper-1" \
        http://localhost:9099/v1/audio/transcriptions || return 1
    [[ -s "$2" ]] || { SEEN="an empty answer"; return 1; }
}

# ========== AUTOMATED CHECKS ==========
echo "Automated checks:"
echo ""

docker_ask || check_fail "$DOCKER_WHY"
compose_ask || check_fail "$COMPOSE_WHY"
need_tools curl python3 || check_fail "$TOOLS_WHY"

# 1. Whisper container running. It is a loadout member (#250), so the active loadout
# says whether it should be; when that is not known, one that runs is checked.
LOADOUT_RC=0
loadout_read_scope || LOADOUT_RC=$?
CHECK_WHISPER=0                               # send it requests
WHISPER_SKIPPED="Whisper is not running"      # else why not
if (( LOADOUT_RC == 2 )); then
    check_fail "Whisper not checked: a loadout switch is in progress, run this again"
    WHISPER_SKIPPED="a loadout switch is in progress"
elif (( LOADOUT_RC == 0 )) && ! loadout_expects whisper; then
    check_warn "Whisper not checked: not expected by the active loadout '$LOADOUT_PROFILE'"
    WHISPER_SKIPPED="Whisper is not part of the active loadout"
elif (( DOCKER_ANSWERS )) && container_running whisper; then
    check_pass "Whisper container running"
    CHECK_WHISPER=1
elif (( LOADOUT_RC == 1 && DOCKER_ANSWERS )); then
    check_warn "Whisper container not running, not checked: $LOADOUT_WHY"
elif (( LOADOUT_RC == 1 )); then
    check_warn "Whisper container not checked: cannot query docker, and $LOADOUT_WHY"
    WHISPER_SKIPPED="Whisper was not checked"
elif (( ! DOCKER_ANSWERS )); then
    check_fail "Whisper container not checked: cannot query docker (check: docker ps)"
    CHECK_WHISPER=1                           # its API can still say
elif container_exists whisper; then
    check_fail "Whisper container stopped, but the active loadout '$LOADOUT_PROFILE' includes it (check: docker logs whisper)"
else
    check_fail "Whisper container missing, but the active loadout '$LOADOUT_PROFILE' includes it (start it on the Tools page of the UI)"
fi

# 2. Piper (Wyoming) and its OpenAI-compatible HTTP adapter running
for c in piper piper-openai; do
    if (( ! DOCKER_ANSWERS )); then
        check_fail "$c container not checked: cannot query docker"
    elif container_running "$c"; then
        check_pass "$c container running"
    else
        check_fail "$c container not running"
    fi
done

# 3. Whisper API responding
WHISPER_UP=0
# without curl nothing can be asked: no "no response" for the round trip below
if (( CHECK_WHISPER )) && lacks_tool "Whisper API on :9099" curl; then
    CHECK_WHISPER=0
    WHISPER_SKIPPED=$NO_TOOL
fi
if (( CHECK_WHISPER )); then
    if healthy http://localhost:9099/health; then
        check_pass "Whisper API responding on :9099"
        WHISPER_UP=1
    else
        health=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' whisper 2>/dev/null) || health=""
        case "$health" in
            starting) SEEN="$SEEN (the container is still starting: run this again)" ;;
            unhealthy) SEEN="$SEEN (the container is unhealthy)" ;;
        esac
        check_fail "Whisper API not responding on :9099: $SEEN - check: docker logs whisper"
    fi
fi

# 4. Piper API responding (piper-openai /health is 200 only if Wyoming answers)
if lacks_tool "Piper API on :5000" curl; then
    :
elif healthy http://localhost:5000/health '"status": ?"ok"'; then
    check_pass "Piper API responding on :5000"
else
    check_fail "Piper API not responding on :5000: $SEEN (check: docker logs piper-openai)"
fi

# 5. Docker compose file valid
if (( ! COMPOSE_ANSWERS )); then
    check_fail "docker/compose.voice.yml not checked: docker compose does not answer"
elif docker compose -f docker/compose.voice.yml config > /dev/null 2>&1; then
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
STT_TIMED_OUT=0
if (( WHISPER_UP )); then
    echo ""
    echo "Testing Whisper transcription (the first request loads the model: up to 10 minutes)..."
    if lacks_tool "Whisper transcription" python3; then
        :
    elif python3 -c "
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
        if transcribe "$AUDIO/tone.wav" "$AUDIO/tone.json"; then
            check_pass "Whisper transcription API working"
        else
            (( CURL_RC != 28 )) || STT_TIMED_OUT=1
            check_fail "Whisper transcription failed: $SEEN (check: docker logs whisper)"
        fi
    else
        check_warn "Could not generate test audio"
    fi
fi

# 10. Test Piper TTS with a request
echo ""
echo "Testing Piper TTS (up to 2 minutes)..."
if lacks_tool "Piper TTS" curl; then
    :
elif speech "$AUDIO/tts.wav" '{"model":"piper","input":"Test"}'; then
    check_pass "Piper TTS API working"
else
    check_fail "Piper TTS request failed: $SEEN (check: docker logs piper-openai, docker logs piper)"
fi

# 11. Round trip: Piper speech -> Whisper text (uses the configured model)
echo ""
echo "Testing TTS -> STT round trip..."
if (( ! CHECK_WHISPER )); then
    check_warn "Round trip skipped ($WHISPER_SKIPPED)"
elif (( ! WHISPER_UP )); then
    check_fail "Round trip mismatch: no response (Whisper does not answer on :9099)"
elif (( STT_TIMED_OUT )); then
    check_warn "Round trip skipped (the first transcription did not answer in 600 s)"
else
    echo "Waiting for the speech (up to 2 minutes), then for its transcription (up to 10)..."
    if ! speech "$AUDIO/roundtrip.wav" \
            '{"model":"piper","input":"The quick brown fox jumps over the lazy dog.","response_format":"wav"}'; then
        check_fail "Round trip not run: Piper returned no speech: $SEEN (check: docker logs piper-openai)"
    else
        if ! transcribe "$AUDIO/roundtrip.wav" "$AUDIO/roundtrip.json"; then
            check_fail "Round trip mismatch: no response ($SEEN) - check: docker logs whisper"
        elif RT=$(cat "$AUDIO/roundtrip.json"); grep -qi "quick brown fox" <<< "$RT"; then
            check_pass "Round trip transcribed: $RT"
        else
            heard=$(_json_string text <<< "$RT")      # not the body itself: it may be a web page
            if [[ -n "$heard" ]]; then
                check_fail "Round trip mismatch: heard '${heard:0:120}'"
            else
                check_fail "Round trip mismatch: the answer has no transcript (check: docker logs whisper)"
            fi
        fi
        echo "    loaded whisper model(s): $(curl -s --max-time 10 http://localhost:9099/api/ps || echo "no answer")"
    fi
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
