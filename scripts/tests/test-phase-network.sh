#!/usr/bin/env bash
# The compose files join the external network ai-workstation and none of them
# creates it, so on a host deployed phase by phase each phase script must create
# it when it is missing, and not fail when it is already there.
#
# Runs copies of the real phase scripts in a temporary repo (/data/ rewritten to a
# temp dir) with stub docker, sudo, curl, jq and sleep on PATH. The docker stub fails
# `network create` for a network that exists, and `compose up` while
# ai-workstation is missing, as the real CLI does for an external network.
# Nothing touches a Docker daemon, the network or /data.
#
# Usage: bash scripts/tests/test-phase-network.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL_ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }

LOG="$WORK/calls.log"
NET="$WORK/network-exists"
REPO="$WORK/repo"
DATA="$WORK/data"

# ── a throwaway repo ─────────────────────────────────────────────────────────
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/loadout-manager/static" "$WORK/bin" "$WORK/home"
cp -R "$REAL_ROOT/configs" "$REPO/"
cp "$REAL_ROOT"/docker/compose.*.yml "$REPO/docker/"     # never docker/.env
cp "$REAL_ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
cp "$REAL_ROOT/scripts/init-secrets.sh" "$REPO/scripts/"
for f in profiles.yaml main.py requirements.txt Dockerfile static/index.html; do
    touch "$REPO/loadout-manager/$f"
done
for f in "$REAL_ROOT"/scripts/deploy-phase*.sh; do
    sed "s#/data/#$DATA/#g" "$f" > "$REPO/scripts/${f##*/}"
done
for s in deploy-ui.sh setup-storage.sh setup-storage-phase04.sh \
    setup-storage-phase07.sh setup-minio-buckets.sh; do
    printf '#!/usr/bin/env bash\nexit 0\n' > "$REPO/scripts/$s"
done
: > "$REPO/scripts/setup-qdrant.py"
cat > "$REPO/docker/.env" <<'STUB'
WORKSTATION_HOST=test.host
MCP_AUTH_TOKEN=fake-mcp-token-for-test
JUPYTER_TOKEN=fake-jupyter-token-for-test
LANGFUSE_SALT=fake-salt-for-test
WEBUI_ADMIN_PASSWORD=fake-password-for-test
ALERTMANAGER_WEBHOOK_TOKEN=fake-webhook-token-for-test
STUB
echo "-- fake" > "$REPO/configs/postgres/init.sql"
mkdir -p "$DATA/models/vllm/qwen3.8-27b-fp8" "$DATA/models/hf-cache" \
    "$DATA/models/comfyui/checkpoints" "$DATA/outputs/comfyui"
# a complete model: phase 03 looks for the weights that the index names, and these files
for f in config.json tokenizer.json tokenizer_config.json chat_template.jinja preprocessor_config.json \
    video_preprocessor_config.json layers-0.safetensors; do
    echo '{}' > "$DATA/models/vllm/qwen3.8-27b-fp8/$f"
done
echo '{"weight_map": {"a": "layers-0.safetensors"}}' > "$DATA/models/vllm/qwen3.8-27b-fp8/model.safetensors.index.json"

# ── stubs ────────────────────────────────────────────────────────────────────
cat > "$WORK/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$CALL_LOG"
case "$1 ${2:-}" in
    "version --format") echo 29.10.2 ;;
    "network inspect")
        [[ "$3" != ai-workstation || -e "$NET_FILE" ]] || exit 1 ;;
    "network create")
        [[ "${!#}" == ai-workstation ]] || exit 0
        [[ -z "${NET_CREATE_FAIL:-}" ]] || { echo "stub: create refused" >&2; exit 1; }
        [[ ! -e "$NET_FILE" ]] || { echo "network with name ai-workstation already exists" >&2; exit 1; }
        : > "$NET_FILE" ;;
    "compose "*)
        file="" prev=""
        for a in "$@"; do [[ "$prev" != -f ]] || file=$a; prev=$a; done
        # the services of the file, for lib/databases.sh, which starts them by name
        [[ " $* " != *" config --services "* ]] \
            || awk '/^[a-z]/ { s = /^services:/ } s && /^  [a-z0-9_-]+:/ { sub(/:.*/, ""); print $1 }' "$file"
        # only a file that names the network fails without it
        if [[ " $* " == *" up "* && ! -e "$NET_FILE" ]] && grep -q 'name: ai-workstation$' "$file"; then
            echo "network ai-workstation declared as external, but could not be found" >&2
            exit 1
        fi ;;
    "ps "*) printf '%s\n' n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay \
                authentik-postgres authentik-redis authentik-worker ;;
    "inspect "*)
        # no container before the run (nothing to remove as an orphan); after an
        # `up`, the health probe of lib/databases.sh sees a healthy one
        [[ "${!#}" != caddy ]] || exit 1
        grep -q '^docker compose .* up ' "$CALL_LOG" || exit 1
        case "$*" in
            *State.Restarting*) echo "healthy true false t0" ;;
            *State.Running*) echo true ;;
        esac ;;
esac
exit 0
STUB
cat > "$WORK/bin/curl" <<'STUB'
#!/usr/bin/env bash
case "$*" in
    *%\{http_code\}*) echo 200 ;;
    *) echo '{"status":"ok","data":[{"id":"qwen3.8-27b"},{"id":"nomic-embed-text"}]}' ;;
esac
STUB
# jq only formats what phase 06 prints at the end, at the end of a pipe: it has to
# read its input, or curl gets SIGPIPE now and then and the phase exits 141
printf '#!/usr/bin/env bash\ncat >/dev/null\n' > "$WORK/bin/jq"
for s in sudo sleep; do
    printf '#!/usr/bin/env bash\nexit 0\n' > "$WORK/bin/$s"
done
chmod +x "$WORK"/bin/* "$REPO"/scripts/*.sh

run_phase() { # run_phase <script> <missing|exists>: sets OUT and RC
    rm -f "$LOG" "$NET"
    [[ "$2" == missing ]] || : > "$NET"
    OUT=$(cd "$REPO" && env -i HOME="$WORK/home" PATH="$WORK/bin:/usr/bin:/bin" \
        CALL_LOG="$LOG" NET_FILE="$NET" NET_CREATE_FAIL="${NET_CREATE_FAIL:-}" timeout 60 bash "$REPO/scripts/$1" 2>&1 </dev/null)
    RC=$?
}
report() {
    fail "$1 (exit $RC)"
    echo "$OUT" | tail -8 | sed 's/^/       /'
}
ran_up() { grep -q '^docker compose .* up ' "$LOG"; }
created() { grep -q '^docker network create ai-workstation$' "$LOG"; }

# Every phase script that runs `compose up` (phase 02 runs no compose).
for n in 03 04 05 06 07 08 09 10 11 12 13; do
    script="deploy-phase$n.sh"
    run_phase "$script" missing
    if [[ "$RC" -eq 0 ]] && created && ran_up; then
        pass "$script creates the missing network before compose up"
    else
        report "$script, network missing"
    fi
    run_phase "$script" exists
    if [[ "$RC" -eq 0 ]] && ! created && ran_up; then
        pass "$script leaves an existing network alone"
    else
        report "$script, network exists"
    fi
done

# A refused create names the network. Phase 03 stops there; in phase 13 Caddy is
# optional, so Authentik stays deployed and only Caddy is skipped.
NET_CREATE_FAIL=1 run_phase deploy-phase03.sh missing
if [[ "$RC" -ne 0 ]] && ! ran_up && grep -q "could not create the docker network ai-workstation" <<< "$OUT"; then
    pass "deploy-phase03.sh: a refused create stops the phase and names the network"
else
    report "deploy-phase03.sh, create refused"
fi
NET_CREATE_FAIL=1 run_phase deploy-phase13.sh missing
if [[ "$RC" -eq 0 ]] && grep -q "Caddy not started" <<< "$OUT" && grep -q "Setup Complete" <<< "$OUT" \
    && ! grep -q '^docker compose .*compose\.caddy\.yml up ' "$LOG"; then
    pass "deploy-phase13.sh: a refused create skips Caddy and finishes the phase"
else
    report "deploy-phase13.sh, create refused"
fi

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
