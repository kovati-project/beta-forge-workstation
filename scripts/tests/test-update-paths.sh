#!/usr/bin/env bash
# Test harness for what update.sh does with each kind of changed file that a
# running service uses: rebuild, restart, or tell the operator. (Which files
# those are is checked by loadout-manager/tests/test_update_paths.py, the
# monitoring configs by test-update-monitoring.sh.)
#
# Runs a copy of the real update.sh, with the real compose files, in a temporary
# clone of a temporary git repo (real git: the pull and the diff are what is under
# test), against stub `docker`, `curl` and deploy-ui.sh. Nothing touches a Docker
# daemon, the network or /data. It can NOT prove that compose recreates a
# container after a build, or that a restarted service reads its new file.
#
# Usage: bash scripts/tests/test-update-paths.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL_ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; sed 's/^/       | /' "$OUT" | tail -15; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}
did()     { grep -qE -- "$1" "$LOG"; }
did_not() { ! grep -qE -- "$1" "$LOG"; }
said()    { grep -qF -- "$1" "$OUT"; }
times()   { [ "$(grep -cF -- "$1" "$OUT")" -eq "$2" ]; }

export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid
export GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid

# ── stubs ─────────────────────────────────────────────────────────────────────
# docker knobs: STUB_CONTAINERS (they exist), STUB_RUNNING (they run), STUB_RECREATE
# (get a new id on `up`), STUB_BUILD_FAIL=1, STUB_RESTART_FAIL=<name> (it is then
# stopped until an `up` names it), STUB_PS_FAIL=1 (listing the running containers
# fails).
mkdir -p "$WORK/bin"
cat > "$WORK/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
case "$1" in
  version) echo 29.1.3 ;;
  ps)
    if [[ " $* " == *" -a "* ]]; then for c in ${STUB_CONTAINERS:-}; do echo "$c"; done
    else
      [ -z "${STUB_PS_FAIL:-}" ] || exit 1
      for c in ${STUB_RUNNING:-}; do grep -qx -- "$c" "$STUB_STATE/stopped" 2>/dev/null || echo "$c"; done
    fi ;;
  inspect)
    name=${!#}
    case " ${STUB_CONTAINERS:-} " in *" $name "*) ;; *) exit 1 ;; esac
    case "$*" in *".Id}}"*) cat "$STUB_STATE/id-$name" 2>/dev/null || echo "id-$name" ;; esac ;;
  restart)
    if [ "${STUB_RESTART_FAIL:-}" = "$2" ]; then echo "$2" >> "$STUB_STATE/stopped"; exit 1; fi ;;
  compose)
    shift
    file=""
    while [ $# -gt 0 ]; do
      case "$1" in
        -f) file=$2; shift 2 ;;
        --profile|--env-file) shift 2 ;;
        *) break ;;
      esac
    done
    case "$1" in
      config)
        [ "${2:-}" != --services ] || awk '/^services:/{s=1;next} /^[a-z]/{s=0} s && /^  [A-Za-z0-9_-]+:[[:space:]]*$/{gsub(/[: ]/,"");print}' "$file" ;;
      build) [ -z "${STUB_BUILD_FAIL:-}" ] || exit 1 ;;
      up)
        for c in "$@"; do
          [ ! -f "$STUB_STATE/stopped" ] || sed -i "/^$c\$/d" "$STUB_STATE/stopped"
          case " ${STUB_RECREATE:-} " in *" $c "*) echo "new-$c" > "$STUB_STATE/id-$c" ;; esac
        done ;;
    esac ;;
esac
exit 0
STUB
printf '#!/usr/bin/env bash\nexit 7\n' > "$WORK/bin/curl"
chmod +x "$WORK/bin/docker" "$WORK/bin/curl"

# ── a temporary origin with the files update.sh needs ─────────────────────────
ORIGIN="$WORK/origin"
mkdir -p "$ORIGIN/scripts/lib" "$ORIGIN/docker"
cp "$REAL_ROOT"/scripts/update.sh "$REAL_ROOT"/scripts/init-secrets.sh "$ORIGIN/scripts/"
cp "$REAL_ROOT"/scripts/lib/*.sh "$ORIGIN/scripts/lib/"
cp "$REAL_ROOT"/docker/compose.*.yml "$ORIGIN/docker/"
cat > "$ORIGIN/scripts/deploy-ui.sh" <<'STUB'
#!/usr/bin/env bash
echo "deploy-ui.sh" >> "$STUB_LOG"
STUB
printf 'scripts/.last-applied-commit*\ndocker/.env*\nconfigs/postgres/init.sql\nconfigs/searxng/settings.yml\n' > "$ORIGIN/.gitignore"
git init -q -b main "$ORIGIN"
git -C "$ORIGIN" add -A
git -C "$ORIGIN" commit -qm start

# commit <message> <file>...: append a line to each file in the origin and commit.
commit() {
    local msg=$1 f
    shift
    for f in "$@"; do
        mkdir -p "$ORIGIN/$(dirname "$f")"
        echo "# $msg" >> "$ORIGIN/$f"
    done
    git -C "$ORIGIN" add -A
    git -C "$ORIGIN" commit -qm "$msg"
}

# update [VAR=value ...]: update.sh in $CLONE. Sets LOG, OUT and RC.
update() {
    : > "$LOG"
    env PATH="$WORK/bin:$PATH" STUB_LOG="$LOG" STUB_STATE="$STATE_DIR" \
        N8N_CONFIG_FILE="$WORK/n8n-config" LOADOUT_STATE_FILE="$WORK/no-state" \
        SYSTEMD_UNIT_FILE="$WORK/no-unit" CADDYFILE="$WORK/no-caddyfile" "$@" \
        bash "$CLONE/scripts/update.sh" > "$OUT" 2>&1 < /dev/null
    RC=$?
}
# run <name> "<files the pull brings>" [VAR=value ...]: a fresh clone that is one
# commit behind, then its update.sh.
run() {
    local name=$1 files=$2
    shift 2
    CLONE="$WORK/$name"
    OUT="$WORK/$name.out"
    LOG="$WORK/$name.log"
    STATE_DIR="$WORK/$name.state"
    mkdir -p "$STATE_DIR"
    git clone -q "$ORIGIN" "$CLONE"
    printf 'MCP_AUTH_TOKEN=tok-not-a-real-secret\n' > "$CLONE/docker/.env"
    [ -z "${SEED:-}" ] || "$SEED"
    # shellcheck disable=SC2086
    commit "$name" $files
    update "$@"
}
recorded()     { [ "$(cat "$CLONE/scripts/.last-applied-commit")" = "$(git -C "$CLONE" rev-parse HEAD)" ]; }
not_recorded() { ! recorded; }
rebuilt_ui()   { did '^deploy-ui.sh$'; }
no_compose_up() { did_not '^docker compose .* up '; }

# ── loadout-manager ──────────────────────────────────────────────────────────
for f in loadout-manager/Dockerfile loadout-manager/requirements.txt loadout-manager/api/x.py \
    VERSION docker/compose.loadout.yml; do
    echo "$f"
    run "lm-${f//\//-}" "$f"
    check "$f: deploy-ui.sh rebuilds and restarts" rebuilt_ui
    check "$f: recorded as applied"                recorded
done

echo "files that are in no image and read by no service"
run unused "loadout-manager/tests/test_x.py loadout-manager/requirements-dev.txt
    loadout-manager/requirements.in loadout-manager/requirements-uv.txt loadout-manager/lock.sh
    loadout-manager/pytest.ini ui/tests/x.test.mjs ui/tools/x.mjs ui/README.md
    docker/mcp/fetch/tests/test_x.py docker/mcp/tests/x.py docker/mcp/fetch/requirements.in
    docker/mcp/requirements-ci.txt docker/mcp/lock.sh" \
    STUB_CONTAINERS="mcp-fetch n8n" STUB_RUNNING="mcp-fetch n8n"
check "exit 0"                                   [ "$RC" -eq 0 ]
check "nothing rebuilt"                          did_not 'deploy-ui|compose .* build'
check "no stack applied"                         no_compose_up
check "recorded as applied"                      recorded

# ── MCP server images ────────────────────────────────────────────────────────
MCP="mcp-filesystem mcp-fetch mcp-browser mcp-code-exec"
for f in docker/mcp/common/bearer_auth.py docker/mcp/fetch/requirements.txt \
    docker/mcp/browser/egress-proxy.mjs docker/mcp/filesystem/Dockerfile; do
    echo "$f"
    run "mcp-${f//\//-}" "$f" STUB_CONTAINERS="n8n $MCP" STUB_RUNNING="n8n mcp-filesystem mcp-fetch mcp-browser"
    check "the images are built, the stopped server's too" \
        did 'compose.agentic.yml build mcp-filesystem mcp-fetch mcp-browser mcp-code-exec$'
    # an up that may recreate (not --no-recreate), with or without --no-deps
    check "then the servers are applied"         did 'compose.agentic.yml up -d (--no-deps )?([a-z0-9-]+ )*mcp-fetch( |$)'
    check "built before the first up"            bash -c '[ "$(grep -nE "compose.agentic.yml (build|up) " "$0" | head -1 | grep -c " build ")" -eq 1 ]' "$LOG"
    check "the stopped server is not started"    did_not ' up .*mcp-code-exec'
    check "n8n is not force-recreated"           did_not 'force-recreate'
    check "recorded as applied"                  recorded
done
# git lists a moved file only under its new name unless told otherwise
move_out() { git -C "$ORIGIN" mv docker/mcp/fetch/requirements.txt moved-away.txt; }
SEED=move_out run mcpmoved "docs/notes.md" STUB_CONTAINERS="mcp-fetch" STUB_RUNNING="mcp-fetch"
check "a source moved out of docker/mcp: rebuilt" did 'compose.agentic.yml build mcp-fetch$'

echo "an MCP image fails to build"
run mcpfail "docker/mcp/fetch/egress_guard.py" STUB_BUILD_FAIL=1 STUB_CONTAINERS="mcp-fetch" STUB_RUNNING="mcp-fetch"
check "exit non-zero"                            [ "$RC" -ne 0 ]
check "says so"                                  said "MCP image build failed"
check "not recorded as applied"                  not_recorded

# ── single mounted files ─────────────────────────────────────────────────────
for spec in "docker/piper-openai/piper_openai.py:piper-openai" \
    "configs/openhands/security-options.py:openhands" \
    "configs/dify/ssrf-proxy/squid.conf:dify-ssrf-proxy"; do
    f=${spec%:*} c=${spec#*:}
    echo "$f"
    run "run-$c" "$f" STUB_CONTAINERS="$c n8n" STUB_RUNNING="$c n8n"
    check "$c is restarted"                      did "^docker restart $c\$"
    check "nothing else is applied or restarted" bash -c '! grep -Eq "^docker compose .* (up|pull) " "$0" && [ "$(grep -c "^docker restart " "$0")" -eq 1 ]' "$LOG"
    check "recorded as applied"                  recorded
    run "stopped-$c" "$f" STUB_CONTAINERS="$c" STUB_RUNNING=""
    check "$c stopped: left stopped"             did_not "restart| up "
    check "$c stopped: recorded as applied"      recorded
    run "absent-$c" "$f" STUB_CONTAINERS="" STUB_RUNNING=""
    check "$c never created: nothing done"       did_not "restart| up "
done

echo "the mounted file and its compose file change, compose recreates the container"
run recreated "docker/compose.voice.yml docker/piper-openai/piper_openai.py" \
    STUB_CONTAINERS="piper piper-openai" STUB_RUNNING="piper piper-openai" STUB_RECREATE="piper-openai"
check "applied"                                  did 'compose.voice.yml up -d --no-deps .*piper-openai'
check "not restarted again"                      did_not '^docker restart'

echo "docker ps fails"
run psfail "docker/piper-openai/piper_openai.py" STUB_CONTAINERS="piper-openai" STUB_PS_FAIL=1
check "exit non-zero"                            [ "$RC" -ne 0 ]
check "not recorded as applied"                  not_recorded

echo "a restart fails"
run restartfail "docker/piper-openai/piper_openai.py" STUB_RESTART_FAIL=piper-openai \
    STUB_CONTAINERS="piper piper-openai" STUB_RUNNING="piper piper-openai"
check "exit non-zero"                            [ "$RC" -ne 0 ]
check "says so"                                  said "piper-openai: restart failed"
check "not recorded as applied"                  not_recorded
update STUB_CONTAINERS="piper piper-openai" STUB_RUNNING="piper piper-openai"
check "retry: the service it left down is started" did 'compose.voice.yml up -d .*piper-openai'
check "retry: and restarted"                     did '^docker restart piper-openai$'
check "retry: recorded as applied"               recorded

echo "configs/nccl/nccl.conf"
printf '{"active_profile": "inference-4gpu"}\n' > "$WORK/state-active"
run nccl "configs/nccl/nccl.conf" LOADOUT_STATE_FILE="$WORK/state-active" STUB_CONTAINERS="vllm-huihui" STUB_RUNNING="vllm-huihui"
check "exit 0"                                   [ "$RC" -eq 0 ]
check "no GPU container is touched"              did_not '^docker (restart|stop|start|kill|rm)| (up|pull) '
check "the operator is told"                     said "Running GPU services were NOT restarted"
check "how to apply it to the active loadout"    said "/activate/inference-4gpu"
check "a rerun would not: it says so"            said "Another run of update.sh does not do it"
check "no rerun is advised" bash -c '! grep -q "or rerun with" "$1"' _ "$OUT"

# ── copies of repo files: reported, never written ────────────────────────────
CADDY=configs/caddy/Caddyfile.security
LIVE="$WORK/Caddyfile"
CADDY_MSG="$CADDY changed and $LIVE differs from it"
echo "$CADDY"
echo "old" > "$LIVE"
run caddy "$CADDY" CADDYFILE="$LIVE" STUB_CONTAINERS="caddy" STUB_RUNNING="caddy"
check "exit 0"                                   [ "$RC" -eq 0 ]
check "told during the run and in the summary"   times "$CADDY_MSG" 2
check "with the command that applies it"         said "Apply: sudo bash scripts/deploy-phase13.sh"
check "the live file is not written"             [ "$(cat "$LIVE")" = old ]
check "caddy is not touched"                     did_not '^docker (exec|restart)|compose.caddy.yml'
check "recorded as applied"                      recorded
run caddyfail "$CADDY docker/mcp/fetch/egress_guard.py" CADDYFILE="$LIVE" STUB_BUILD_FAIL=1 \
    STUB_CONTAINERS="mcp-fetch" STUB_RUNNING="mcp-fetch"
check "a failed run repeats it in its summary"   times "$CADDY_MSG" 2
# the live copy already is the new file
{ cat "$ORIGIN/$CADDY"; echo "# caddysame"; } > "$WORK/Caddyfile.new"
run caddysame "$CADDY" CADDYFILE="$WORK/Caddyfile.new"
check "live copy already current: nothing said"  bash -c '! grep -q "differs from it" "$0"' "$OUT"
run caddynone "$CADDY"
check "never deployed: nothing said"             bash -c '! grep -q "differs from it" "$0"' "$OUT"
seed_no_caddy() { echo "CADDY_ENABLED=false" >> "$CLONE/docker/.env"; }
SEED=seed_no_caddy
run caddyoff "$CADDY" CADDYFILE="$LIVE"
SEED=
check "CADDY_ENABLED=false: nothing said"        bash -c '! grep -q "differs from it" "$0"' "$OUT"

seed_rendered() {
    mkdir -p "$CLONE/configs/postgres" "$CLONE/configs/searxng"
    echo "x" > "$CLONE/configs/postgres/init.sql"
    echo "x" > "$CLONE/configs/searxng/settings.yml"
}
TEMPLATES="configs/systemd/ai-workstation.service.in configs/searxng/settings.yml.template
    configs/postgres/init.sql.template configs/open-webui/mcp-pipe.py"
echo "templates and other copies"
: > "$WORK/unit"
SEED=seed_rendered
run copies "$TEMPLATES" SYSTEMD_UNIT_FILE="$WORK/unit" STUB_CONTAINERS="postgres searxng" STUB_RUNNING="postgres searxng"
SEED=
check "exit 0"                                   [ "$RC" -eq 0 ]
check "systemd unit: told how"                   times "Apply: sudo bash scripts/setup-systemd-service.sh" 2
check "searxng: told how"                        times "bash scripts/init-secrets.sh --render-searxng && docker restart searxng" 2
check "init.sql: told how"                       times "bash scripts/init-secrets.sh --render-postgres-init --force" 2
check "Open WebUI pipe: told how"                times "paste the file over the installed pipe" 2
check "nothing is applied or restarted"          did_not '^docker (restart|compose .* (up|build))'
check "recorded as applied"                      recorded
run bare "$TEMPLATES"
check "not deployed: only the pipe is mentioned" bash -c '! grep -Eq "setup-systemd-service|--render-" "$0"' "$OUT"

echo ""
echo "passed: $PASSES, failed: $FAILS"
[ "$FAILS" -eq 0 ]
