#!/usr/bin/env bash
# deploy-phase13.sh: Caddy is reloaded whenever it was already running, and what
# Caddy says about a bad config, a failed reload or `caddy trust` is shown.
# validate-phase13.sh and security-hardening-audit.sh: the local CA is looked for
# where the container keeps it, SSH password login is read as sshd reads it
# (scripts/lib/ssh-access.sh, scripts/lib/caddy-ca.sh), and compose files that do
# not render are not reported as valid. docs/configuration.md lists the scripts'
# waiting times.
#
# The scripts run in a throwaway repo, with /data and /var/log rewritten into it,
# against stub `docker`, `sudo`, `caddy`, `curl` and `sleep`. Nothing touches
# Docker, sshd, the firewall or an owner of a file. The checks of unreadable files
# are skipped when run as root.
#
# Usage: bash scripts/tests/test-phase13-checks.sh   (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'chmod -R u+rwx "$WORK"; rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; sed 's/^/       /' <<<"${OUT:-}" | tail -12; fi
}
says()      { grep -qF -- "$1" <<<"$OUT"; }
lacks()     { ! grep -qF -- "$1" <<<"$OUT"; }
rc_is()     { [[ "$RC" -eq "$1" ]]; }
log_has()   { grep -qF -- "$1" "$LOG"; }
log_lacks() { ! grep -qF -- "$1" "$LOG"; }

# ── throwaway repo ────────────────────────────────────────────────────────────
REPO="$WORK/repo"
STUB="$WORK/bin"
LOG="$WORK/calls.log"
SSH="$WORK/ssh"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/configs/caddy" "$STUB" "$SSH/sshd_config.d" \
    "$WORK/as-root" "$WORK/home/.local/share/caddy/pki/authorities/local"
for s in deploy-phase13 validate-phase13 security-hardening-audit; do
    sed "s#/data/#$WORK/data/#g; s#/var/log/#$WORK/log/#g" "$ROOT/scripts/$s.sh" > "$REPO/scripts/$s.sh"
done
cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
[[ ! -f "$REPO/scripts/lib/caddy-ca.sh" ]] || sed -i "s#/data/#$WORK/data/#g" "$REPO/scripts/lib/caddy-ca.sh"
cp "$ROOT"/docker/compose.*.yml "$REPO/docker/"
cp "$ROOT/configs/caddy/Caddyfile.security" "$REPO/configs/caddy/"
cp "$ROOT/.gitignore" "$REPO/"
printf 'AUTHENTIK_PG_PASSWORD=a\nAUTHENTIK_REDIS_PASSWORD=b\nAUTHENTIK_SECRET_KEY=c\n' > "$REPO/docker/.env"
chmod 600 "$REPO/docker/.env"
# where the CA used to be looked for: it must not count
: > "$WORK/home/.local/share/caddy/pki/authorities/local/root.crt"

# ── stubs ─────────────────────────────────────────────────────────────────────
# docker. STUB_PS: running containers. STUB_INVALID=1: `caddy validate` fails.
# STUB_RELOAD_FAILS=n: the first n `caddy reload` fail. STUB_BAD_COMPOSE: compose
# files that do not render. Everything compose prints holds a fake secret.
cat > "$STUB/docker" <<'STUBEOF'
#!/usr/bin/env bash
echo "docker $*" >> "$LOG"
case "$1" in
    run)
        [[ -z "${STUB_INVALID:-}" ]] && exit 0
        echo '{"level":"info","msg":"using config"}' >&2
        echo "Error: adapting config: /etc/caddy/Caddyfile:7: unrecognized directive: bogus" >&2
        exit 1 ;;
    exec)
        [[ "$*" == "exec caddy caddy reload"* ]] || exit 0
        (( $(grep -c '^docker exec caddy caddy reload' "$LOG") > ${STUB_RELOAD_FAILS:-0} )) && exit 0
        echo "Error: sending configuration to instance: listen tcp :443: address already in use" >&2
        exit 1 ;;
    ps) for n in ${STUB_PS:-}; do echo "$n"; done ;;
    version) echo 29.10.2 ;;
    inspect)
        case "$*" in
            *State.Restarting*) echo "healthy true false t0" ;;
            *) exit 1 ;;     # no container of another project
        esac ;;
    compose)
        file=""; prev=""
        for a in "$@"; do [[ "$prev" == -f ]] && file=$a; prev=$a; done
        case " $* " in
            *" config --services "*)
                awk '/^services:/ {s=1; next} /^[a-z]/ {s=0}
                     s && /^  [a-z0-9-]+:[ ]*$/ {n=$1; sub(/:$/, "", n); print n}' "$file" ;;
            *" config "*)
                echo "      PASSWORD: fake-rendered-value"
                if [[ " ${STUB_BAD_COMPOSE:-} " == *" ${file##*/} "* ]]; then
                    echo "invalid value fake-error-value" >&2
                    exit 1
                fi ;;
        esac ;;
esac
exit 0
STUBEOF
# sudo. `-n` fails with STUB_NO_SUDO=1. What root would see: STUB_ROOT_CA=1 the CA
# file, $STUB_AS_ROOT/<name> the content of an unreadable ssh file, STUB_SSHD_T
# the output of `sshd -T` (empty: sshd -T fails).
cat > "$STUB/sudo" <<'STUBEOF'
#!/usr/bin/env bash
echo "sudo $*" >> "$LOG"
if [[ "$1" == -n ]]; then
    shift
    [[ -z "${STUB_NO_SUDO:-}" ]] || exit 1
fi
case "$1" in
    mkdir|chmod|cp|cmp|rmdir|find) exec "$@" ;;
    stat) echo 1000 ;;
    test) [[ -n "${STUB_ROOT_CA:-}" ]] || exit 1 ;;
    cat) cat -- "$STUB_AS_ROOT/${!###*/}" 2>/dev/null || exit 1 ;;
    sshd) [[ -n "${STUB_SSHD_T:-}" ]] || exit 1; printf '%b' "$STUB_SSHD_T" ;;
esac
exit 0
STUBEOF
cat > "$STUB/caddy" <<'STUBEOF'
#!/usr/bin/env bash
if [[ -n "${STUB_TRUST_FAIL:-}" ]]; then
    echo "Error: performing request: dial tcp 127.0.0.1:2019: connect: connection refused" >&2
    exit 1
fi
echo "root certificate is already trusted by system"
STUBEOF
for s in curl sleep; do printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/$s"; done
chmod +x "$STUB"/*
export LOG

run() { # run <script> [VAR=value ...]: sets OUT and RC
    local script=$1
    shift
    : > "$LOG"
    OUT=$(env PATH="$STUB:$PATH" HOME="$WORK/home" SSHD_CONFIG="$SSH/sshd_config" \
          STUB_AS_ROOT="$WORK/as-root" DB_WAIT_TIMEOUT=1 "$@" \
          timeout 60 bash "$REPO/scripts/$script" 2>&1 </dev/null)
    RC=$?
}

# ── deploy-phase13.sh: Caddy ──────────────────────────────────────────────────
UP='compose -f '"$REPO"'/docker/compose.caddy.yml up -d'
RELOAD='exec caddy caddy reload'
DEPLOYED="$WORK/data/caddy/Caddyfile"
SRC="$REPO/configs/caddy/Caddyfile.security"
AUTH="authentik authentik-worker authentik-postgres authentik-redis"

echo "deploy: first run"
run deploy-phase13.sh STUB_PS="$AUTH"
check "succeeds and copies the Caddyfile"          cmp -s "$SRC" "$DEPLOYED"
check "...exit 0"                                  rc_is 0
check "Caddy was not running: no reload"           log_lacks "$RELOAD"

echo "deploy: a failed reload, then a second run"
echo "# changed" >> "$SRC"
run deploy-phase13.sh STUB_PS="$AUTH caddy" STUB_RELOAD_FAILS=9 DEPLOY_WARNINGS_FILE="$WORK/warnings"
check "the phase still succeeds"                   rc_is 0
check "the failed reload is noted"                 grep -q "Caddy reload failed" "$WORK/warnings"
check "Caddy's reason is shown"                    says 'listen tcp :443: address already in use'
check "...after a few tries, not for ever"         test "$(grep -c "$RELOAD" "$LOG")" -eq 3
run deploy-phase13.sh STUB_PS="$AUTH caddy"
check "second run: the file is already up to date" says 'already up to date'
check "...and Caddy is reloaded all the same"      log_has "$RELOAD"
check "...and says so"                             says 'Caddy configuration reloaded'

echo "deploy: a reload that works on the second try"
run deploy-phase13.sh STUB_PS="$AUTH caddy" STUB_RELOAD_FAILS=1
check "counts as reloaded"                         says 'Caddy configuration reloaded'
check "...without a warning"                       lacks 'Caddy reload failed'

echo "deploy: a Caddyfile that does not validate"
cp "$DEPLOYED" "$WORK/deployed.kept"
echo "bogus" >> "$SRC"
run deploy-phase13.sh STUB_PS="$AUTH caddy" STUB_INVALID=1
check "fails"                                      rc_is 1
check "with Caddy's reason"                        says 'Caddyfile:7: unrecognized directive: bogus'
check "nothing is deployed"                        cmp -s "$WORK/deployed.kept" "$DEPLOYED"
check "...and Caddy is left alone"                 log_lacks "$UP"
# Caddy's messages can be shown only while the file holds no secret to quote
check "the Caddyfile holds no password or environment placeholder" \
    bash -c '! grep -Eq "\{[$]|\{env\.|basic_?auth" "$0"' "$ROOT/configs/caddy/Caddyfile.security"

echo "deploy: caddy trust"
run deploy-phase13.sh STUB_PS="$AUTH"
check "success is reported as what it is"          says 'caddy trust succeeded'
check "...with what caddy said"                    says 'root certificate is already trusted by system'
check "...and no certificate is called generated"  lacks 'certificate generated'
run deploy-phase13.sh STUB_PS="$AUTH" STUB_TRUST_FAIL=1
check "a failure does not stop the phase"          rc_is 0
check "...is said"                                 says 'caddy trust failed'
check "...with the reason"                         says 'connect: connection refused'
check "...and no success is claimed"               lacks 'certificate generated'
check "the container's CA is named"                says "$WORK/data/caddy/certs/caddy/pki/authorities/local/root.crt"

# ── the Caddy CA ──────────────────────────────────────────────────────────────
CA_DIR="$WORK/data/caddy/certs/caddy"
CHECKS="validate-phase13.sh security-hardening-audit.sh"
mkdir -p "$WORK"/data/authentik/{postgres,redis,media,custom-templates} "$WORK/data/caddy/certs"
printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\n' > "$SSH/sshd_config"
rm -rf "$CA_DIR"
for s in $CHECKS; do
    echo "$s: Caddy CA"
    run "$s"
    check "none in Caddy's folder: not found (the one in \$HOME does not count)" says 'Caddy CA not found'
    check "...which does not tell the user to run caddy trust" lacks 'run: caddy trust'
    mkdir -p "$CA_DIR/pki/authorities/local"
    : > "$CA_DIR/pki/authorities/local/root.crt"
    run "$s"
    check "in the folder the compose file mounts: found" says '✓ Local Caddy CA certificate exists'
    if [[ $EUID -ne 0 ]]; then
        chmod 000 "$CA_DIR"
        run "$s" STUB_NO_SUDO=1
        check "folder closed, no sudo: cannot tell"      says 'cannot tell'
        check "...not: not found"                        lacks 'Caddy CA not found'
        check "...and not a pass"                        lacks 'Caddy CA certificate exists'
        run "$s" STUB_ROOT_CA=1
        check "folder closed, root sees it: found"       says '✓ Local Caddy CA certificate exists'
        run "$s"
        check "folder closed, root sees none: not found" says 'Caddy CA not found'
        chmod 700 "$CA_DIR"
    fi
    rm -rf "$CA_DIR"
done
check "compose.caddy.yml still mounts that folder as Caddy's /data" \
    grep -qxF '      - /data/caddy/certs:/data' "$ROOT/docker/compose.caddy.yml"

# ── SSH password login ────────────────────────────────────────────────────────
echo "sshd_password_login"
# cfg <main config> [<drop-in name> <content>]...
cfg() {
    rm -f "$SSH"/sshd_config.d/* "$WORK"/as-root/* "$SSH"/*.conf
    printf '%b\n' "$1" > "$SSH/sshd_config"
    shift
    while (( $# )); do printf '%b\n' "$2" > "$SSH/sshd_config.d/$1"; shift 2; done
}
# login <description> <expected> [VAR=value ...]
login() {
    local desc=$1 want=$2
    shift 2
    : > "$LOG"
    OUT=$(env PATH="$STUB:$PATH" SSHD_CONFIG="$SSH/sshd_config" STUB_AS_ROOT="$WORK/as-root" "$@" \
          timeout 60 bash -c 'source "$0"; sshd_password_login' "$REPO/scripts/lib/ssh-access.sh" 2>&1)
    check "$desc" test "$OUT" = "$want"
}
ON="on PasswordAuthentication"
MATCH="match PasswordAuthentication"
INC="Include $SSH/sshd_config.d/*.conf"
NOKBD="KbdInteractiveAuthentication no"
NO="PasswordAuthentication no\n$NOKBD"

cfg "$NOKBD";                            login "nothing set: the default is yes" "$ON"
cfg "$NO";                               login "both off" off
cfg "PasswordAuthentication no";         login "keyboard-interactive left on" "on KbdInteractiveAuthentication"
cfg "PasswordAuthentication no\nChallengeResponseAuthentication no"
login "...under its old name too" off
cfg "$INC\n$NO" 50-a.conf "PasswordAuthentication yes"
login "a drop-in that says yes comes first" "$ON"
cfg "$INC\nPasswordAuthentication yes\n$NOKBD" 50-a.conf "PasswordAuthentication no"
login "...and one that says no" off
cfg "$INC\n$NOKBD" 50-a.conf "PasswordAuthentication yes" 10-b.conf "PasswordAuthentication no"
login "drop-ins are read in name order" off
cfg "$NO" 50-a.conf "PasswordAuthentication yes"
login "a file that is not included does not count" off
cfg "Include sshd_config.d/*.conf\n$NOKBD" 50-a.conf "PasswordAuthentication no"
login "a relative Include" off
cfg "$NO\nMatch User someone\n  PasswordAuthentication yes"
login "a Match block turns it on again" "$MATCH"
cfg "$NOKBD\nMatch User someone\n  PasswordAuthentication no"
login "off in a Match block only: still the default" "$ON"
cfg "Match User someone\n  X11Forwarding no\nMatch all\n$NO"
login "Match all ends the block" off
cfg "$INC\n$NO" 50-a.conf "Match User someone\n  X11Forwarding no"
login "a Match block ends with its included file" off
cfg "$NO\nMatch User someone\n  Include $SSH/extra.conf"
echo "PasswordAuthentication yes" > "$SSH/extra.conf"
login "a file included inside a Match block" "$MATCH"
cfg "  passwordauthentication=\"no\" # why\r\n\tKBDINTERACTIVEAUTHENTICATION   No"
login "case, =, quotes, comments and CRLF" off
cfg "#PasswordAuthentication no\n$NOKBD"; login "a commented-out line does not count" "$ON"
rm -f "$SSH/sshd_config";                login "no config to read: cannot tell" unknown

T_OFF='passwordauthentication no\nkbdinteractiveauthentication no\n'
cfg "PasswordAuthentication yes"
login "sshd -T is believed for the global value" off STUB_SSHD_T="$T_OFF"
cfg "$NO"
login "...also when it says yes" "$ON" STUB_SSHD_T='passwordauthentication yes\nkbdinteractiveauthentication no\n'
cfg "$NO\nMatch Address 192.0.2.0/24\n  PasswordAuthentication yes"
login "...but Match blocks come from the files" "$MATCH" STUB_SSHD_T="$T_OFF"

if [[ $EUID -ne 0 ]]; then
    closed() { # closed <content of the unreadable drop-in>
        cfg "$INC\n$NO" 50-a.conf x
        chmod 000 "$SSH/sshd_config.d/50-a.conf"
        printf '%b\n' "$1" > "$WORK/as-root/50-a.conf"
    }
    closed "PasswordAuthentication yes"
    login "an unreadable drop-in, no sudo: cannot tell" unknown STUB_NO_SUDO=1
    login "...read with sudo when it can be"            "$ON"
    cfg "PasswordAuthentication yes\n$INC" 50-a.conf x
    chmod 000 "$SSH/sshd_config.d/50-a.conf"
    login "a yes before the unreadable file stands"     "$ON" STUB_NO_SUDO=1
fi

for s in $CHECKS; do
    echo "$s: SSH password login"
    cfg "$NO"
    run "$s"
    check "off is a pass"                          says '✓ SSH key-only auth'
    cfg "$INC\n$NO" 50-a.conf "PasswordAuthentication yes"
    run "$s"
    check "a drop-in turning it on is not"         lacks '✓ SSH key-only auth'
    check "...and the setting is named"            says 'SSH password login is allowed by PasswordAuthentication'
    rm -f "$SSH/sshd_config"
    run "$s"
    check "no config: not checked"                 says 'SSH password login not checked'
done

# ── compose files ─────────────────────────────────────────────────────────────
echo "validate-phase13.sh: compose files"
cfg "$NO"
run validate-phase13.sh STUB_PS="$AUTH"
check "all render: valid"                      says '✓ Docker compose files valid'
check "...nothing rendered is printed"         lacks 'fake-rendered-value'
run validate-phase13.sh STUB_PS="$AUTH" STUB_BAD_COMPOSE="compose.webui.yml compose.studio.yml"
check "some do not render: not called valid"   lacks 'Docker compose files valid'
check "...the first is named"                  says '✗ Invalid: compose.studio.yml'
check "...and the second"                      says '✗ Invalid: compose.webui.yml'
check "...the run fails"                       rc_is 1
check "...nothing rendered is printed"         lacks 'fake-rendered-value'
check "...nor an error message"                lacks 'fake-error-value'

# ── docs/configuration.md ─────────────────────────────────────────────────────
echo "waiting times are documented"
DOC="$ROOT/docs/configuration.md"
# every *_TIMEOUT / *_WAIT the scripts take from the environment, with its default
# where that is a number
names=$({ grep -ohE '\$\{[A-Z0-9_]+(_TIMEOUT|_WAIT):-' "$ROOT"/scripts/*.sh "$ROOT"/scripts/lib/*.sh \
              | sed 's/^..//; s/:-$//'
          grep -ohE 'db_wait_seconds [A-Z][A-Z0-9_]+' "$ROOT"/scripts/*.sh "$ROOT"/scripts/lib/*.sh \
              | sed 's/.* //'; } | sort -u)
missing=""
for n in $names; do grep -qF "\`$n\`" "$DOC" || missing+="$n "; done
OUT="not in docs/configuration.md: $missing"
check "each one is named there"                test -z "$missing"
check "...(the search finds them)"             test "$(wc -l <<<"$names")" -ge 15
wrong=""
while read -r n default; do
    row=$(grep -F "| \`$n\` |" "$DOC") || continue    # described elsewhere
    [[ "$row" == *"\`$default\`"* ]] || wrong+="$n=$default "
done < <({ grep -ohE '\$\{[A-Z0-9_]+(_TIMEOUT|_WAIT):-[0-9]+\}' "$ROOT"/scripts/*.sh "$ROOT"/scripts/lib/*.sh \
               | sed 's/^..//; s/:-/ /; s/}$//'
           grep -ohE 'db_wait_seconds [A-Z][A-Z0-9_]+ [0-9]+' "$ROOT"/scripts/*.sh "$ROOT"/scripts/lib/*.sh \
               | awk '{print $2, $3}'; } | sort -u)
OUT="default in the script but not in its row: $wrong"
check "each row has the script's default"      test -z "$wrong"

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
