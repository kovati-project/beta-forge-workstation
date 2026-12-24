#!/usr/bin/env bash
# Test harness for #280: deploy-phase06.sh builds the UI before the image.
#   The loadout-manager image COPYs loadout-manager/static/ (the Vite build of
#   ui/), which is not in git; phase 06 built the image without building the UI,
#   so a first deploy served no UI on :8800.
#
#   - deploy-ui.sh --build-only runs, and before `docker build`
#   - a failed UI build, or one that leaves no static/index.html, stops the
#     phase before any image is built or container started
#
# Runs a copy of the real phase 06 in a temporary repo with a fake deploy-ui.sh
# and stub docker, sudo, curl and jq on PATH. Nothing touches Docker or /data.
#
# Usage: bash scripts/tests/test-deploy-phase06-ui.sh      (exit 0 = all passed)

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

# ── a throwaway repo ─────────────────────────────────────────────────────────
REPO="$WORK/repo"
mkdir -p "$REPO/scripts/lib" "$REPO/loadout-manager" "$REPO/docker" "$WORK/bin"
cp "$REAL_ROOT/scripts/deploy-phase06.sh" "$REPO/scripts/"
cp "$REAL_ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
for f in profiles.yaml main.py requirements.txt Dockerfile; do touch "$REPO/loadout-manager/$f"; done
for f in compose.inference.yml compose.training.yml compose.studio.yml compose.loadout.yml; do touch "$REPO/docker/$f"; done
echo "WORKSTATION_HOST=test.host" > "$REPO/docker/.env"

# fake deploy-ui.sh: logs, then does what FAKE_UI says (ok | fail | no-index)
cat > "$REPO/scripts/deploy-ui.sh" <<'EOF'
#!/usr/bin/env bash
echo "deploy-ui $*" >> "$CALL_LOG"
case "${FAKE_UI:-ok}" in
    fail) exit 1 ;;
    no-index) mkdir -p "$(dirname "$0")/../loadout-manager/static"; exit 0 ;;
    *) mkdir -p "$(dirname "$0")/../loadout-manager/static"
       echo '<div id="root"></div>' > "$(dirname "$0")/../loadout-manager/static/index.html" ;;
esac
EOF

# ── stubs ────────────────────────────────────────────────────────────────────
cat > "$WORK/bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$CALL_LOG"
case "$1 $2" in
    "inspect "*) exit 1 ;;                       # no orphan container
    "network inspect")
        [[ "$3" == "ai-loadout" ]] && exit 1     # first deploy: no network yet
        exit 0 ;;
esac
exit 0
EOF
cat > "$WORK/bin/sudo" <<'EOF'
#!/usr/bin/env bash
echo "sudo $*" >> "$CALL_LOG"
EOF
cat > "$WORK/bin/curl" <<'EOF'
#!/usr/bin/env bash
for a in "$@"; do last=$a; done
case "$last" in
    */health) echo '{"status":"ok"}' ;;
    */loadouts) echo '[]' ;;
    */) echo '<div id="root"></div>' ;;
esac
EOF
cat > "$WORK/bin/sleep" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
cat > "$WORK/bin/jq" <<'EOF'
#!/usr/bin/env bash
cat >/dev/null
EOF
chmod +x "$WORK"/bin/* "$REPO/scripts/deploy-ui.sh"

run_phase() { # run_phase <FAKE_UI mode>: sets OUT and RC
    rm -f "$LOG" && rm -rf "$REPO/loadout-manager/static"
    OUT=$(cd "$WORK" && CALL_LOG="$LOG" FAKE_UI="$1" PATH="$WORK/bin:$PATH" \
        bash "$REPO/scripts/deploy-phase06.sh" 2>&1 </dev/null)
    RC=$?
}
line_of() { grep -n -m1 -- "$1" "$LOG" | cut -d: -f1; }

echo "deploy-phase06.sh UI build (#280)"

run_phase ok
ui=$(line_of "deploy-ui --build-only")
build=$(line_of "docker build")
if [[ "$RC" -eq 0 && -n "$ui" && -n "$build" && "$ui" -lt "$build" ]]; then
    pass "builds the UI (deploy-ui.sh --build-only) before the image, exits 0"
else
    fail "UI build before image: exit $RC, deploy-ui at line '${ui}', docker build at line '${build}'"
    echo "$OUT" | tail -8 | sed 's/^/       /'
fi
if grep -q "UI served" <<<"$OUT"; then
    pass "checks that / serves the UI after start"
else
    fail "no check that / serves the UI"
fi

run_phase fail
if [[ "$RC" -ne 0 ]] && ! grep -q "docker build\|compose.*up" "$LOG"; then
    pass "a failed UI build stops the phase before docker build or up"
else
    fail "failed UI build: exit $RC; docker calls: $(grep -c '^docker' "$LOG" 2>/dev/null)"
fi

run_phase no-index
if [[ "$RC" -ne 0 ]] && ! grep -q "docker build" "$LOG" && grep -q "index.html is missing" <<<"$OUT"; then
    pass "no static/index.html after the build: refuses to build the image"
else
    fail "missing index.html: exit $RC"
    echo "$OUT" | tail -5 | sed 's/^/       /'
fi

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
