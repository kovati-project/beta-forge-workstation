#!/usr/bin/env bash
# Test harness for scripts/upgrade-authentik.sh (#290): the release chain, the
# pre-upgrade checks, the backup, one family at a time, and stopping on a failure.
#
# Runs a copy of the real script in a temporary repo against a stub `docker` (and
# `sleep`) on PATH. The stub plays authentik-postgres from a state directory: a
# recreate with AUTHENTIK_TAG=X records X as the migrated version, unless the test
# says that release never comes up. It can NOT prove that Authentik's migrations
# work; that needs the host (see the CHANGELOG upgrade note).
#
# Usage: bash scripts/tests/test-upgrade-authentik.sh      (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL_ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { local desc=$1; shift; if "$@"; then pass "$desc"; else fail "$desc"; fi; }

mkdir -p "$WORK/bin"
cat > "$WORK/bin/docker" <<'EOF'
#!/usr/bin/env bash
# Stub docker: authentik-postgres and the auth stack, from $STUB_STATE.
echo "docker $*" >> "$STUB_STATE/calls"
case "$1" in
    inspect)
        case "$*" in
            *State.Running*authentik-postgres) [ -f "$STUB_STATE/pg_down" ] || echo true ;;
            *Health.Status*authentik) [ -f "$STUB_STATE/unhealthy" ] && echo starting || echo healthy ;;
            *Config.Image*authentik) echo "ghcr.io/goauthentik/server:$(cat "$STUB_STATE/image" 2>/dev/null || cat "$STUB_STATE/version")" ;;
        esac ;;
    exec)
        case "$*" in
            *pg_dump*) [ -f "$STUB_STATE/dump_empty" ] || echo "PGDMP-stub" ;;
            *authentik_version_history*) cat "$STUB_STATE/version" ;;
            *authentik_core_group*) cat "$STUB_STATE/dups" 2>/dev/null ;;
            *server_encoding*) cat "$STUB_STATE/encoding" 2>/dev/null || echo UTF8 ;;
            *pg_namespace*) cat "$STUB_STATE/tenants" 2>/dev/null ;;
        esac ;;
    compose)
        tag=$(grep -E '^AUTHENTIK_TAG=' "$STUB_ENV" | tail -n1 | cut -d= -f2-)
        echo "$tag" >> "$STUB_STATE/ups"
        [ "$tag" = "${STUB_STUCK_AT:-}" ] || echo "$tag" > "$STUB_STATE/version" ;;
    logs) echo "stub log line" ;;
esac
exit 0
EOF
printf '#!/usr/bin/env bash\nexit 0\n' > "$WORK/bin/sleep"
chmod +x "$WORK/bin/docker" "$WORK/bin/sleep"

REPO="$WORK/repo"
mkdir -p "$REPO/scripts" "$REPO/docker"
cp "$REAL_ROOT/scripts/upgrade-authentik.sh" "$REPO/scripts/"
cp "$REAL_ROOT/docker/compose.auth.yml" "$REPO/docker/"

RC=0; OUT=""
# run <db version> [args...]: fresh state and docker/.env, then the script
run() {
    local version=$1; shift
    STATE="$WORK/state$((++N))"
    mkdir -p "$STATE"
    echo "$version" > "$STATE/version"
    printf 'AUTHENTIK_SECRET_KEY=x\nAUTHENTIK_TAG=%s\nOTHER=keep me\n' "$version" > "$REPO/docker/.env"
    for f in "${SETUP[@]}"; do eval "$f"; done
    RC=0
    OUT=$(PATH="$WORK/bin:$PATH" STUB_STATE="$STATE" STUB_ENV="$REPO/docker/.env" BACKUP_ROOT="$WORK/backups$N" \
          HOP_TIMEOUT=30 bash "$REPO/scripts/upgrade-authentik.sh" "$@" 2>&1) || RC=$?
    SETUP=()
}
N=0
SETUP=()
ALL="2025.4.4 2025.6.4 2025.8.6 2025.10.4 2025.12.6 2026.2.7 2026.5.10 2026.8.7 2026.11.1"

echo "the chain ends at the compose default"
last=$(sed -nE 's/^CHAIN=\((.*)\)$/\1/p' "$REAL_ROOT/scripts/upgrade-authentik.sh" | awk '{print $NF}')
check "compose.auth.yml defaults both services to $last" \
    bash -c '[ "$(grep -c "ghcr.io/goauthentik/server:\${AUTHENTIK_TAG:-$1}" "$2")" = 2 ]' _ "$last" "$REAL_ROOT/docker/compose.auth.yml"
check ".env.example has AUTHENTIK_TAG=$last" grep -qx "AUTHENTIK_TAG=$last" "$REAL_ROOT/docker/.env.example"

echo "dry run from 2025.2.4"
run 2025.2.4 --dry-run
check "exit 0" [ "$RC" -eq 0 ]
check "lists every family in order" grep -qF "steps: $ALL" <<<"$OUT"
check "changes nothing" bash -c '[ ! -f "$1/ups" ] && grep -qx "AUTHENTIK_TAG=2025.2.4" "$2"' _ "$STATE" "$REPO/docker/.env"
check "says where the dump would go" grep -q "would dump the database to .*authentik-2025.2.4.dump" <<<"$OUT"

echo "full run from 2025.2.4"
run 2025.2.4
check "exit 0" [ "$RC" -eq 0 ]
check "recreates once per family, in order" bash -c '[ "$(tr "\n" " " < "$1/ups")" = "$2 " ]' _ "$STATE" "$ALL"
check "server and worker together, --no-deps" \
    bash -c '[ "$(grep -c "^docker compose " "$1/calls")" = "$(grep -c -- " up -d --no-deps authentik authentik-worker$" "$1/calls")" ]' _ "$STATE"
check "docker/.env ends at 2026.11.1, other lines kept" \
    bash -c 'grep -qx "AUTHENTIK_TAG=2026.11.1" "$1" && grep -qx "OTHER=keep me" "$1" && [ "$(grep -c AUTHENTIK_TAG= "$1")" = 1 ]' _ "$REPO/docker/.env"
dump=$(find "$WORK/backups$N" -name 'authentik-2025.2.4.dump' 2>/dev/null | head -n1)
check "dumped the database before the first recreate" bash -c '[ -s "$1" ] && [ "$(grep -n pg_dump "$2/calls" | cut -d: -f1)" -lt "$(grep -n compose "$2/calls" | head -n1 | cut -d: -f1)" ]' _ "$dump" "$STATE"

echo "partway: database already at 2026.2.7"
run 2026.2.7
check "only the later families" bash -c '[ "$(tr "\n" " " < "$1/ups")" = "2026.5.10 2026.8.7 2026.11.1 " ]' _ "$STATE"

echo "an older patch of a family gets that family's latest patch first"
run 2025.12.1 --to 2026.2.7
check "2025.12.6 then 2026.2.7, and stops at --to" bash -c '[ "$(tr "\n" " " < "$1/ups")" = "2025.12.6 2026.2.7 " ]' _ "$STATE"

echo "already at the target"
run 2026.11.1
check "exit 0, nothing recreated, no dump" bash -c '[ "$1" -eq 0 ] && [ ! -f "$2/ups" ] && ! grep -q pg_dump "$2/calls"' _ "$RC" "$STATE"

echo "pre-upgrade checks stop before the backup and before any recreate"
SETUP=('printf "Developer\nUser\n" > "$STATE/dups"')
run 2025.2.4
check "duplicate group names: exit 1, named" bash -c '[ "$1" -eq 1 ] && grep -q "duplicate group names" <<<"$2" && grep -q "  Developer" <<<"$2"' _ "$RC" "$OUT"
check "nothing dumped or recreated" bash -c '[ ! -f "$1/ups" ] && ! grep -q pg_dump "$1/calls"' _ "$STATE"
SETUP=('echo SQL_ASCII > "$STATE/encoding"')
run 2025.2.4
check "non-UTF8 database: exit 1" bash -c '[ "$1" -eq 1 ] && grep -q "encoding is .SQL_ASCII" <<<"$2"' _ "$RC" "$OUT"
SETUP=('echo t_acme > "$STATE/tenants"')
run 2025.2.4
check "tenant schemas: exit 1" bash -c '[ "$1" -eq 1 ] && grep -q "tenant schemas exist (t_acme)" <<<"$2"' _ "$RC" "$OUT"
SETUP=('touch "$STATE/pg_down"')
run 2025.2.4
check "authentik-postgres not running: exit 1" bash -c '[ "$1" -eq 1 ] && grep -q "authentik-postgres is not running" <<<"$2"' _ "$RC" "$OUT"
SETUP=('touch "$STATE/unhealthy"')
run 2025.8.6
check "server not healthy (a step still migrating or failed): exit 1, no recreate" \
    bash -c '[ "$1" -eq 1 ] && [ ! -f "$2/ups" ] && grep -q "not up and healthy on 2025.8.6" <<<"$3"' _ "$RC" "$STATE" "$OUT"
SETUP=('echo 2025.6.4 > "$STATE/image"')
run 2025.8.6
check "server on another tag than the database records: exit 1" \
    bash -c '[ "$1" -eq 1 ] && [ ! -f "$2/ups" ] && grep -q "image: ghcr.io/goauthentik/server:2025.6.4" <<<"$3"' _ "$RC" "$STATE" "$OUT"
run 2024.12.3
check "older than the chain: exit 1" bash -c '[ "$1" -eq 1 ] && grep -q "older than this script" <<<"$2"' _ "$RC" "$OUT"
run 2025.2.4 --to 2099.1.1
check "--to outside the chain: exit 2" [ "$RC" -eq 2 ]

echo "an empty dump stops the upgrade"
SETUP=('touch "$STATE/dump_empty"')
run 2025.2.4
check "exit 1, nothing recreated" bash -c '[ "$1" -eq 1 ] && [ ! -f "$2/ups" ] && grep -q "pg_dump failed or wrote nothing" <<<"$3"' _ "$RC" "$STATE" "$OUT"

echo "a release that never comes up"
export STUB_STUCK_AT=2025.8.6
run 2025.2.4
unset STUB_STUCK_AT
check "exit 1" [ "$RC" -eq 1 ]
check "stops at that release" bash -c '[ "$(tail -n1 "$1/ups")" = 2025.8.6 ] && [ "$(wc -l < "$1/ups")" -eq 3 ]' _ "$STATE"
check "prints the restore steps with the old tag and the dump" \
    bash -c 'grep -q "pg_restore -U authentik -d authentik --no-owner < .*authentik-2025.2.4.dump" <<<"$1" && grep -q "set AUTHENTIK_TAG=2025.2.4" <<<"$1"' _ "$OUT"

echo "bad argument"
run 2025.2.4 --nope
check "exit 2 with usage" bash -c '[ "$1" -eq 2 ] && grep -q usage <<<"$2"' _ "$RC" "$OUT"

echo ""
echo "$PASSES passed, $FAILS failed"
[ "$FAILS" = 0 ]
