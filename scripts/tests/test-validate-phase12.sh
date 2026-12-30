#!/usr/bin/env bash
# Test harness for the verdicts of scripts/validate-phase12.sh: speech that fails
# or is not audio fails the check; Whisper is checked when the active loadout has
# it, and fails when it is then missing or broken; a transcription that does not
# answer is announced beforehand and not asked a second time.
#
# The script runs as a copy in a throwaway repo with /data/ rewritten to a
# scratch directory, against stub `docker`, `curl`, `nvidia-smi` and `python3`
# first on PATH. A request that "hangs" returns curl's timeout status at once.
# Nothing touches Docker, the network or the GPUs.
#
# Usage: bash scripts/tests/test-validate-phase12.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)" || exit 1
[[ -n "$WORK" && -d "$WORK" ]] || { echo "mktemp -d gave no directory" >&2; exit 1; }
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; printf '%s\n' "${OUT:-}" | sed 's/^/       /' | head -30; fi
}
says()      { grep -qF -- "$1" <<<"$OUT"; }
lacks()     { ! grep -qF -- "$1" <<<"$OUT"; }
rc_is()     { [[ "$RC" -eq "$1" ]]; }
ready()     { rc_is 0 && says 'Phase 12 READY'; }
not_ready() { rc_is 1 && says 'Phase 12 has '; }
crosses()   { [[ "$(grep -c '✗' <<<"$OUT")" -eq "$1" ]]; }
calls()     { [[ "$(grep -c -- "$1" "$LOG")" -eq "$2" ]]; }   # <regex> <count>

# ── throwaway repo ────────────────────────────────────────────────────────────
REPO="$WORK/repo"
DATA="$WORK/data"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$WORK/home" "$WORK/tmp" \
    "$DATA/models/whisper/hub/models--Systran--faster-whisper-large-v3/snapshots" \
    "$DATA/models/piper" "$DATA/audio"
: > "$DATA/models/piper/voice.onnx"
sed "s#/data/#$DATA/#g" "$ROOT/scripts/validate-phase12.sh" > "$REPO/scripts/validate-phase12.sh"
cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
cp "$ROOT/docker/compose.voice.yml" "$REPO/docker/"
grep -q "$DATA/models/piper" "$REPO/scripts/validate-phase12.sh" || { echo "FAIL: /data/ was not rewritten"; exit 1; }

# ── stubs ─────────────────────────────────────────────────────────────────────
# Knobs:
#   STUB_RUNNING      running containers
#   STUB_STOPPED      containers that exist and do not run
#   STUB_DOCKER_DOWN  the daemon does not answer (compose still reads its files)
#   STUB_HEALTH       healthcheck state of whisper (default healthy)
#   STUB_METRICS      loadout-manager's /metrics; unset: it refuses the connection
#   STUB_PIPER_API, STUB_WHISPER_API   GET /health: ok (default), 503, refused, hang
#   STUB_SPEECH, STUB_SPEECH_2         1st and 2nd speech request: ok (default), 500,
#                     refused, hang, empty, json, html, header (a WAV with no audio)
#   STUB_STT, STUB_STT_2               the same for the transcriptions: ok, 500, hang,
#                     empty, other (another sentence), html
BIN="$WORK/bin"
LOG="$WORK/calls.log"
mkdir -p "$BIN"
cat > "$BIN/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
[[ "$1" != compose ]] || exit 0
[[ -z "${STUB_DOCKER_DOWN:-}" ]] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
case "$1" in
    ps) for n in ${STUB_RUNNING:-}; do echo "$n"; done ;;
    inspect)
        [[ " ${STUB_RUNNING:-} ${STUB_STOPPED:-} " == *" ${!#} "* ]] || exit 1
        [[ "$*" != *Health* ]] || echo "${STUB_HEALTH-healthy}" ;;
esac
exit 0
EOF
cat > "$BIN/curl" <<'EOF'
#!/usr/bin/env bash
url="" out="" format="" limit=none fail=0 rt=0
while [ $# -gt 0 ]; do
    case "$1" in
        -o) out=$2; shift ;;
        -w) format=$2; shift ;;
        -m|--max-time) limit=$2; shift ;;
        -d) [[ "$2" != *response_format* ]] || rt=1; shift ;;
        -H|-X|-F) shift ;;
        http*) url=$1 ;;
        --*) ;;
        -*f*) fail=1 ;;
    esac
    shift
done
echo "curl $limit $url" >> "$STUB_LOG"
nth() { grep -c "^curl [^ ]* $url\$" "$STUB_LOG"; }   # which request to this URL this is
kind=ok body="" status=200
case "$url" in
    */metrics)
        [[ -n "${STUB_METRICS:-}" ]] || exit 7
        body=$STUB_METRICS ;;
    *:5000/health) kind=${STUB_PIPER_API:-ok} body='{"status":"ok"}' ;;
    *:9099/health) kind=${STUB_WHISPER_API:-ok} body=OK ;;
    */api/ps) body='{"models":[]}' ;;
    */audio/speech)
        kind=${STUB_SPEECH:-ok}
        (( ! rt )) || kind=${STUB_SPEECH_2:-ok} ;;
    */audio/transcriptions)
        kind=${STUB_STT:-ok}
        (( $(nth) == 1 )) || kind=${STUB_STT_2:-ok}
        body='{"text":"The quick brown fox jumps over the lazy dog."}'
        cp "$STUB_OUTPUT" "$STUB_OUTPUT.at-stt-$(nth)" ;;   # what was said before this wait
    *) exit 7 ;;
esac
wav() { printf 'RIFF\044\0\0\0WAVEfmt \020\0\0\0\001\0\001\0\200\076\0\0\0\175\0\0\002\0\020\0data\0\0\0\0'; }
case "$kind" in
    refused) exit 7 ;;
    hang) exit 28 ;;
    500|503) status=$kind body='{"error":{"message":"SECRET-BODY"}}' ;;
    empty) body="" ;;
    other) body='{"text":"something else"}' ;;
    html) body='<html><body>SECRET-BODY</body></html>' ;;
    json) body='{"detail":"SECRET-BODY"}' ;;
esac
emit() {
    if [[ "$url" == */audio/speech && "$kind" == ok ]]; then wav; printf 'sound'
    elif [[ "$url" == */audio/speech && "$kind" == header ]]; then wav
    else printf '%s' "$body"; fi
}
rc=0
if (( fail && status >= 400 )); then rc=22
elif [[ -n "$out" ]]; then emit > "$out"
else emit; fi
[[ -z "$format" ]] || printf '%s' "$status"
exit "$rc"
EOF
cat > "$BIN/python3" <<'EOF'
#!/usr/bin/env bash
[[ -z "${STUB_PY_FAIL:-}" ]] || exit 1
exec /usr/bin/python3 "$@"
EOF
printf '#!/usr/bin/env bash\nexit 1\n' > "$BIN/nvidia-smi"
chmod +x "$BIN"/*

PIPER_UP="piper piper-openai"
ALL_UP="whisper $PIPER_UP"
metrics() { # metrics <profile> [service...]; metrics - : no loadout is active
    local profile=$1 s
    shift
    printf 'loadout_manager_up 1\nloadout_switching %s\n' "${SWITCHING:-0}"
    [[ "$profile" != - ]] || return 0
    printf 'loadout_active_profile_info{profile="%s"} 1\n' "$profile"
    for s in "$@"; do
        printf 'loadout_service_expected{profile="%s",service="%s"} 1\n' "$profile" "$s"
    done
}
WITH=$(metrics inference-4gpu vllm-4gpu vllm-embed whisper)
WITHOUT=$(metrics inference-pair-a vllm-pair-a vllm-embed)
IDLE=$(metrics idle)
NONE=$(metrics -)
SWITCH=$(SWITCHING=1 metrics inference-4gpu)

# run [VAR=value...]: by default everything is healthy. Sets OUT and RC.
run() {
    : > "$LOG"
    rm -f "$WORK/out".*
    (cd "$REPO" && env -i HOME="$WORK/home" PATH="$BIN:/usr/bin:/bin" TMPDIR="$WORK/tmp" \
        STUB_LOG="$LOG" STUB_OUTPUT="$WORK/out" LOADOUT_STATE_FILE="$WORK/none" \
        STUB_RUNNING="$ALL_UP" STUB_METRICS="$WITH" "$@" \
        timeout -k 2 30 bash scripts/validate-phase12.sh) > "$WORK/out" 2>&1 < /dev/null
    RC=$?
    OUT=$(cat "$WORK/out")
}

echo "healthy"
run
check "everything up: ready"                    ready
check "...speech"                               says '✓ Piper TTS API working'
check "...transcription"                        says '✓ Whisper transcription API working'
check "...round trip"                           says '✓ Round trip transcribed'
check "...no ✗"                                 crosses 0
check "speech has 2 minutes"                    calls '^curl 120 .*/audio/speech$' 2
check "a transcription has 10"                  calls '^curl 600 .*/audio/transcriptions$' 2

echo "speech output (V1)"
for kind in 500 empty hang refused json html header; do
    run STUB_SPEECH=$kind STUB_SPEECH_2=$kind
    check "speech $kind: not ready"             not_ready
    check "...the Piper test fails"             says '✗ Piper TTS request failed: '
    check "...and the round trip, on Piper"     says '✗ Round trip not run: Piper returned no speech'
    check "...Whisper is not blamed"            lacks 'Round trip mismatch'
    check "...no body is printed"               lacks 'SECRET-BODY'
done
run STUB_SPEECH=500;    check "it says the HTTP code"           says 'Piper TTS request failed: HTTP 500 (check: docker logs'
run STUB_SPEECH=hang;   check "...or how long it waited"        says 'no answer in 120 s'
run STUB_SPEECH=empty;  check "...or that nothing came"         says 'an empty answer'
run STUB_SPEECH=json;   check "...or that it is no audio"       says 'HTTP 200, but not WAV audio'
run STUB_SPEECH=header; check "...or a WAV without sound"       says 'a WAV file with no audio in it'
run STUB_SPEECH=500;    check "only the first request fails: not ready" not_ready
check "...one ✗"                                crosses 1
run STUB_SPEECH_2=500;  check "only the round trip's fails: not ready"  not_ready
check "...the Piper test passed"                says '✓ Piper TTS API working'
check "...one ✗"                                crosses 1
run STUB_METRICS="$WITHOUT" STUB_RUNNING="$PIPER_UP" STUB_SPEECH=500
check "a loadout without Whisper: speech still fails" not_ready
run STUB_PIPER_API=503
check "Piper /health 503: not ready, with the code" says '✗ Piper API not responding on :5000: HTTP 503'
run STUB_RUNNING=whisper STUB_PIPER_API=refused STUB_SPEECH=refused STUB_SPEECH_2=refused \
    DISABLED_SERVICES="piper piper-openai"
check "Piper cannot be switched off: DISABLED_SERVICES hides nothing" not_ready

echo "Whisper the loadout has (V4)"
run STUB_RUNNING="$PIPER_UP" STUB_WHISPER_API=refused
check "no container: not ready"                 not_ready
check "...missing, and in which loadout"        says "✗ Whisper container missing, but the active loadout 'inference-4gpu' includes it"
check "...one cause, one ✗"                     crosses 1
check "...nothing is sent to it"                calls ':9099/' 0
check "...the round trip says why"              says 'Round trip skipped (Whisper is not running)'
run STUB_RUNNING="$PIPER_UP" STUB_STOPPED=whisper
check "a stopped container: says stopped"       says "✗ Whisper container stopped, but the active loadout"
check "...and where to look"                    says 'check: docker logs whisper'
run STUB_WHISPER_API=refused
check "API refuses: not ready"                  not_ready
check "...says what was seen"                   says '✗ Whisper API not responding on :9099: no connection'
check "...the round trip fails too"             says '✗ Round trip mismatch: no response'
check "...and no transcription is sent"         calls '/audio/transcriptions' 0
run STUB_WHISPER_API=hang STUB_HEALTH=starting
check "a starting container: says so"           says 'no answer in 10 s (the container is still starting: run this again)'
run STUB_WHISPER_API=503 STUB_HEALTH=unhealthy
check "an unhealthy one: says so"               says 'HTTP 503 (the container is unhealthy)'
for kind in 500 empty hang; do
    run STUB_STT=$kind STUB_STT_2=$kind
    check "transcription $kind: not ready"      not_ready
    check "...the test fails"                   says '✗ Whisper transcription failed: '
    check "...no body is printed"               lacks 'SECRET-BODY'
done
run STUB_STT_2=other
check "another sentence: not ready"             says "✗ Round trip mismatch: heard 'something else'"
run STUB_STT_2=html
check "a web page: not ready, not printed"      says '✗ Round trip mismatch: the answer has no transcript'
check "...really not"                           lacks 'SECRET-BODY'
run STUB_STT_2=500
check "the round trip says what was seen"       says '✗ Round trip mismatch: no response (HTTP 500)'
run STUB_PY_FAIL=1
check "no test audio: a warning"                says '⊘ Could not generate test audio'
check "...the round trip still runs"            ready

echo "Whisper the loadout does not have"
for which in "$WITHOUT" "$IDLE"; do
    run STUB_METRICS="$which" STUB_RUNNING="$PIPER_UP" STUB_WHISPER_API=refused
    check "not in the loadout: ready"           ready
    check "...skipped, and says so"             says "⊘ Whisper not checked: not expected by the active loadout '"
    check "...the round trip too"               says 'Round trip skipped (Whisper is not part of the active loadout)'
    check "...nothing is sent to it"            calls ':9099/' 0
    check "...no fixed loadout names"           lacks 'huihui'
done

echo "no answer to which loadout"
run STUB_METRICS="$NONE" STUB_RUNNING="$PIPER_UP" STUB_WHISPER_API=refused
check "no loadout active, no whisper: ready"    ready
check "...says why"                             says '⊘ Whisper container not running, not checked: no loadout is active'
check "...nothing is sent to it"                calls ':9099/' 0
run STUB_METRICS="" STUB_RUNNING="$PIPER_UP" STUB_WHISPER_API=refused
check "manager down, no whisper: ready"         ready
check "...says it cannot tell"                  says 'Whisper container not running, not checked: the Loadout Manager did not answer'
run STUB_METRICS=""
check "manager down, whisper healthy: tested"   says '✓ Round trip transcribed'
check "...ready"                                ready
run STUB_METRICS="" STUB_WHISPER_API=refused
check "manager down, whisper broken: not ready" not_ready
run STUB_METRICS="$NONE" STUB_STT=500
check "no loadout, a whisper that runs broken: not ready" not_ready
run STUB_METRICS="$SWITCH"
check "a switch: not ready"                     not_ready
check "...says to run again"                    says '✗ Whisper not checked: a loadout switch is in progress, run this again'
check "...nothing is sent to Whisper"           calls ':9099/' 0
check "...Piper is still tested"                says '✓ Piper TTS API working'

echo "docker does not answer"
run STUB_DOCKER_DOWN=1
check "Whisper in the loadout: cannot say"      says '✗ Whisper container not checked: cannot query docker'
check "...not: missing"                         lacks 'Whisper container missing'
check "...its API is still tested"              says '✓ Whisper API responding'
run STUB_DOCKER_DOWN=1 STUB_METRICS=""
check "loadout unknown too: says both"          says 'Whisper container not checked: cannot query docker, and the Loadout Manager did not answer'
check "...not: not running"                     lacks 'Whisper container not running'

echo "waiting (V12)"
run STUB_STT=hang
check "a hung transcription: not ready"         not_ready
check "...it was announced before the wait"     grep -q 'up to 10 minutes' "$WORK/out.at-stt-1"
check "...no second one is sent"                calls '/audio/transcriptions' 1
check "...and it says so"                       says '⊘ Round trip skipped (the first transcription did not answer in 600 s)'
run STUB_STT_2=hang
check "only the second hangs: not ready"        not_ready
check "...announced too"                        bash -c 'tail -3 "$1" | grep -q "up to 10"' _ "$WORK/out.at-stt-2"
run STUB_STT=500
check "a first that fails quickly: the second is sent" calls '/audio/transcriptions' 2
run STUB_WHISPER_API=hang STUB_PIPER_API=hang STUB_SPEECH=hang STUB_SPEECH_2=hang
check "everything hung: no transcription wait"  calls '/audio/transcriptions' 0
check "...one speech wait"                      calls '/audio/speech' 1

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
