#!/usr/bin/env bash
# Test harness for validate-phase04/05/06/09/10.sh: pass and fail paths, exit
# codes, missing dependencies, arguments. test-validate-scripts.sh already covers
# "every check fails" for 04-06 (#278); nothing covered a passing run or 10.
#
# The scripts run in a throwaway repo against stub `docker` and `curl`; /data is
# rewritten to a scratch directory. jq is the real one (validate-phase06/10
# parse with it). Nothing touches Docker or the network.
#
# `known_gap` asserts the behaviour a script should have and does not yet: it
# passes while the assertion fails, and fails once the gap is fixed.
#
# Usage: bash scripts/tests/test-validate-phases.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; sed 's/^/       /' <<<"${OUT:-}" | tail -12; fi
}
known_gap() { # known_gap <description> <command...>
    local desc=$1
    shift
    if "$@"; then fail "known gap now passes, make it a check: $desc"; else pass "known gap: $desc"; fi
}
says()      { grep -qF -- "$1" <<<"$OUT"; }
lacks()     { ! grep -qF -- "$1" <<<"$OUT"; }
rc_is()     { [[ "$RC" -eq "$1" ]]; }
rc_fails()  { [[ "$RC" -ne 0 ]]; }
log_has()   { grep -Eq -- "$1" "$LOG"; }
log_lacks() { ! grep -Eq -- "$1" "$LOG"; }
crosses()   { [[ "$(grep -c '✗' <<<"$OUT")" -eq "$1" ]]; }

# ── throwaway repo ────────────────────────────────────────────────────────────
REPO="$WORK/repo"
DATA="$WORK/data"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/configs/searxng" "$WORK/elsewhere" \
    "$REPO/configs/prometheus" "$REPO/configs/grafana/provisioning/datasources" \
    "$REPO/loadout-manager" "$REPO/configs/postgres"
for n in 04 05 06 09 10; do
    sed "s#/data/#$DATA/#g" "$ROOT/scripts/validate-phase$n.sh" > "$REPO/scripts/validate-phase$n.sh"
done
cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
cp "$ROOT/docker/compose.monitoring.yml" "$REPO/docker/"
cp "$ROOT/configs/prometheus/prometheus.yml" "$ROOT/configs/prometheus/alerts.yml" "$REPO/configs/prometheus/"
cp "$ROOT/configs/grafana/provisioning/datasources/prometheus.yml" "$REPO/configs/grafana/provisioning/datasources/"

for f in configs/postgres/init.sql scripts/sync-checkpoints.sh scripts/setup-qdrant.py scripts/ingest-documents.py; do
    : > "$REPO/$f"
done

# ── what a healthy workstation answers ────────────────────────────────────────
WWW="$WORK/www"
mkdir -p "$WWW"
# every profile the repo ships
awk '/^  [a-z0-9-]+:[[:space:]]*$/ { sub(":.*", ""); print $1 }' "$ROOT/loadout-manager/profiles.yaml" \
    | jq -R . | jq -s 'map({(.): {}}) | add' > "$WWW/loadouts.pristine"
# the page a built UI serves, and the one main.py serves when it was not built
cp "$ROOT/ui/index.html" "$WWW/ui.pristine"
awk '/def ui_fallback/ { f = 1; next } f && /<\/html>"""/ { print "</html>"; exit } f' \
    "$ROOT/loadout-manager/main.py" | sed 's/^ *return """//' > "$WWW/ui.fallback"

healthy() { # restore every answer and file to the healthy state
    cp "$WWW/loadouts.pristine" "$WWW/loadouts"
    cp "$WWW/ui.pristine" "$WWW/ui"
    echo '{"gpus":[{"index":0}]}' > "$WWW/status"
    echo '{"data":[{"id":"nomic-embed-text"}]}' > "$WWW/embed"
    echo '{"data":{"activeTargets":[{"labels":{"job":"node"},"health":"up"}],"droppedTargets":[]}}' > "$WWW/targets"
    cp "$ROOT/loadout-manager/profiles.yaml" "$REPO/loadout-manager/"
    echo '{"data":{"groups":[{"rules":[{},{}]},{"rules":[{}]}]}}' > "$WWW/rules"
    # loadout-manager's /metrics with no active loadout
    echo 'loadout_switching 0' > "$WWW/metrics"
    rm -f "$WWW/targets.later"
    # validate-phase09 asks for its state and health (test-validate-phase09.sh)
    echo 'running healthy' > "$WWW/inspect.langfuse"
    printf '%s\n' '"Env": ["WEBUI_SECRET_KEY=not-a-real-secret",' '"ENABLE_SIGNUP=false"],' > "$WWW/inspect.open-webui"
    echo 0 > "$WWW/gpus.comfyui"
    rm -rf "$REPO/configs/searxng/settings.yml"
    echo 'secret_key: "not-a-real-secret"' > "$REPO/configs/searxng/settings.yml"
    mkdir -p "$DATA/models/comfyui/upscale_models" "$DATA/models/comfyui/checkpoints"
    : > "$DATA/models/comfyui/upscale_models/4x.pth"
    : > "$DATA/models/comfyui/checkpoints/sdxl.safetensors"
    mkdir -p "$DATA/minio" "$DATA/documents/research" "$DATA/documents/code" "$DATA/documents/security"
}

# ── stubs ─────────────────────────────────────────────────────────────────────
STUB="$WORK/bin"
LOG="$WORK/calls.log"
mkdir -p "$STUB"
# docker: STUB_PS = running containers (prometheus when unset); `compose config` indents services by two
# spaces, as compose prints it.
cat > "$STUB/docker" <<'STUBEOF'
#!/usr/bin/env bash
echo "docker $*" >> "$LOG"
case "$1" in
  ps) for n in ${STUB_PS-prometheus}; do echo "$n"; done ;;
  inspect)
    if [[ "${!#}" != comfyui ]]; then cat "$WWW/inspect.${!#}" 2>/dev/null || exit 1; exit 0; fi
    # gpus.comfyui holds the reserved device IDs, one per line
    if [[ "${2:-}" == --format ]]; then
      [[ "$3" == '{{range .HostConfig.DeviceRequests}}{{range .DeviceIDs}}{{println .}}{{end}}{{end}}' ]] || exit 1
      cat "$WWW/gpus.comfyui"; echo
    else
      # the whole document, with the other "0" strings a real one can hold
      ids=$(sed 's/.*/"&"/' "$WWW/gpus.comfyui" | paste -sd,)
      printf '%s\n' '[{"State": {"ExitCode": 0},' ' "Config": {"User": "0"},' \
        ' "HostConfig": {"PortBindings": {"8188/tcp": [{"HostPort": "0"}]},' \
        "  \"DeviceRequests\": [{\"Count\": 0, \"DeviceIDs\": [$ids]}]}}]"
    fi ;;
  exec) echo "${STUB_EXEC_OUT:-}"; exit "${STUB_EXEC_RC:-0}" ;;
  compose)
    [[ -z "${STUB_COMPOSE_RC:-}" || "${2:-}" == version ]] || exit "$STUB_COMPOSE_RC"
    [[ " $* " == *" config"* ]] || exit 0
    services="prometheus alertmanager grafana dcgm-exporter node-exporter cadvisor"
    [[ " $* " == *compose.storage.yml* ]] && services="minio qdrant postgres langfuse"
    services=${STUB_SERVICES-$services}
    if [[ " $* " == *" --services "* ]]; then
      printf '%s\n' $services
    else
      echo "name: monitoring"; echo "services:"
      for s in $services; do printf '  %s:\n    image: stub\n' "$s"; done
    fi ;;
esac
exit 0
STUBEOF
# curl: answers by URL. STUB_DOWN = "port ..." refuses those ports.
cat > "$STUB/curl" <<'STUBEOF'
#!/usr/bin/env bash
# Qdrant has no /health: it answers 404 there.
url=""
for a in "$@"; do [[ "$a" == http* ]] && url=$a; done
echo "curl $url" >> "$LOG"
port=${url#*://*:}; port=${port%%/*}
[[ " ${STUB_DOWN:-} " == *" $port "* ]] && exit 7
# STUB_SLOW_CADVISOR=n: cAdvisor refuses its first n probes
if [[ -n "${STUB_SLOW_CADVISOR:-}" && "$port" == 8989 ]]; then
  (( $(grep -c ':8989/' "$LOG") > STUB_SLOW_CADVISOR )) || exit 7
fi
# STUB_LOADOUTS_503: /loadouts alone answers 503, as with an unreadable profiles.yaml
if [[ -n "${STUB_LOADOUTS_503:-}" && "$url" == *:8800/loadouts ]]; then
  [[ "$*" != *'%{http_code}'* ]] || { printf '{"detail":{"message":"Cannot read profiles.yaml; see the loadout-manager log"}}\n503'; exit 0; }
  exit 22
fi
# STUB_KEY: the manager wants this key on /status, /loadouts and its page (appliance
# mode). The key is read as curl reads it, from the config on stdin (-K -).
if [[ -n "${STUB_KEY:-}" ]]; then
  echo "$*" >> "$LOG.argv"
  case "$url" in
    *:8800/status|*:8800/loadouts|*:8800/)
      config=""
      [[ " $* " != *" -K - "* ]] || config=$(cat)
      if [[ "$config" != "header = \"Authorization: Bearer $STUB_KEY\"" ]]; then
        # asked for the body too: a 503 of the access check is known by its text
        [[ "$*" != *'-w \n%{http_code}'* ]] || { printf '{"detail":{"message":"%s"}}\n%s' \
          "${STUB_REFUSAL_TEXT:-API keys cannot be checked right now: the key file cannot be read.}" "${STUB_REFUSAL:-401}"; exit 0; }
        [[ "$*" != *'%{http_code}'* ]] || { printf '%s' "${STUB_REFUSAL:-401}"; exit 0; }
        exit 22
      fi
      [[ "$*" != *'%{http_code}'* ]] || { printf 200; exit 0; } ;;
  esac
fi
case "$url" in
  *:6333/health) exit 22 ;;
  *:6333/healthz) [[ "${STUB_QDRANT_HEALTH_RC:-0}" == 0 ]] || exit "$STUB_QDRANT_HEALTH_RC"; echo "healthz check passed" ;;
  *:8800/metrics)  cat "$WWW/metrics" ;;
  *:8800/loadouts) cat "$WWW/loadouts" ;;
  *:8800/status)   cat "$WWW/status" ;;
  *:8800/)         cat "$WWW/ui" ;;
  *:8003/v1/models)  cat "$WWW/embed" ;;
  # targets.later, when there, is what Prometheus says after its next scrape
  *:9091/api/v1/targets)
    cat "$WWW/targets"
    [[ ! -f "$WWW/targets.later" ]] || cp "$WWW/targets.later" "$WWW/targets" ;;
  *:9091/api/v1/rules)   cat "$WWW/rules" ;;
  # what the other services of a healthy workstation send
  *:8800/health) echo '{"status":"ok","gpus":[]}' ;;
  *:3000/api/config) echo '{"status":true,"name":"Open WebUI"}' ;;
  *'/search?'*) echo '{"query": "test", "results": [{"url": "https://example.org"}], "unresponsive_engines": []}' ;;
  *:8002/v1/models) echo '{"object":"list","data":[{"id":"qwen3.8-27b"}]}' ;;
  *:6333/collections) echo '{"result":{"collections":[]},"status":"ok"}' ;;
  *:3002/api/public/health) echo '{"status":"OK","version":"2"}' ;;
  *:3001/api/health) printf '{\n  "database": "ok"\n}\n' ;;
  *:9091/metrics|*:9100/metrics) echo '# TYPE up gauge' ;;
  # STUB_DCGM_EMPTY=n: the exporter has nothing for its first n answers
  *:9400/metrics)
    (( $(grep -c ':9400/metrics' "$LOG") <= ${STUB_DCGM_EMPTY:-0} )) || echo '# TYPE up gauge' ;;
  *) echo '<html>page</html>' ;;
esac
[[ "$*" != *'-w \n%{http_code}'* ]] || printf '\n200'
exit 0
STUBEOF
# the host need not have the PostgreSQL client: using it fails here
printf '#!/usr/bin/env bash\necho "pg_isready $*" >> "$LOG"\nexit 127\n' > "$STUB/pg_isready"
# the waits count their sleeps, so they still end
printf '#!/usr/bin/env bash\necho "sleep $*" >> "$LOG"\n' > "$STUB/sleep"
chmod +x "$STUB"/*
export LOG WWW
unset WORKSTATION_HOST

run() { # run <nn> [VAR=value ...]: sets OUT and RC; runs from the repo root
    local n=$1
    shift
    : > "$LOG"
    OUT=$(cd "${RUN_DIR:-$REPO}" && env PATH="$STUB:$PATH" "$@" timeout 60 bash "$REPO/scripts/validate-phase$n.sh" ${ARGS:-} 2>&1 </dev/null)
    RC=$?
    OUT=$(sed 's/\x1b\[[0-9;]*m//g' <<<"$OUT")
}

# A PATH with the given stubs and the plain tools only, to leave one dependency out.
min_path() { # min_path <name> <command...>: prints the directory
    local dir="$WORK/min-$1" c
    shift
    mkdir -p "$dir"
    for c in bash env timeout dirname printenv cat ls grep sed awk tr head sleep cut paste "$@"; do
        if [[ -x "$STUB/$c" ]]; then ln -sf "$STUB/$c" "$dir/$c"; else ln -sf "$(command -v "$c")" "$dir/$c"; fi
    done
    echo "$dir"
}
NO_DOCKER=$(min_path docker curl jq)
NO_CURL=$(min_path curl docker jq)
NO_JQ=$(min_path jq docker curl)
run_without() { # run_without <path-dir> <nn> [VAR=value ...]
    local dir=$1 n=$2
    shift 2
    OUT=$(cd "$REPO" && env PATH="$dir" "$@" "$dir/timeout" 60 "$dir/bash" "scripts/validate-phase$n.sh" 2>&1 </dev/null)
    RC=$?
    OUT=$(sed 's/\x1b\[[0-9;]*m//g' <<<"$OUT")
}

# ── all five ──────────────────────────────────────────────────────────────────
echo "invocation"
healthy
for n in 04 05 06 09 10; do
    OUT=$(sh "$REPO/scripts/validate-phase$n.sh" 2>&1); RC=$?
    if [[ -n "$(sh -c 'echo "${BASH_VERSION:-}"')" ]]; then
        echo "  skip phase$n under sh: sh is bash here"
    else
        check "phase$n: run with sh, it asks for bash" says 'needs bash'
        check "phase$n: ...and exits 1"                rc_is 1
    fi
done

# ── phase 04 ──────────────────────────────────────────────────────────────────
echo "validate-phase04.sh"
UP04="comfyui rembg"
healthy; run 04 STUB_PS="$UP04"
check "healthy: exits 0"                                  rc_is 0
check "healthy: says READY"                               says 'Phase 04 READY'
check "healthy: 8 checks, 4 manual"                       says 'Result: 8 passed, 0 failed, 4 manual checks'
ARGS="--no-such-option extra" run 04 STUB_PS="$UP04"
check "an unknown argument: exit 2, nothing checked"      eval 'rc_is 2 && says "unknown argument" && lacks "Result:" && [[ ! -s "$LOG" ]]'
RUN_DIR="$WORK/elsewhere" run 04 STUB_PS="$UP04"
check "runs from any directory"                           rc_is 0
healthy; run 04 STUB_PS=rembg
check "ComfyUI stopped: still exits 0"                    rc_is 0
check "ComfyUI stopped: says how to check it"             says 'ComfyUI is not running (activate the image-studio loadout'
check "ComfyUI stopped: its API is not asked"             log_lacks 'curl .*:8188'
check "ComfyUI stopped: nothing is exec'd in it"          log_lacks 'docker exec'
run 04 STUB_PS=comfyui
check "rembg not running: that check fails"               says '✗ Rembg container running'
check "rembg not running: exit status is the count"       rc_is 1
run 04 STUB_PS="$UP04" STUB_DOWN=8190
check "rembg API down: that check fails"                  says '✗ Rembg API responding'
check "rembg API down: exits 1"                           rc_is 1
run 04 STUB_PS="$UP04" STUB_EXEC_RC=1
check "ComfyUI Manager missing: fails"                    says '✗ ComfyUI Manager installed'
run 04 STUB_PS="$UP04 invokeai"
check "InvokeAI running: fails"                           says '✗ InvokeAI NOT running'
for gpus in 1 '0 1' ''; do
    printf '%s\n' $gpus > "$WWW/gpus.comfyui"
    run 04 STUB_PS="$UP04"
    check "ComfyUI on GPUs '$gpus', other \"0\"s around: fails" says '✗ ComfyUI assigned to GPU0'
    check "...and only that"                              rc_is 1
done
healthy; rm "$DATA"/models/comfyui/*/*
run 04 STUB_PS="$UP04"
check "no upscale model and no checkpoint: two failures"  rc_is 2
check "...and NOT READY"                                  says 'Phase 04 NOT READY'
healthy; run_without "$NO_DOCKER" 04 STUB_PS="$UP04"
check "no docker: fails, still prints the summary"        says 'Result:'
check "no docker: exit status is not 0"                   rc_fails
run_without "$NO_CURL" 04 STUB_PS="$UP04"
check "no curl: both API checks and the reason"           rc_is 3

# ── phase 05 ──────────────────────────────────────────────────────────────────
echo "validate-phase05.sh"
UP05="open-webui searxng comfyui"
healthy; run 05 STUB_PS="$UP05" WORKSTATION_HOST=ws.example.test
check "healthy: exits 0"                                  rc_is 0
check "healthy: 10 checks, 6 manual"                      says 'Result: 10 passed, 0 failed, 6 manual checks'
check "healthy: the manual check names WORKSTATION_HOST"  says 'http://ws.example.test:3000'
check "healthy: the secret key is not printed"            lacks 'not-a-real-secret'
check "healthy: the /image check is listed"               says '/image command produces output via ComfyUI'
ARGS="--no-such-option" run 05 STUB_PS="$UP05"
check "an unknown argument: exit 2, nothing checked"      eval 'rc_is 2 && says "unknown argument" && lacks "Result:" && [[ ! -s "$LOG" ]]'
healthy; run 05 STUB_PS="open-webui searxng"
check "ComfyUI stopped: still exits 0"                    rc_is 0
check "ComfyUI stopped: skipped, not passed or failed"    says 'Result: 9 passed, 0 failed, 6 manual checks'
check "ComfyUI stopped: says how to check it"             says 'SKIP ComfyUI checks: ComfyUI is not running (activate the image-studio loadout'
check "ComfyUI stopped: its API is not asked"             log_lacks 'curl .*:8188'
check "ComfyUI stopped: no reachability verdict"          lacks 'ComfyUI reachable'
check "ComfyUI stopped: no /image check"                  lacks '/image command'
run 05 STUB_PS=""
check "containers stopped: two failures"                  rc_is 2
for p in 3000:'Open WebUI HTTP' 8080:'SearXNG API' 8002:'vllm-4gpu reachable' 8188:'ComfyUI reachable'; do
    run 05 STUB_PS="$UP05" STUB_DOWN="${p%%:*}"
    check "port ${p%%:*} down: '${p#*:}' fails"           says "✗ ${p#*:}"
    check "port ${p%%:*} down: only that one"             rc_is 1
done
echo '{"data":[{"id":"other-model"}]}' > "$WWW/embed"
run 05 STUB_PS="$UP05"
check "embed model not served: fails"                     says '✗ vllm-embed has nomic-embed-text'
healthy; printf '%s\n' '"WEBUI_SECRET_KEY=change-this-please",' '"ENABLE_SIGNUP=true"' > "$WWW/inspect.open-webui"
run 05 STUB_PS="$UP05"
check "default WEBUI_SECRET_KEY: fails"                   says '✗ WEBUI_SECRET_KEY not default'
check "signup enabled: fails"                             says '✗ ENABLE_SIGNUP=false set'
printf '%s\n' '"WEBUI_SECRET_KEY=",' '"ENABLE_SIGNUP=false"' > "$WWW/inspect.open-webui"
run 05 STUB_PS="$UP05"
check "an empty WEBUI_SECRET_KEY: fails"                  says '✗ WEBUI_SECRET_KEY not default'
check "...and only that"                                  rc_is 1
for placeholder in change-this-to-a-random-32-char-string @SEARXNG_SECRET_KEY@; do
    healthy; echo "secret_key: \"$placeholder\"" > "$REPO/configs/searxng/settings.yml"
    run 05 STUB_PS="$UP05"
    check "SearXNG placeholder $placeholder: fails"       says '✗ SearXNG secret_key not placeholder'
done
healthy; rm "$REPO/configs/searxng/settings.yml"
run 05 STUB_PS="$UP05"
check "no SearXNG settings.yml: fails"                    says '✗ SearXNG secret_key not placeholder'
healthy; rm "$REPO/configs/searxng/settings.yml"; mkdir "$REPO/configs/searxng/settings.yml"
run 05 STUB_PS="$UP05"
check "settings.yml is a directory: fails"                says '✗ SearXNG secret_key not placeholder'
healthy; : > "$REPO/configs/searxng/settings.yml"
run 05 STUB_PS="$UP05"
check "settings.yml is empty: fails"                      says '✗ SearXNG secret_key not placeholder'
if (( EUID != 0 )); then
    healthy; chmod 000 "$REPO/configs/searxng/settings.yml"
    run 05 STUB_PS="$UP05"
    check "settings.yml not readable: fails"              says '✗ SearXNG secret_key not placeholder'
    chmod 644 "$REPO/configs/searxng/settings.yml"
fi
healthy; echo 'secret_key: "change-this-to-a-random-32-char-string"' > "$REPO/configs/searxng/settings.yml"
RUN_DIR="$WORK/elsewhere" run 05 STUB_PS="$UP05"
check "placeholder is found from any directory"           says '✗ SearXNG secret_key not placeholder'
healthy; RUN_DIR="$WORK/elsewhere" run 05 STUB_PS="$UP05"
check "healthy from another directory: exits 0"           rc_is 0
healthy; run_without "$NO_DOCKER" 05 STUB_PS="$UP05"
check "no docker: the four docker checks and the reason"    rc_is 5
run_without "$NO_CURL" 05 STUB_PS="$UP05"
check "no curl: the five HTTP checks and the reason"      rc_is 6

metrics() { # metrics <loadout or ""> [service...]: /metrics, as the manager writes it
    local p=$1 s
    shift
    echo 'loadout_switching 0'
    [[ -z "$p" ]] || echo "loadout_active_profile_info{profile=\"$p\"} 1"
    for s in "$@"; do echo "loadout_service_expected{profile=\"$p\",service=\"$s\"} 1"; done
}
healthy; metrics inference-4gpu vllm-4gpu vllm-embed > "$WWW/metrics"
run 05 STUB_PS="$UP05"
check "default loadout: 10 checks, 6 manual"              says 'Result: 10 passed, 0 failed, 6 manual checks'
run 05 STUB_PS="$UP05" STUB_DOWN="8002 8003"
check "default loadout, backends down: two failures"      rc_is 2
metrics inference-pair-a vllm-pair-a vllm-embed > "$WWW/metrics"
echo healthy > "$WWW/inspect.vllm-pair-a"
run 05 STUB_PS="$UP05 vllm-pair-a" STUB_DOWN=8002
check "a loadout without vllm-4gpu: exits 0"              rc_is 0
check "...says so"                                        says "SKIP vllm-4gpu check: not expected by the active loadout 'inference-pair-a'"
check "...its API is not asked"                           log_lacks 'curl .*:8002'
check "...no qwen manual checks"                          lacks 'qwen3.8-27b'
check "...its own vllm service is healthy"                says '✓ vllm-pair-a container healthy (state: healthy)'
check "...vllm-embed is not reported twice"               lacks 'vllm-embed container healthy'
for state in starting unhealthy; do
    echo "$state" > "$WWW/inspect.vllm-pair-a"
    run 05 STUB_PS="$UP05 vllm-pair-a"
    check "pair A $state: fails"                          says "✗ vllm-pair-a container healthy (state: $state)"
    check "...only that"                                  rc_is 1
done
run 05 STUB_PS="$UP05"
check "pair A stopped: fails"                             says '✗ vllm-pair-a container healthy (state: stopped)'
rm "$WWW/inspect.vllm-pair-a"
run 05 STUB_PS="$UP05"
check "pair A missing: fails"                             says '✗ vllm-pair-a container healthy (state: missing)'
metrics my-custom vllm-custom vllm-embed > "$WWW/metrics"
run 05 STUB_PS="$UP05"
check "a custom loadout's vllm service down: fails"       says '✗ vllm-custom container healthy (state: missing)'
check "...only that"                                      rc_is 1
metrics my-custom vllm-4gpu > "$WWW/metrics"
run 05 STUB_PS="$UP05" STUB_DOWN="8002 8003"
check "a custom loadout with vllm-4gpu down: fails"       says '✗ vllm-4gpu reachable'
check "...vllm-embed is not in it"                        says "SKIP vllm-embed check: not expected by the active loadout 'my-custom'"
check "...only that"                                      rc_is 1
metrics idle > "$WWW/metrics"
run 05 STUB_PS="$UP05" STUB_DOWN="8002 8003"
check "idle: backends skipped, exits 0"                   rc_is 0
check "...and said to have no vllm service"               says "the active loadout 'idle' has no vllm service"
for name in "" gone-loadout; do
    metrics "$name" > "$WWW/metrics"
    run 05 STUB_PS="$UP05" STUB_DOWN="8002 8003"
    check "loadout '$name', backends down: two failures"  rc_is 2
    check "...says the default is checked"                says 'checking the default backends'
done
run 05 STUB_PS="$UP05" STUB_DOWN="8800 8002"
check "manager not answering: vllm-4gpu still checked"    says '✗ vllm-4gpu reachable'
check "...and says why"                                   says 'the Loadout Manager did not answer: checking the default backends'
echo 'loadout_switching 1' > "$WWW/metrics"
run 05 STUB_PS="$UP05"
check "switch in progress: fails"                         says '✗ vLLM backends not checked: a loadout switch is in progress, run this again'
check "...only that"                                      rc_is 1
check "...no backend asked"                               log_lacks 'curl .*:800[23]'
run 05 STUB_PS="open-webui searxng"
check "switch in progress, ComfyUI stopped: one failure"  rc_is 1
check "...says why it is skipped"                         says 'SKIP ComfyUI checks: not running, and a loadout switch is in progress'

metrics image-studio comfyui > "$WWW/metrics"
run 05 STUB_PS="open-webui searxng"
check "ComfyUI expected but stopped: fails"               says "✗ ComfyUI container running (the active loadout 'image-studio' has it)"
check "...only that"                                      rc_is 1
check "...not skipped as well"                            lacks 'SKIP ComfyUI'
check "...no /image check"                                lacks '/image command'
run 05 STUB_PS="$UP05"
check "ComfyUI expected and running: checked"             says '✓ ComfyUI reachable at :8188'
check "...exits 0"                                        rc_is 0
metrics inference-4gpu vllm-4gpu vllm-embed > "$WWW/metrics"
run 05 STUB_PS="open-webui searxng"
check "ComfyUI not expected and stopped: exits 0"         rc_is 0
check "...says why it is skipped"                         says "SKIP ComfyUI checks: not expected by the active loadout 'inference-4gpu' and not running"
run 05 STUB_PS="$UP05" STUB_DOWN=8188
check "ComfyUI not expected but running: still checked"   says '✗ ComfyUI reachable at :8188'
check "...only that"                                      rc_is 1
metrics "" > "$WWW/metrics"
run 05 STUB_PS="open-webui searxng" STUB_DOWN=8800
check "manager not answering, ComfyUI stopped: skipped"   says 'SKIP ComfyUI checks: ComfyUI is not running (activate'
check "...exits 0"                                        rc_is 0

# ── phase 06 ──────────────────────────────────────────────────────────────────
echo "validate-phase06.sh"
UP06="loadout-manager"
healthy; run 06 STUB_PS="$UP06"
check "healthy, with the repo's profiles and UI: exits 0" rc_is 0
check "healthy: 9 checks"                                says 'Result: 9 passed, 0 failed'
check "healthy: says READY"                               says 'Phase 06 READY'
ARGS="--no-such-option" run 06 STUB_PS="$UP06"
check "an unknown argument: exit 2, nothing checked"      eval 'rc_is 2 && says "unknown argument" && lacks "Result:" && [[ ! -s "$LOG" ]]'
jq '. + {"my-custom": {}}' "$WWW/loadouts.pristine" > "$WWW/loadouts"
run 06 STUB_PS="$UP06"
check "a custom profile on top: still passes"             rc_is 0
echo '{"inference-4gpu":{},"training-lora-text":{}}' > "$WWW/loadouts"
run 06 STUB_PS="$UP06"
check "most profiles missing: fails"                      says '✗ Every profile in profiles.yaml is listed'
check "...and only that"                                  rc_is 1
jq 'del(.idle)' "$WWW/loadouts.pristine" > "$WWW/loadouts"
run 06 STUB_PS="$UP06"
check "one shipped profile missing: fails"                says '✗ Every profile in profiles.yaml is listed'
check "one shipped profile missing: named"                says 'missing from GET /loadouts: idle'
check "...with nothing extra to list"                     lacks 'listed but not in profiles.yaml'
jq 'del(.idle) | del(."image-studio") + {"my-custom": {}}' "$WWW/loadouts.pristine" > "$WWW/loadouts"
run 06 STUB_PS="$UP06"
check "two missing: both named"                           says 'missing from GET /loadouts: image-studio idle'
check "...and the one not in the checkout"                says 'listed but not in profiles.yaml (custom, or another checkout): my-custom'
run 06 STUB_PS="$UP06" STUB_DOWN=8800
check "API down: says the list could not be read"         says 'could not be read from GET /loadouts'
healthy; printf '\n  new-in-checkout:  # not served\n    services: []\n' >> "$REPO/loadout-manager/profiles.yaml"
RUN_DIR="$WORK/elsewhere" run 06 STUB_PS="$UP06"
check "a profile the checkout adds, from elsewhere: fails" says '✗ Every profile in profiles.yaml is listed'
healthy; RUN_DIR="$WORK/elsewhere" run 06 STUB_PS="$UP06"
check "healthy from another directory: exits 0"           rc_is 0
rm "$REPO/loadout-manager/profiles.yaml"
run 06 STUB_PS="$UP06"
check "no profiles.yaml: fails"                           says '✗ Every profile in profiles.yaml is listed'
healthy
jq 'del(."inference-4gpu")' "$WWW/loadouts.pristine" > "$WWW/loadouts"
run 06 STUB_PS="$UP06"
check "inference-4gpu missing: fails"                     says '✗ inference-4gpu profile exists'
healthy; cp "$WWW/ui.fallback" "$WWW/ui"
run 06 STUB_PS="$UP06"
check "the fallback page is the one main.py serves"       grep -q 'React UI not built yet' "$WWW/ui"
check "UI not built: 'Web UI loads' fails"                says '✗ Web UI loads'
check "UI not built: only that one"                       rc_is 1
healthy; echo '{"gpus":[]}' > "$WWW/status"
run 06 STUB_PS="$UP06"
check "no GPU in /status: fails"                          says '✗ GET /status returns GPU info'
healthy; run 06 STUB_PS=""
check "manager container stopped: fails"                  says '✗ Loadout Manager container running'
run 06 STUB_PS="$UP06" STUB_DOWN=8800
check "API down: the seven HTTP checks fail"              rc_is 7
check "API down: NOT READY"                               says 'Phase 06 NOT READY'
run_without "$NO_JQ" 06 STUB_PS="$UP06"
check "no jq: the five jq checks and the reason"          rc_is 6
check "no jq: the summary still prints"                   says 'Result: 4 passed, 6 failed'
run_without "$NO_DOCKER" 06 STUB_PS="$UP06"
check "no docker: both docker checks and the reason"      rc_is 3

# the manager asks for a key (appliance mode): sent, never shown, a 401 named
KEY=nk_not-a-real-key
keyed() { # keyed [VAR=value]...: phase 06 against a manager that wants KEY
    : > "$LOG.argv"
    run 06 STUB_PS="$UP06" STUB_KEY="$KEY" "$@"
    check "...the key is not in the output"               lacks 'not-a-real'
    check "...nor in any curl argument"                   eval '! grep -q "not-a-real" "$LOG.argv"'
    check "...and no request goes through a proxy"        eval '[[ -s "$LOG.argv" ]] && ! grep -vqF -- "--noproxy *" "$LOG.argv"'
}
healthy
keyed
check "no key: says one is wanted, and that none was found" says 'The Loadout Manager wants an API key (HTTP 401): there is no LOADOUT_API_KEY'
check "no key: with the next step"                        says 'set LOADOUT_API_KEY in docker/.env'
check "no key: no profile is called missing"              lacks 'missing from GET /loadouts'
check "no key: the profile is not checked"                says '✗ inference-4gpu profile exists: not checked, the Loadout Manager refuses'
check "no key: /status is not checked"                    says '✗ GET /status returns GPU info: not checked'
check "no key: /health still is"                          says '✓ API responding at :8800'
check "no key: NOT READY"                                 says 'Phase 06 NOT READY'
keyed LOADOUT_API_KEY=nk_not-a-real-other-key
check "a wrong key: says it is not accepted"              says 'it does not accept the LOADOUT_API_KEY'
keyed STUB_REFUSAL=403 LOADOUT_API_KEY=nk_not-a-real-other-key
check "403: named"                                        says '(HTTP 403)'
keyed STUB_REFUSAL=503 LOADOUT_API_KEY=nk_not-a-real-other-key
check "503: says access cannot be checked"                says 'The Loadout Manager cannot check access right now (HTTP 503)'
check "503: the key is not said to be wrong"              lacks 'does not accept'
check "503: the profile is not checked"                   says '✗ inference-4gpu profile exists: not checked, the Loadout Manager refuses'
check "503: no profile is called missing"                 lacks 'missing from GET /loadouts'
keyed STUB_REFUSAL=503 STUB_REFUSAL_TEXT='Access settings are unavailable: docker/.env cannot be read'
check "503 for docker/.env: says access cannot be checked" says 'The Loadout Manager cannot check access right now (HTTP 503)'
check "503 for docker/.env: the profile is not checked"   says '✗ inference-4gpu profile exists: not checked, the Loadout Manager refuses'
keyed LOADOUT_API_KEY="$KEY"
check "the key from the environment: all 9 pass"          says 'Result: 9 passed, 0 failed'
echo "LOADOUT_API_KEY=$KEY" > "$REPO/docker/.env"
keyed
check "the key from docker/.env: all 9 pass"              says 'Result: 9 passed, 0 failed'
rm "$REPO/docker/.env"
# a 503 of one route's own is that route's failure, not a manager that refuses
healthy; run 06 STUB_PS="$UP06" STUB_LOADOUTS_503=1
check "/loadouts 503: its four checks fail"               says 'Result: 5 passed, 4 failed'
check "/loadouts 503: the list is reported failed"        says '✗ GET /loadouts lists all profiles'
check "/loadouts 503: with the reason"                    says 'the profile list could not be read from GET /loadouts'
check "/loadouts 503: nothing is left unchecked"          lacks 'not checked'
check "/loadouts 503: access is not blamed"               lacks 'cannot check access'
check "/loadouts 503: /status passes"                     says '✓ GET /status returns GPU info'
check "/loadouts 503: NOT READY"                          says 'Phase 06 NOT READY'

# ── phase 09 ──────────────────────────────────────────────────────────────────
echo "validate-phase09.sh"
healthy; run 09
check "healthy: exits 0"                                  rc_is 0
check "healthy: says READY"                               says 'Phase 09 READY'
for s in minio qdrant postgres langfuse; do
    check "healthy: $s is found"                          says "✓ Service defined: $s"
done
check "healthy: PostgreSQL is asked in its container"     log_has '^docker exec postgres pg_isready -h 127\.0\.0\.1 -U admin$'
check "healthy: PostgreSQL passes"                        says '✓ PostgreSQL accepting connections'
check "healthy: the host's pg_isready is not used"        log_lacks '^pg_isready'
check "healthy: the Qdrant health check passes"           says '✓ Qdrant health check passing'
run 09 STUB_EXEC_RC=2
check "PostgreSQL not ready: fails"                       says '✗ PostgreSQL not accepting connections'
check "PostgreSQL not ready: exits 1"                     rc_is 1
run 09 STUB_QDRANT_HEALTH_RC=22
check "Qdrant not healthy: fails"                         says '✗ Qdrant health check failing'
check "Qdrant not healthy: exits 1"                       rc_is 1
run 09 STUB_SERVICES="minio qdrant postgres langfuse-worker"
check "a service gone from compose: named"                says '✗ Service not defined: langfuse'
check "a service gone from compose: exits 1"              rc_is 1

# ── phase 10 ──────────────────────────────────────────────────────────────────
echo "validate-phase10.sh"
healthy; run 10
check "healthy: exits 0"                                  rc_is 0
check "healthy: says READY"                               says 'Phase 10 READY'
check "healthy: all six services are found"               says '✓ Service defined: cadvisor'
check "healthy: 18 checks"                                says 'Automated checks: 18 passed, 0 failed'
check "healthy: target health is listed"                  says 'node: up'
check "healthy: alert rules are counted"                  says 'Alert rules loaded: 3 rules'
check "it only reads compose"                             log_lacks 'compose .* (up|down|pull|restart)'
ARGS="--no-such-option" run 10
check "an unknown argument: exits 2"                      rc_is 2
check "...before any check"                               test ! -s "$LOG"
for p in 9091:'Prometheus not responding' 9093:'Alertmanager not responding' 3001:'Grafana not responding' \
         9400:'DCGM Exporter not responding' 9100:'Node Exporter not responding'; do
    run 10 STUB_DOWN="${p%%:*}"
    check "port ${p%%:*} down: '${p#*:}'"                 says "✗ ${p#*:}"
    check "port ${p%%:*} down: exits 1"                   rc_is 1
done
run 10 STUB_DOWN=9091
check "Prometheus down: the summary still prints"         says 'issue(s)'
check "...after the alert rules, which curl cannot read"  says '⊘ No alert rules loaded'
run 10 PHASE10_TIMEOUT=soon
check "a timeout that is a word: warned about"            says 'PHASE10_TIMEOUT is not a whole number of seconds; using 120'
check "a timeout that is a word: the checks still run"    says 'Phase 10 READY'
# more than a pipe holds: `config --services | grep -q` would fail under pipefail
run 10 STUB_SERVICES="prometheus alertmanager grafana dcgm-exporter node-exporter cadvisor $(seq -s ' ' 1 20000)"
check "a long service list: every service is found"       says 'Automated checks: 18 passed, 0 failed'
run 10 STUB_DOWN=8989 PHASE10_TIMEOUT=20
check "cAdvisor down: a warning only"                     says '⊘ cAdvisor not responding on :8989 after 20s'
check "cAdvisor down: exits 0"                            rc_is 0
check "cAdvisor down: it was retried"                     log_has '^sleep 5'
run 10 STUB_SLOW_CADVISOR=3
check "cAdvisor slow to start: waited for"                says '✓ cAdvisor API responding'
check "cAdvisor slow to start: exits 0"                   rc_is 0
CAD_DOWN='{"data":{"activeTargets":[{"labels":{"job":"docker-containers"},"health":"down"}],"droppedTargets":[]}}'
echo "$CAD_DOWN" > "$WWW/targets"
sed 's/"down"/"up"/' <<<"$CAD_DOWN" > "$WWW/targets.later"
run 10
check "cAdvisor up, its target not scraped since: waited" says 'docker-containers: up'
check "...and passes"                                     rc_is 0
healthy; echo "$CAD_DOWN" > "$WWW/targets"
run 10
check "cAdvisor target stays down: fails"                 says '✗ Prometheus targets down: docker-containers'
check "...after a bounded wait"                           test "$(grep -c 'api/v1/targets' "$LOG")" -eq 7
healthy
run 10
check "promtool runs in the prometheus container"         log_has '^docker exec prometheus promtool check config /etc/prometheus/prometheus.yml$'
check "...and no other container is started for it"       log_lacks '^docker run'
run 10 STUB_EXEC_RC=1 STUB_EXEC_OUT="FAILED: parsing YAML file"
check "invalid Prometheus config: fails"                  says '✗ Prometheus configuration check failed'
check "invalid Prometheus config: promtool's reason shown" says '    FAILED: parsing YAML file'
check "invalid Prometheus config: exits 1"                rc_is 1
run 10 STUB_PS=grafana
check "Prometheus not running: config not checked"        says '⊘ Prometheus configuration not checked'
check "Prometheus not running: promtool is not run"       log_lacks 'promtool'
run 10 STUB_SERVICES="prometheus alertmanager grafana dcgm-exporter node-exporter"
check "a service gone from compose: named"                says '✗ Service not defined: cadvisor'
check "a service gone from compose: exits 1"              rc_is 1
run 10 STUB_COMPOSE_RC=1
check "compose file invalid: fails"                       says 'compose.monitoring.yml syntax error'
check "compose file invalid: all six services fail"       says 'Phase 10 has 7 issue(s)'
rm "$REPO/configs/prometheus/alerts.yml"
run 10
check "a config file missing: named"                      says '✗ File missing: configs/prometheus/alerts.yml'
check "a config file missing: exits 1"                    rc_is 1
cp "$ROOT/configs/prometheus/alerts.yml" "$REPO/configs/prometheus/"
RUN_DIR="$WORK/elsewhere" run 10
check "from another directory: exits 0"                   rc_is 0
echo '{"data":{"groups":[]}}' > "$WWW/rules"
run 10
check "no alert rules: a warning"                         says '⊘ No alert rules loaded'
check "no alert rules: exits 0"                           rc_is 0
healthy; run_without "$NO_JQ" 10
check "no jq: names it"                                   says '✗ Not installed: jq.'
check "no jq: does not report READY"                      lacks 'Phase 10 READY'
check "no jq: exit status is not 0"                       rc_fails
run_without "$NO_DOCKER" 10
check "no docker: exits 1"                                rc_is 1
run_without "$NO_CURL" 10
check "no curl: does not report READY"                    lacks 'Phase 10 READY'
check "no curl: exit status is not 0"                     rc_fails
for answer in '404 page not found' '{"status":"error"}' ''; do
    echo "$answer" > "$WWW/targets"
    run 10
    check "targets answer '$answer': exits 1"             rc_is 1
    check "...with a verdict"                             says 'Phase 10 has 1 issue(s)'
done
targets() { # targets <job:health[:gated]>...
    local t job health gated list=""
    for t in "$@"; do
        IFS=: read -r job health gated <<<"$t"
        list+="${list:+,}{\"labels\":{\"job\":\"$job\"${gated:+,\"profile_gated\":\"true\"}},\"health\":\"$health\"}"
    done
    echo "{\"data\":{\"activeTargets\":[$list],\"droppedTargets\":[]}}" > "$WWW/targets"
}
targets node:up
run 10
check "no minio job: a warning"                           says '⊘ MinIO is not scraped'
check "no minio job: exits 0"                             rc_is 0
targets node:up minio:up
run 10
check "minio scraped: no warning"                         lacks 'MinIO is not scraped'
targets node:up gpu-dcgm:down
run 10
check "a target down: named"                              says '✗ Prometheus targets down: gpu-dcgm'
check "a target down: not READY"                          lacks 'Phase 10 READY'
check "a target down: exits 1"                            rc_is 1
targets node:up vllm-4gpu:down:gated
run 10
check "an inactive loadout's target down: still passes"   rc_is 0
check "...and is listed"                                  says 'vllm-4gpu: down'
check "...and said to be outside the loadout"             says 'not in the active loadout (expected): vllm-4gpu'
expected() { # expected <service>...: /metrics of a manager running these
    local s
    echo 'loadout_switching 0'
    for s in "$@"; do echo "loadout_service_expected{profile=\"inference-4gpu\",service=\"$s\"} 1"; done
}
targets node:up vllm-4gpu:down:gated vllm-pair-a:down:gated
expected vllm-4gpu vllm-embed > "$WWW/metrics"
run 10
check "a target the active loadout runs is down: fails"   says '✗ Gated targets down that the active loadout should be running: vllm-4gpu'
check "...not READY"                                      lacks 'Phase 10 READY'
check "...exits 1"                                        rc_is 1
check "...the other one is only noted"                    says 'not in the active loadout (expected): vllm-pair-a'
check "no such container: says to run it again"           says 'then run this again'
# inspect.<container> is what `docker inspect` says: "<restarts> <status> <health>"
echo '0 running starting' > "$WWW/inspect.vllm-4gpu"
run 10
check "still loading: a warning"                          says '⊘ Gated targets of the active loadout still loading: vllm-4gpu (run this again)'
check "still loading: exits 0"                            rc_is 0
check "still loading: the service's container is asked"   log_has 'docker inspect --type container .* vllm-4gpu$'
check "...and not the one outside the loadout"            log_lacks 'docker inspect .* vllm-pair-a$'
for state in '0 running unhealthy' '0 exited unhealthy' '0 exited starting' '0 restarting starting' '0 running '; do
    echo "$state" > "$WWW/inspect.vllm-4gpu"
    run 10
    check "container '$state': fails"                     says '✗ Gated targets down that the active loadout should be running: vllm-4gpu'
    check "container '$state': exits 1"                   rc_is 1
done
for state in '7 running starting' '7 restarting starting' '7 restarting unhealthy'; do
    echo "$state" > "$WWW/inspect.vllm-4gpu"
    run 10
    check "crash loop '$state': fails"                    says '✗ vllm-4gpu has restarted 7 times and is not healthy — check docker logs vllm-4gpu'
    check "crash loop '$state': not called loading"       lacks 'still loading'
    check "crash loop '$state': exits 1"                  rc_is 1
done
echo '1 running starting' > "$WWW/inspect.vllm-4gpu"
run 10
check "restarted once: says once, not a loop"             says '✗ vllm-4gpu has restarted 1 time and is not healthy'
check "restarted once: exits 1"                           rc_is 1
# healthy but down: one scrape interval, then one more look
echo '0 running healthy' > "$WWW/inspect.vllm-4gpu"
run 10 PHASE10_SCRAPE_WAIT=0
check "healthy, still down after a scrape: fails"         says '✗ Gated targets down that the active loadout should be running: vllm-4gpu'
check "...exits 1"                                        rc_is 1
check "...looked twice, no more"                          test "$(grep -c 'api/v1/targets' "$LOG")" -eq 2
check "...with the wait overridden"                       log_has '^sleep 0$'
run 10
check "the wait is prometheus.yml's scrape_interval"      log_has '^sleep 15$'
run 10 PHASE10_SCRAPE_WAIT=1.5
check "PHASE10_SCRAPE_WAIT=1.5: named in a warning"       says "PHASE10_SCRAPE_WAIT '1.5' is not a whole number of seconds; using 15"
check "...and the scrape interval is waited"              log_has '^sleep 15$'
targets node:up vllm-4gpu:down:gated vllm-pair-a:down:gated
sed 's/"health":"down"/"health":"up"/g' "$WWW/targets" > "$WWW/targets.later"
run 10 PHASE10_SCRAPE_WAIT=0
check "healthy, up after the next scrape: passes"         rc_is 0
check "...and says so"                                    says 'vllm-4gpu: up after the next scrape'
# jq 1.6 exits 0 for `-e` on no input at all, 1.7 exits 4: an empty second
# answer must not read as "up" with either
mkdir -p "$WORK/jq16"
cat > "$WORK/jq16/jq" <<'STUBEOF'
#!/usr/bin/env bash
[[ "${1:-}" == -e ]] || exec "$REAL_JQ" "$@"
input=$(cat)
[[ -n "${input//[[:space:]]/}" ]] || exit 0
exec "$REAL_JQ" "$@" <<<"$input"
STUBEOF
chmod +x "$WORK/jq16/jq"
JQ16=(PATH="$WORK/jq16:$STUB:$PATH" REAL_JQ="$(command -v jq)")
for v in installed 1.6; do
    with=(); [[ "$v" == installed ]] || with=("${JQ16[@]}")
    targets node:up vllm-4gpu:down:gated vllm-pair-a:down:gated
    : > "$WWW/targets.later"
    run 10 PHASE10_SCRAPE_WAIT=0 "${with[@]}"
    check "jq $v, empty answer after the scrape: fails"   says '✗ Gated targets down that the active loadout should be running: vllm-4gpu'
    check "...not called up"                              lacks 'up after the next scrape'
    rm "$WWW/targets.later"
    : > "$WWW/targets"
    run 10 "${with[@]}"
    check "jq $v, empty first answer: no cAdvisor wait"   test "$(grep -c 'api/v1/targets' "$LOG")" -eq 1
    check "...and said to be unreadable"                  says '✗ Prometheus targets could not be read'
    printf '  \t ' > "$WWW/targets"
    run 10 "${with[@]}"
    check "jq $v, blank first answer: no cAdvisor wait"   test "$(grep -c 'api/v1/targets' "$LOG")" -eq 1
    check "...and said to be unreadable"                  says '✗ Prometheus targets could not be read'
done
rm "$WWW/inspect.vllm-4gpu"
targets node:up vllm-4gpu:down:gated vllm-pair-a:down:gated
run 10
check "container missing: fails"                          says '✗ Gated targets down that the active loadout should be running: vllm-4gpu'
check "container missing: exits 1"                        rc_is 1
targets node:up vllm-4gpu:up:gated vllm-pair-a:down:gated
run 10
check "the loadout's targets up: passes"                  rc_is 0
targets node:up vllm-4gpu:unknown:gated
run 10
check "the loadout's target not scraped yet: a warning"   says 'active loadout not scraped yet: vllm-4gpu'
check "...exits 0"                                        rc_is 0
targets node:up vllm-4gpu:down:gated
echo 'loadout_switching 1' > "$WWW/metrics"
run 10
check "mid-switch: a warning that says so"                says 'a loadout switch is in progress'
check "mid-switch: exits 0"                               rc_is 0
run 10 STUB_DOWN=8800
check "no loadout-manager: says it cannot tell"           says 'Gated targets not up: vllm-4gpu (loadout-manager did not answer'
check "no loadout-manager: exits 0"                       rc_is 0
healthy
targets node:unknown
run 10
check "a target not scraped yet: a warning"               says '⊘ Prometheus targets not scraped yet: node'
check "a target not scraped yet: exits 0"                 rc_is 0
targets
run 10
check "no targets at all: fails"                          says '✗ Prometheus has no active targets'
healthy
run 10 STUB_DCGM_EMPTY=3
check "DCGM with no metrics yet: waited for"              says '✓ DCGM Exporter metrics on :9400'
check "...and exits 0"                                    rc_is 0
run 10 STUB_DCGM_EMPTY=1000
check "DCGM that stays empty: fails"                      says '✗ http://localhost:9400/metrics answers HTTP 200 with an empty body'
check "...after 60 s of looks, not the whole timeout"     test "$(grep -c ':9400/metrics' "$LOG")" -eq 13

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
