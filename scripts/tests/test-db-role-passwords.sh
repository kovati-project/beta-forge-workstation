#!/usr/bin/env bash
# Stale Postgres role passwords (#475): healthcheck.sh and predeploy-check.sh
# report them, `init-secrets.sh --sync-db-role-passwords` repairs them. Runs the
# real scripts from a scratch copy of the repo against a fake `docker`, whose
# `exec` runs the given command with a fake `psql` / `hostname`, so the probe
# script that goes into the container runs too. Roles are files.
# What it can NOT prove: that a real Postgres accepts the SQL and that its
# pg_hba.conf asks for a password on the container's network address.
#
# Usage: bash scripts/tests/test-db-role-passwords.sh   (exit 0 = all passed)
set -uo pipefail
REAL="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP="$(mktemp -d)" || exit 1
trap 'rm -rf "$TMP"' EXIT
PASS=0; FAIL=0
out="" rc=0
check() { if eval "$2"; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "FAIL: $1"; echo "$out"; fi; }

R="$TMP/repo"; BIN="$TMP/bin"; IN="$TMP/incontainer"; DB="$TMP/db"; LOG="$TMP/argv.log"
mkdir -p "$R/scripts" "$R/docker" "$R/configs/postgres" "$BIN" "$IN"
cp "$REAL"/scripts/{init-secrets,healthcheck,predeploy-check}.sh "$R/scripts/"
cp -R "$REAL/scripts/lib" "$R/scripts/"
cp "$REAL"/docker/compose.*.yml "$REAL/docker/.env.example" "$R/docker/"

LF=lfpassword0000000000; N8=n8npassword000000000; DF=difypassword00000000
SECRETS="$LF|$N8|$DF|oldpassword"

# docker: STUB_RUNNING / STUB_STOPPED name containers; every argv is logged
cat > "$BIN/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
case "$1" in
  info) [ -z "${STUB_NO_DOCKER:-}" ] || exit 1 ;;
  version) echo 28.0.1 ;;
  inspect)
    c=${!#}
    [[ " $STUB_RUNNING " == *" $c "* ]] && { echo true; exit 0; }
    [[ " ${STUB_STOPPED:-} " == *" $c "* ]] && { echo false; exit 0; }
    echo "Error: No such object: $c" >&2; exit 1 ;;
  exec)
    [ "$2" = -i ] || exit 0          # pg_isready and friends
    c=$3; shift 3
    CONTAINER=$c PATH="$STUB_INCONTAINER:$PATH" exec "$@" ;;
  compose) echo '{}' ;;
  *) exit 0 ;;
esac
STUB
printf '#!/bin/sh\necho "127.0.0.1 ::1 172.18.0.5"\n' > "$IN/hostname"
# psql: with -h it is a login (PGPASSWORD against the role file), without it the
# admin session that reads its statements from stdin.
cat > "$IN/psql" <<'STUB'
#!/usr/bin/env bash
echo "psql $CONTAINER $*" >> "$STUB_LOG"
host="" user="" role=""
while [ $# -gt 0 ]; do
  case "$1" in
    -h) host=$2; shift 2 ;;
    -U) user=$2; shift 2 ;;
    -v) case "$2" in role=*) role=${2#role=} ;; esac; shift 2 ;;
    *) shift ;;
  esac
done
file="$STUB_DB/$CONTAINER/${role:-$user}"
if [ -n "$host" ]; then
  [ "$host" = 172.18.0.5 ] || { echo "not the network address: $host" >&2; exit 2; }
  [ "${PGREQUIREAUTH:-}" = password,md5,scram-sha-256 ] || { echo "PGREQUIREAUTH not set" >&2; exit 2; }
  case "${STUB_LOGIN:-}" in
    noauth) echo 'psql: error: authentication method requirement "password,md5,scram-sha-256" failed: server did not complete authentication' >&2; exit 2 ;;
    down)   echo 'psql: error: connection to server failed: Connection refused' >&2; exit 2 ;;
  esac
  [ -f "$file" ] && [ "$(cat "$file")" = "$PGPASSWORD" ] && { echo 1; exit 0; }
  echo "psql: error: FATAL:  password authentication failed for user \"$user\"" >&2; exit 2
fi
sql=$(cat)
case "$sql" in
  *"SELECT format("*)
    [ -z "${STUB_HASH_FAIL:-}" ] || exit 2
    [ -f "$file" ] && echo "ALTER ROLE $role PASSWORD 'SCRAM-SHA-256\$hash-of-$role';"
    exit 0 ;;
  *'ALTER ROLE :"role"'*)
    echo "alter $CONTAINER $role" >> "$STUB_LOG"
    grep -qx "SET log_statement = 'none';" <<<"$sql" || exit 9
    grep -qx "SET log_min_error_statement = 'panic';" <<<"$sql" || exit 9
    # like a real psql error, echo the statement back
    [ "${STUB_ALTER_FAIL:-}" != "$role" ] || { echo "ERROR: $sql" >&2; exit 3; }
    sed -n "s/^\\\\set pw '\(.*\)'\$/\1/p" <<<"$sql" | tr -d '\n' > "$file"
    exit 0 ;;
esac
exit 99
STUB
printf '#!/bin/sh\nexit 7\n' > "$BIN/curl"          # healthcheck: only the DB lines matter here
printf '#!/bin/sh\nexit 0\n' > "$BIN/nvidia-smi"
real_mktemp="$(command -v mktemp)"
cat > "$BIN/mktemp" <<STUB
#!/bin/sh
case "\$*" in *postgres-roles*) [ -z "\${STUB_MKTEMP_FAIL:-}" ] || exit 1 ;; esac
exec "$real_mktemp" "\$@"
STUB
chmod +x "$BIN"/* "$IN"/*

write_env() {
    printf 'LANGFUSE_DB_PASSWORD=%s\nN8N_DB_PASSWORD=%s\nDIFY_DB_PASSWORD=%s\n' "$LF" "$N8" "$DF" > "$R/docker/.env"
}
# roles STATE STATE STATE STATE (ok|stale) for, in this order:
# postgres/langfuse postgres/n8n postgres/dify dify-db/dify
roles() {
    rm -rf "$DB"; mkdir -p "$DB/postgres" "$DB/dify-db"
    local f v i=1
    for f in postgres/langfuse postgres/n8n postgres/dify dify-db/dify; do
        case $i in 1) v=$LF ;; 2) v=$N8 ;; *) v=$DF ;; esac
        [ "${!i}" = ok ] || v=oldpassword
        printf '%s' "$v" > "$DB/$f"; i=$((i+1))
    done
    rm -f "$R"/docker/postgres-roles.bak-*
    : > "$LOG"
    write_env
}
role() { cat "$DB/$1"; }
# run SCRIPT [VAR=val...] [-- args]
run() {
    local script=$1; shift
    local -a env=(PATH="$BIN:$PATH" STUB_LOG="$LOG" STUB_DB="$DB" STUB_INCONTAINER="$IN"
                  STUB_RUNNING="postgres dify-db" DISABLED_SERVICES= WORKSTATION_HOST=test.invalid)
    while [ $# -gt 0 ] && [ "$1" != -- ]; do env+=("$1"); shift; done
    [ $# -eq 0 ] || shift
    out="$(env "${env[@]}" bash "$R/scripts/$script" "$@" 2>&1)"; rc=$?
}
sync_roles() { run init-secrets.sh "$@" -- --sync-db-role-passwords; }
said() { grep -qE -- "$1" <<<"$out"; }
backups() { find "$R/docker" -name 'postgres-roles.bak-*.sql' | LC_ALL=C sort; }
altered() { grep -c '^alter ' "$LOG"; }
no_secrets() { ! grep -qE "$SECRETS" <<<"$out" && ! grep -qE "$SECRETS" "$LOG"; }

echo "-- everything matches"
roles ok ok ok ok
run healthcheck.sh
check "healthcheck: four roles accept" '[ "$(grep -cE "DB role .* accepts " <<<"$out")" = 4 ]'
check "healthcheck: no fix hint"        '! said "sync-db-role-passwords"'
check "healthcheck: no secrets"         'no_secrets'
run predeploy-check.sh
check "predeploy: exit 0"               '[ "$rc" = 0 ]'
check "predeploy: no STALE"             '! said STALE && said "ok +postgres/langfuse"'
sync_roles
check "sync: exit 0"                    '[ "$rc" = 0 ]'
check "sync: no backup, no ALTER"       '[ -z "$(backups)" ] && [ "$(altered)" = 0 ]'

echo "-- stale roles are reported"
roles stale stale ok stale
run healthcheck.sh
check "healthcheck: exit non-zero"            '[ "$rc" != 0 ]'
check "healthcheck: langfuse fails"           'said "✗.*DB role langfuse .*LANGFUSE_DB_PASSWORD does not authenticate"'
check "healthcheck: unused n8n only warns"    'said "⚠.*DB role n8n .*no service uses it"'
check "healthcheck: dify-db fails"            'said "✗.*DB role dify \(dify-db\)"'
check "healthcheck: fix named"                'said "init-secrets.sh --sync-db-role-passwords"'
check "healthcheck: no secrets"               'no_secrets'
run predeploy-check.sh
check "predeploy: exit 1"                     '[ "$rc" = 1 ]'
check "predeploy: langfuse STALE"             'said "STALE +postgres/langfuse"'
check "predeploy: shared dify ok"             'said "ok +postgres/dify$"'
check "predeploy: no secrets"                 'no_secrets'
check "checks change nothing"                 '[ "$(altered)" = 0 ] && [ "$(role postgres/langfuse)" = oldpassword ]'

echo "-- sync repairs them"
sync_roles
check "sync: exit 0"                          '[ "$rc" = 0 ]'
check "sync: langfuse, n8n, dify-db set"      '[ "$(role postgres/langfuse)" = $LF ] && [ "$(role postgres/n8n)" = $N8 ] && [ "$(role dify-db/dify)" = $DF ]'
check "sync: only those three"                '[ "$(altered)" = 3 ]'
pg=$(backups | grep -- -postgres-); dd=$(backups | grep -- -dify-db-)
check "sync: one backup per database"         '[ "$(backups | wc -l)" = 2 ] && [ -f "$pg" ] && [ -f "$dd" ]'
check "sync: backups are 0600"                '[ "$(stat -c %a "$pg" "$dd" | tr "\n" " ")" = "600 600 " ]'
check "sync: postgres backup holds its two"   '[ "$(grep -c "^ALTER ROLE" "$pg")" = 2 ] && grep -q "hash-of-langfuse" "$pg" && grep -q "hash-of-n8n" "$pg"'
check "sync: dify-db backup restores as dify" 'grep -q "docker exec -i dify-db psql -U dify " "$dd"'
check "sync: hashes are not printed"          '! said "SCRAM-SHA-256|hash-of-"'
check "sync: names how to apply"              'said "compose.storage.yml up -d --no-deps langfuse" && said "compose.agentic.yml up -d --no-deps dify-api"'
check "sync: docker/.env untouched"           '[ "$(grep -c . "$R/docker/.env")" = 3 ]'
check "sync: no secrets in output or argv"    'no_secrets'
before=$(backups)
sync_roles
check "sync again: exit 0, nothing to do"     '[ "$rc" = 0 ] && [ "$(backups)" = "$before" ] && ! said "up -d"'

echo "-- roles nothing logs in with, and opted-out services"
roles ok stale stale ok
run predeploy-check.sh
check "unused stale: predeploy exit 0"        '[ "$rc" = 0 ] && said "STALE +postgres/n8n.*no service uses it"'
roles stale ok ok ok
run predeploy-check.sh DISABLED_SERVICES=langfuse
check "disabled langfuse: predeploy exit 0"   '[ "$rc" = 0 ] && said "STALE +postgres/langfuse"'
run healthcheck.sh DISABLED_SERVICES=langfuse
check "disabled langfuse: healthcheck warns"  'said "⚠.*DB role langfuse" && ! said "✗.*DB role langfuse"'

echo "-- opted out by a line in the env file, nothing exported"
# run_unexported SCRIPT [-- args]: as run, with DISABLED_SERVICES unset
run_unexported() {
    local script=$1; shift
    [ $# -eq 0 ] || shift
    out="$(env -u DISABLED_SERVICES PATH="$BIN:$PATH" STUB_LOG="$LOG" STUB_DB="$DB" STUB_INCONTAINER="$IN" \
           STUB_RUNNING="postgres dify-db" WORKSTATION_HOST=test.invalid bash "$R/scripts/$script" "$@" 2>&1)"; rc=$?
}
roles stale ok ok ok
cp "$R/docker/.env" "$TMP/other.env"
echo DISABLED_SERVICES=langfuse >> "$TMP/other.env"
run_unexported predeploy-check.sh -- --env-file "$TMP/other.env"
check "--env-file opts out: predeploy exit 0"      '[ "$rc" = 0 ] && said "STALE +postgres/langfuse.*no service uses it"'
echo DISABLED_SERVICES=langfuse >> "$R/docker/.env"
run_unexported predeploy-check.sh
check "docker/.env opts out: predeploy exit 0"     '[ "$rc" = 0 ] && said "STALE +postgres/langfuse.*no service uses it"'
run_unexported healthcheck.sh
check "docker/.env opts out: healthcheck warns"    'said "⚠.*DB role langfuse" && ! said "✗.*DB role langfuse"'
write_env
cp "$R/docker/.env" "$TMP/other.env"
echo DISABLED_SERVICES=langfuse >> "$R/docker/.env"
run_unexported predeploy-check.sh -- --env-file "$TMP/other.env"
check "--env-file wins over docker/.env"           '[ "$rc" = 1 ] && ! said "no service uses it"'

echo "-- nothing is changed without a saved hash"
roles stale stale ok ok
sync_roles STUB_HASH_FAIL=1
check "hash read fails: exit 1, unchanged"    '[ "$rc" = 1 ] && [ "$(altered)" = 0 ] && [ -z "$(backups)" ]'
sync_roles STUB_MKTEMP_FAIL=1
check "backup file fails: exit 1, unchanged"  '[ "$rc" = 1 ] && [ "$(altered)" = 0 ]'
check "backup file fails: says so"            'said "nothing changed in postgres"'

# The checks are strings that check() evals.
# shellcheck disable=SC2016
{
echo "-- a password that is not there cannot be tested"
roles ok ok ok ok
sed -i '/^LANGFUSE_DB_PASSWORD=/d' "$R/docker/.env"
run predeploy-check.sh
check "no LANGFUSE key: predeploy fails, not tested" '[ "$rc" = 1 ] && said "NOT-CHECKED +postgres/langfuse: LANGFUSE_DB_PASSWORD is not set"'

echo "-- a database that is stopped or not there"
roles ok ok ok stale
run predeploy-check.sh STUB_RUNNING=postgres
check "dify-db absent: predeploy skips, exit 0"  '[ "$rc" = 0 ] && said "skipped +dify-db/dify .*absent"'
run predeploy-check.sh STUB_RUNNING=postgres STUB_STOPPED=dify-db
check "dify-db stopped: predeploy skips, exit 0" '[ "$rc" = 0 ] && said "skipped +dify-db/dify .*stopped"'
}

echo "-- failures"
roles stale stale ok ok
rm "$DB/postgres/n8n"
sync_roles
check "missing role: exit 1, others set"      '[ "$rc" = 1 ] && said "has no role n8n" && [ "$(role postgres/langfuse)" = $LF ] && [ ! -e "$DB/postgres/n8n" ]'
roles stale stale ok ok
sync_roles STUB_ALTER_FAIL=langfuse
check "ALTER fails: exit 1, next still set"   '[ "$rc" = 1 ] && said "ALTER ROLE langfuse failed" && [ "$(role postgres/n8n)" = $N8 ]'
check "ALTER fails: psql output dropped"      'no_secrets'
# The checks are strings that check() evals.
# shellcheck disable=SC2016
for login in noauth down; do
    roles stale ok ok ok
    sync_roles STUB_LOGIN=$login
    check "login $login: exit 1, unchanged"   '[ "$rc" = 1 ] && [ "$(altered)" = 0 ] && said "not tested" && no_secrets'
    run predeploy-check.sh STUB_LOGIN=$login
    check "login $login: predeploy fails, not tested" '[ "$rc" = 1 ] && said "NOT-CHECKED +postgres/langfuse: not tested" && said "not tested is no pass" && no_secrets'
    check "login $login: predeploy, unused role stays unknown" 'said "unknown +postgres/n8n: not tested.*no service uses it"'
    run predeploy-check.sh STUB_LOGIN=$login DISABLED_SERVICES=langfuse,dify-api
    check "login $login: predeploy, roles of opted-out services pass" '[ "$rc" = 0 ] && ! said NOT-CHECKED && said "unknown +postgres/langfuse.*no service uses it"'
    run healthcheck.sh STUB_LOGIN=$login
    check "login $login: healthcheck warns"   'said "⚠.*DB role langfuse.*not tested" && ! said "✗.*DB role"'
done

echo "-- values in docker/.env"
roles stale ok ok ok
# shellcheck disable=SC2016
printf 'LANGFUSE_DB_PASSWORD=abc${OTHER}defghijklmnop\n' >> "$R/docker/.env"
sync_roles
check "\$ in value: refused, not printed"     '[ "$rc" = 1 ] && [ "$(altered)" = 0 ] && said "has characters other than" && ! said "defghijklmnop"'
printf 'LANGFUSE_DB_PASSWORD=shortone\n' >> "$R/docker/.env"
sync_roles
check "short value: refused"                  '[ "$rc" = 1 ] && [ "$(altered)" = 0 ] && said "shorter than 16" && ! said shortone'
# the last definition wins, in any form compose takes
for line in "LANGFUSE_DB_PASSWORD=\"$LF\"" "LANGFUSE_DB_PASSWORD='$LF' # note" \
            "export LANGFUSE_DB_PASSWORD = $LF   # note" "LANGFUSE_DB_PASSWORD=$LF"$'\r'; do
    roles stale ok ok ok
    printf 'LANGFUSE_DB_PASSWORD=decoy000000000000000\n%s\n' "$line" > "$R/docker/.env"
    printf 'N8N_DB_PASSWORD=%s\nDIFY_DB_PASSWORD=%s\n' "$N8" "$DF" >> "$R/docker/.env"
    sync_roles
    check "parsed: $(printf '%q' "${line//$LF/VALUE}")" '[ "$rc" = 0 ] && [ "$(role postgres/langfuse)" = $LF ]'
done
roles ok stale ok ok
sed -i '/^N8N_DB_PASSWORD=/d' "$R/docker/.env"
sync_roles
check "no N8N key: skipped, exit 0"           '[ "$rc" = 0 ] && said "N8N_DB_PASSWORD is not set" && [ "$(altered)" = 0 ]'
sed -i '/^LANGFUSE_DB_PASSWORD=/d' "$R/docker/.env"
sync_roles
check "no LANGFUSE key: exit 1"               '[ "$rc" = 1 ] && said "LANGFUSE_DB_PASSWORD is not set"'
rm "$R/docker/.env"
sync_roles
check "no docker/.env: exit 1"                '[ "$rc" = 1 ] && [ "$(altered)" = 0 ]'
run healthcheck.sh
check "no docker/.env: healthcheck warns"     'said "⚠.*DB role langfuse.*not readable" && ! said "✗.*DB role"'

echo "-- containers"
roles stale ok ok ok
sync_roles STUB_NO_DOCKER=1
check "docker unreachable: says so"           '[ "$rc" = 1 ] && said "cannot reach docker" && [ "$(altered)" = 0 ]'
roles ok ok ok stale
sync_roles STUB_RUNNING=postgres
check "dify-db not deployed: skipped"         '[ "$rc" = 0 ] && said "dify-db is not deployed"'
sync_roles STUB_RUNNING=postgres STUB_STOPPED=dify-db
check "dify-db stopped: warned"               '[ "$rc" = 0 ] && said "dify-db is stopped" && [ "$(role dify-db/dify)" = oldpassword ]'
sync_roles STUB_RUNNING=dify-db
check "postgres absent: exit 1, dify-db done" '[ "$rc" = 1 ] && said "container postgres is absent" && [ "$(role dify-db/dify)" = $DF ]'

echo "-- a value that cannot be read is not an unset one"
roles stale stale ok ok
cp "$R/docker/.env" "$TMP/before"
# a sed that fails only on the value read of N8N_DB_PASSWORD (env_file_value returns 2)
mkdir -p "$TMP/badsed"
cat > "$TMP/badsed/sed" <<STUB
#!/usr/bin/env bash
[[ "\$*" != *N8N_DB_PASSWORD*'/=/p'* ]] || exit 1
exec "$(command -v sed)" "\$@"
STUB
chmod +x "$TMP/badsed/sed"
unread="not tested: could not read N8N_DB_PASSWORD from docker/.env"
sync_roles PATH="$TMP/badsed:$BIN:$PATH"
check "sync: says so, fails, does not skip it as unset" \
    '[ "$rc" = 1 ] && said "n8n: $unread - left unchanged" && ! said "N8N_DB_PASSWORD is not set|skipped"'
check "sync: the other role is still set"     '[ "$(role postgres/langfuse)" = $LF ] && [ "$(role postgres/n8n)" = oldpassword ]'
run predeploy-check.sh PATH="$TMP/badsed:$BIN:$PATH"
check "predeploy: unknown, not unset"         'said "unknown +postgres/n8n: $unread" && ! said "N8N_DB_PASSWORD is not set"'
run healthcheck.sh PATH="$TMP/badsed:$BIN:$PATH"
check "healthcheck: warns, not unset"         'said "⚠.*DB role n8n.*$unread" && ! said "N8N_DB_PASSWORD is not set"'

echo "-- an unfinished write of docker/.env"
roles stale ok ok ok
cp "$R/docker/.env" "$R/docker/.env.bak-write-abc123"
head -c 45 "$R/docker/.env.bak-write-abc123" > "$R/docker/.env"   # cut inside a password
sync_roles
check "sync: refuses, no role is set from a cut value" \
    '[ "$rc" = 1 ] && [ "$(altered)" = 0 ] && [ -z "$(backups)" ] && said "did not finish" && no_secrets'
run healthcheck.sh
check "healthcheck: read-only, warns and still reports the roles" 'said "DB role langfuse" && said "did not finish"'
run predeploy-check.sh
check "predeploy: read-only, fails and still reports the roles"   '[ "$rc" = 1 ] && said "postgres/langfuse" && said "UNFINISHED WRITE"'
check "...the copy is still there"                                '[ -f "$R/docker/.env.bak-write-abc123" ]'
rm "$R/docker/.env.bak-write-abc123"

echo "-- the role list matches the loadout manager's"
out="$(python3 - "$REAL/loadout-manager/config.py" "$REAL/scripts/lib/db-roles.sh" 2>&1 <<'PY'
import ast, re, sys
tree = ast.parse(open(sys.argv[1]).read())
managed = None
for node in tree.body:
    targets = getattr(node, "targets", None) or [getattr(node, "target", None)]
    if any(getattr(t, "id", "") == "MANAGED_SECRETS" for t in targets):
        managed = node.value
want = set()
for key, spec in zip(managed.keys, managed.values):
    if key.value in ("LANGFUSE_DB_PASSWORD", "N8N_DB_PASSWORD", "DIFY_DB_PASSWORD"):
        fields = {k.value: v for k, v in zip(spec.keys, spec.values)}
        want |= {(c, a, r, key.value) for c, a, _db, r in ast.literal_eval(fields["db_roles"])}
rows = re.search(r'DB_ROLE_ROWS="([^"]*)"', open(sys.argv[2]).read()).group(1)
got = {tuple(line.split()[:4]) for line in rows.splitlines()}
if want != got:
    sys.exit(f"config.py: {sorted(want)}\ndb-roles.sh: {sorted(got)}")
PY
)"; rc=$?
check "DB_ROLE_ROWS matches MANAGED_SECRETS"  '[ "$rc" = 0 ]'

echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
