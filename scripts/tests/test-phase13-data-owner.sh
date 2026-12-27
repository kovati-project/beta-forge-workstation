#!/usr/bin/env bash
# deploy-phase13.sh gives Authentik's empty media and template directories to the
# image's uid (1000), so the server can write uploads on a fresh host. A directory
# with files keeps its owner, and the database directories are never re-owned.
#
# The script runs in a throwaway repo, with /data rewritten into it, against stub
# `docker`, `sudo` and `caddy`. `sudo` only logs chown; nothing changes an owner.
# The run stops at the database start (the docker stub fails `compose`), which is
# after the directory block.
#
# Usage: bash scripts/tests/test-phase13-data-owner.sh   (exit 0 = all passed)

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
    if "$@"; then pass "$desc"; else fail "$desc"; sed 's/^/       /' <<<"${OUT:-}" | tail -8; fi
}

REPO="$WORK/repo"
STUB="$WORK/bin"
LOG="$WORK/calls.log"
DATA="$WORK/data/authentik"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$STUB"
cp "$ROOT/scripts/deploy-phase13.sh" "$REPO/scripts/"
sed -i "s#/data/#$WORK/data/#g" "$REPO/scripts/deploy-phase13.sh"
cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
cp "$ROOT/docker/compose.auth.yml" "$REPO/docker/"
printf 'AUTHENTIK_PG_PASSWORD=a\nAUTHENTIK_REDIS_PASSWORD=b\nAUTHENTIK_SECRET_KEY=c\n' > "$REPO/docker/.env"

printf '#!/usr/bin/env bash\n[[ "$1" == compose ]] && exit 1\nexit 0\n' > "$STUB/docker"
# sudo: logs everything; runs mkdir, chmod and find (all inside $WORK). `stat`
# answers STUB_OWNER, so the result does not depend on who runs the test.
cat > "$STUB/sudo" <<'STUBEOF'
#!/usr/bin/env bash
echo "sudo $*" >> "$LOG"
case "$1" in
    mkdir|chmod|find) exec "$@" ;;
    stat) echo "${STUB_OWNER:-0}" ;;
esac
exit 0
STUBEOF
for s in caddy sleep; do printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/$s"; done
chmod +x "$STUB"/*
export LOG

run() { # run [VAR=value ...]: sets OUT
    : > "$LOG"
    OUT=$(env PATH="$STUB:$PATH" DB_WAIT_TIMEOUT=1 "$@" timeout 60 \
          bash "$REPO/scripts/deploy-phase13.sh" 2>&1 </dev/null)
}
chowns() { grep '^sudo chown' "$LOG" | sed "s#$DATA#DATA#" | sort | tr '\n' ';'; }
chowned() { [[ "$(chowns)" == "$1" ]]; }
warns() { grep -qF "WARNING: $DATA/$1 has files and is not owned by uid 1000" <<<"$OUT"; }
no_warning() { ! grep -qF 'is not owned by uid 1000' <<<"$OUT"; }
MEDIA='sudo chown 1000:1000 DATA/media;'
TEMPLATES='sudo chown 1000:1000 DATA/custom-templates;'

echo "fresh host"
run
check "media and custom-templates are created"   test -d "$DATA/media" -a -d "$DATA/custom-templates"
check "both, and nothing else, go to 1000:1000"  chowned "$TEMPLATES$MEDIA"

echo "existing empty directories"
run
check "are re-owned on a re-run too"             chowned "$TEMPLATES$MEDIA"

echo "a directory with files"
mkdir "$DATA/media/public"
: > "$DATA/postgres/PG_VERSION"
run
check "keeps its owner"                          chowned "$TEMPLATES"
check "and is warned about, owned by root"       warns media
run DEPLOY_WARNINGS_FILE="$WORK/warnings"
check "and noted for deploy-all.sh"              grep -qF "$DATA/media has files and is not owned by uid 1000" "$WORK/warnings"
check "with the runbook entry named"             grep -qF 'Authentik cannot save uploads or read custom templates' <<<"$OUT"
check "which the runbook has"                    grep -qF '**Authentik cannot save uploads or read custom templates:**' "$ROOT/docs/troubleshooting-runbook.md"
: > "$DATA/custom-templates/.hidden"
run
check "a hidden file counts"                     chowned ""
check "custom-templates is warned about too"     warns custom-templates
run STUB_OWNER=1000
check "owned by uid 1000: no warning"            no_warning

echo "a symlinked directory"
rm -rf "${DATA:?}/media"
mkdir "$WORK/disk"
: > "$WORK/disk/icon.png"
ln -s "$WORK/disk" "$DATA/media"
run
check "with files behind it: left alone"         chowned ""
rm "$WORK/disk/icon.png"
run
check "empty behind it: re-owned"                chowned "$MEDIA"

echo
echo "passed: $PASSES  failed: $FAILS"
[[ "$FAILS" -eq 0 ]]
