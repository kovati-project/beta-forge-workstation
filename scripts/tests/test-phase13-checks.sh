#!/usr/bin/env bash
# deploy-phase13.sh: Caddy is reloaded whenever it was already running, and what
# Caddy says about a bad config, a failed reload or `caddy trust` is shown.
# validate-phase13.sh and security-hardening-audit.sh: the local CA is looked for
# where the container keeps it, SSH password login is read as sshd reads it
# (scripts/lib/ssh-access.sh, scripts/lib/caddy-ca.sh), and compose files that do
# not render are not reported as valid. Both also say "not checked" where docker,
# sudo or a file cannot answer, and the audit looks at the real privileged mode.
# Both check Authentik and Caddy with scripts/lib/caddy-checks.sh.
# docs/configuration.md lists the scripts' waiting times.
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
sed -i "s#/data/#$WORK/data/#g" "$REPO/scripts/lib/caddy-ca.sh" "$REPO/scripts/lib/caddy-checks.sh"
cp "$ROOT"/docker/compose.*.yml "$REPO/docker/"
cp "$ROOT/configs/caddy/Caddyfile.security" "$REPO/configs/caddy/"
cp "$ROOT/.gitignore" "$REPO/"
printf 'AUTHENTIK_PG_PASSWORD=a\nAUTHENTIK_REDIS_PASSWORD=b\nAUTHENTIK_SECRET_KEY=c\n' > "$REPO/docker/.env"
chmod 600 "$REPO/docker/.env"
# where the CA used to be looked for: it must not count
: > "$WORK/home/.local/share/caddy/pki/authorities/local/root.crt"

# ── stubs ─────────────────────────────────────────────────────────────────────
# docker. STUB_PS: running containers. STUB_INVALID=1: `caddy validate` fails.
# STUB_RELOAD_FAILS=1: `caddy reload` fails. STUB_BAD_COMPOSE: compose
# files that do not render. Everything compose prints holds a fake secret.
# STUB_CADDY_CRASHES=1: the caddy container restarts between two looks;
# STUB_CADDY_STATE: its state (default running).
# STUB_RECREATE=1: `up` of compose.caddy.yml replaces the caddy container.
# STUB_PRIV: privileged containers; STUB_USERLESS: started without a user;
# STUB_USER: the user the authentik container was started with (default 1000);
# STUB_GONE: listed, but inspect fails. STUB_DOCKER_DOWN=1: the daemon does not
# answer (compose still renders files). STUB_NO_COMPOSE=1: no compose plugin.
# STUB_STATES: "<container>=<state>_<health>" (default running_healthy), or =gone.
# STUB_AK: what `ak shell` in authentik-worker prints.
cat > "$STUB/docker" <<'STUBEOF'
#!/usr/bin/env bash
echo "docker $*" >> "$LOG"
if [[ "$1" == compose ]]; then
    [[ -z "${STUB_NO_COMPOSE:-}" ]] || exit 1
elif [[ -n "${STUB_DOCKER_DOWN:-}" ]]; then
    echo "Cannot connect to the Docker daemon" >&2
    exit 1
fi
case "$1" in
    run)
        [[ -z "${STUB_INVALID:-}" ]] && exit 0
        echo '{"level":"info","msg":"using config"}' >&2
        echo "Error: adapting config: /etc/caddy/Caddyfile:7: unrecognized directive: bogus" >&2
        exit 1 ;;
    exec)
        [[ "$*" != *" ak shell "* ]] || { printf '%b' "${STUB_AK:-}"; exit 0; }
        [[ "$*" == "exec caddy caddy reload"* && -n "${STUB_RELOAD_FAILS:-}" ]] || exit 0
        echo "Error: sending configuration to instance: listen tcp :443: address already in use" >&2
        exit 1 ;;
    ps) for n in ${STUB_PS:-}; do
            if [[ "$*" == *'{{.ID}}'* ]]; then echo "$n $n"; else echo "$n"; fi
        done ;;
    version) echo 29.10.2 ;;
    inspect)
        case "$*" in
            *'{{.Id}}'*) if grep -q '^docker recreated' "$LOG"; then echo new-id; else echo old-id; fi ;;
            *'{{.State.Status}} {{.State.StartedAt}}'*)
                started=t0
                [[ -z "${STUB_CADDY_CRASHES:-}" ]] || started="t$(grep -c 'State.Status}} {{' "$LOG")"
                echo "${STUB_CADDY_STATE:-running} $started" ;;
            *State.Restarting*) echo "healthy true false t0" ;;
            *'{{.State.Status}} {{if .State.Health}}'*)
                n=${!#} state="running healthy"
                for x in ${STUB_STATES:-}; do [[ "${x%%=*}" != "$n" ]] || state=${x#*=}; done
                [[ "$state" != gone ]] || exit 1
                echo "${state/_/ }" ;;
            *HostConfig.Privileged*)
                t=${!#} priv=false user=1000
                [[ " ${STUB_GONE:-} " != *" $t "* ]] || exit 1
                [[ " ${STUB_PRIV:-} " != *" $t "* ]] || priv=true
                [[ $t != authentik || -z "${STUB_USER:-}" ]] || user=$STUB_USER
                [[ " ${STUB_USERLESS:-} " != *" $t "* ]] || user=""
                echo "$priv $user" ;;
            *) exit 1 ;;     # no container of another project
        esac ;;
    compose)
        file=""; prev=""
        for a in "$@"; do [[ "$prev" == -f ]] && file=$a; prev=$a; done
        if [[ -n "${STUB_RECREATE:-}" && "$file" == *compose.caddy.yml && " $* " == *" up "* ]]; then
            echo "docker recreated caddy" >> "$LOG"
        fi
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
    # refused with or without -n: there is no terminal to ask on
    ufw) [[ -z "${STUB_NO_SUDO:-}" ]] || exit 1
         [[ "$2" != status ]] || echo "Status: ${STUB_UFW_STATUS:-inactive}" ;;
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
printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/sleep"
# curl. STUB_SITE: what Caddy answers a request without a session, "<code> <redirect>".
# STUB_CURL_FAIL: an address that does not answer.
cat > "$STUB/curl" <<'STUBEOF'
#!/usr/bin/env bash
echo "curl $*" >> "$LOG"
[[ -z "${STUB_CURL_FAIL:-}" || "$*" != *"$STUB_CURL_FAIL"* ]] || exit 7
[[ "$*" != *--resolve* ]] || printf '%s' "${STUB_SITE-302 https://auth.ai.local/application/o/authorize/?client_id=x}"
STUBEOF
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
check "...and it is said to have started"          says '✓ Caddy started'
check "Authentik is waited for until it is ready"  log_has ':9080/-/health/ready/'

echo "deploy: the Authentik tiles (#1149)"
printf '#!/usr/bin/env bash\necho "tiles script" >> "$LOG"\nexit "${STUB_TILES_RC:-0}"\n' > "$REPO/scripts/authentik-tiles.sh"
rm -f "$WORK/warnings"
run deploy-phase13.sh STUB_PS="$AUTH caddy" DEPLOY_WARNINGS_FILE="$WORK/warnings"
check "authentik-tiles.sh is run"                  log_has 'tiles script'
check "...and nothing is noted"                    bash -c '! grep -qs "tiles" "$0"' "$WORK/warnings"
run deploy-phase13.sh STUB_PS="$AUTH caddy" STUB_TILES_RC=1 DEPLOY_WARNINGS_FILE="$WORK/warnings"
check "a failure does not stop the phase"          rc_is 0
check "...Caddy is still reloaded"                 log_has "$RELOAD"
check "...and it is noted with the command"        grep -q 'run: bash scripts/authentik-tiles.sh' "$WORK/warnings"
check "...and with what it means for the apps"     grep -q 'access rules were not set: only authentik Admins can open the apps until' "$WORK/warnings"
# no forward auth application yet (access.py says so and succeeds): the real script, and
# what authentik-worker answers
cp "$ROOT/scripts/authentik-tiles.sh" "$REPO/scripts/"
mkdir -p "$REPO/configs/authentik"
cp "$ROOT/configs/authentik/tiles.py" "$ROOT/configs/authentik/access.py" "$REPO/configs/authentik/"
NOTICE='access: no access rules were set: only authentik Admins can open the apps'
rm -f "$WORK/warnings"
run deploy-phase13.sh STUB_PS="$AUTH caddy" DEPLOY_WARNINGS_FILE="$WORK/warnings" \
    STUB_AK="tiles: up to date\n$NOTICE\n"
check "without the application the phase succeeds" rc_is 0
check "...its notice is shown"                     says "$NOTICE"
check "...and it is not noted as a failure"        bash -c '! grep -qs "tiles" "$0"' "$WORK/warnings"
rm "$REPO/scripts/authentik-tiles.sh"

echo "deploy: a failed reload, then a second run"
echo "# changed" >> "$SRC"
run deploy-phase13.sh STUB_PS="$AUTH caddy" STUB_RELOAD_FAILS=1 DEPLOY_WARNINGS_FILE="$WORK/warnings"
check "the phase still succeeds"                   rc_is 0
check "the failed reload is noted"                 grep -q "Caddy reload failed" "$WORK/warnings"
check "Caddy's reason is shown"                    says 'listen tcp :443: address already in use'
# the running Caddy still serves the old config; restarted with a broken file it serves nothing
check "no restart is advised"                      lacks 'docker restart'
check "...the old config is said to be in use"     grep -q "still serves the old config. Do not restart" "$WORK/warnings"
check "...with where the steps are"                grep -qF 'docs/runbooks/caddy-subpaths.md, "Changing the Caddyfile"' "$WORK/warnings"
check "how to check the file"                      says 'docker exec caddy caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile'
check "passing the check is not oversold"          says 'does not prove that a reload will work'
check "the saved file is named"                    says "This run saved the file that was there as $DEPLOYED.bak."
check "...which copy to go back to"                says "Go back to the copy saved before your first try"
check "...not a later one, which passes too"       says 'saved after a failed reload is a failed file, and passes the check too'
check "...checked before it is copied"             says "Check that copy, then sudo cp it to $DEPLOYED, then reload"
check "that section exists"                        grep -qx '## Changing the Caddyfile' "$ROOT/docs/runbooks/caddy-subpaths.md"
run deploy-phase13.sh STUB_PS="$AUTH caddy" STUB_RELOAD_FAILS=1
check "failed again with nothing new to copy"      says 'already up to date'
check "...no earlier file is claimed"              lacks 'This run saved'
check "...the copies are still pointed to"         says "ls $DEPLOYED.bak.*"
run deploy-phase13.sh STUB_PS="$AUTH caddy"
check "second run: the file is already up to date" says 'already up to date'
check "...and Caddy is reloaded all the same"      log_has "$RELOAD"
check "...and says so"                             says 'Caddy configuration reloaded'

echo "deploy: up recreates Caddy"
run deploy-phase13.sh STUB_PS="$AUTH caddy" STUB_RECREATE=1 STUB_RELOAD_FAILS=1
check "the new container is not asked to reload"   log_lacks "$RELOAD"
check "...so there is no false warning"            lacks 'Caddy reload failed'
check "...and it says why"                         says 'Caddy was recreated'

echo "deploy: a new container that does not stay up"
for how in STUB_CADDY_CRASHES=1 STUB_CADDY_STATE=restarting STUB_CADDY_STATE=exited; do
    for before in "$AUTH" "$AUTH caddy"; do
        rm -f "$WORK/warnings"
        run deploy-phase13.sh STUB_PS="$before" STUB_RECREATE=1 "$how" DEPLOY_WARNINGS_FILE="$WORK/warnings"
        check "$how: the phase still succeeds"     rc_is 0
        check "...with a warning"                  grep -q "does not stay up" "$WORK/warnings"
        check "...and no success is claimed"       lacks '✓ Caddy started'
        check "...nor for a recreated one"         lacks '✓ Caddy was recreated'
    done
done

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
# a value under "Match all" overrides the global one
cfg "$NO\nMatch all\n  PasswordAuthentication yes"
login "global no, then Match all yes: on" "$ON"
cfg "$NOKBD\nPasswordAuthentication no\nMatch all # every one\n  PasswordAuthentication yes"
login "...also with a comment behind it" "$ON"
cfg "$INC\n$NO" 50-a.conf "Match all\nPasswordAuthentication yes"
login "...also from an included file" "$ON"
cfg "PasswordAuthentication yes\n$NOKBD\nMatch all\n  PasswordAuthentication no"
login "global yes, then Match all no: not trusted as off" unknown
cfg "Match all\n$NO";                    login "only under Match all: not trusted as off" unknown
cfg "$NO\nMatch all\n  X11Forwarding no\n  PasswordAuthentication no"
login "Match all repeating no" off
cfg "$INC\n$NO" 50-a.conf "Match User someone\n  X11Forwarding no"
login "a Match block ends with its included file" off
cfg "$NO\nMatch User someone\n  Include $SSH/extra.conf"
echo "PasswordAuthentication yes" > "$SSH/extra.conf"
login "a file included inside a Match block" "$MATCH"
cfg "$NO\nSkeyAuthentication yes";       login "the second name after a no: first wins" off
cfg "PasswordAuthentication no\nSkeyAuthentication no"
login "sshd's oldest name for keyboard-interactive" off

# lines this cannot read for certain are never an "off"
for line in '"PasswordAuthentication" yes' '=PasswordAuthentication yes' 'Password"Authentication" yes' \
    'PasswordAuthentication yes no' 'PasswordAuthentication maybe' 'PasswordAuthentication' \
    'PasswordAuthentication y"es"' 'PasswordAuthentication no#x' '\fPasswordAuthentication yes' \
    'Include "/a b/c.conf"' 'Include ~/x.conf' 'Include /etc/ssh/[x].conf' 'Include /nowhere*/x.conf'; do
    cfg "$line\n$NO";                    login "before the global no: $line" unknown
    cfg "$NO\n$line";                    login "after it: $line" unknown
done

# comments: a "#" starts one at the start of a word only
echo "PasswordAuthentication yes" > "$WORK/yes.conf"
cfg "$NO"; echo "Include $SSH/none.conf # $WORK/yes.conf" >> "$SSH/sshd_config"
login "a commented-out Include path is not followed" off
cfg "x"; printf 'Include %s\n%b\n' "$SSH/a#b.conf" "$NO" > "$SSH/sshd_config"
echo "PasswordAuthentication yes" > "$SSH/a#b.conf"
login "a # inside an Include path is part of it" "$ON"
rm -f "$SSH/a#b.conf"
cfg "  passwordauthentication=\"no\" # why\r\n\tKBDINTERACTIVEAUTHENTICATION   No"
login "case, =, quotes, comments and CRLF" off
cfg "#PasswordAuthentication no\n$NOKBD"; login "a commented-out line does not count" "$ON"
rm -f "$SSH/sshd_config";                login "no config to read: cannot tell" unknown

T_OFF='passwordauthentication no\nkbdinteractiveauthentication no\n'
cfg "PasswordAuthentication yes"
login "sshd -T says off, the files say yes: not certain" unknown STUB_SSHD_T="$T_OFF"
cfg "$NO"
login "both say off" off STUB_SSHD_T="$T_OFF"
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
    cfg "$NO\n$INC" 50-a.conf x
    chmod 000 "$SSH/sshd_config.d/50-a.conf"
    login "a global no, then an unreadable file: cannot tell" unknown STUB_NO_SUDO=1
    # a folder that cannot be looked into shows no files, like an empty one
    mkdir -p "$SSH/locked/sub"
    echo "Match all" > "$SSH/locked/sub/a.conf"
    ln -sfn "$SSH/locked/sub" "$SSH/link"
    chmod 000 "$SSH/locked"
    for inc in "$SSH/locked/*.conf" "$SSH/locked/sub/*.conf" "$SSH/link/*.conf" "$SSH/locked/sub/a.conf"; do
        cfg "$NO\nInclude $inc"
        login "below a closed folder, after the no: ${inc#"$SSH"/}" unknown STUB_NO_SUDO=1
    done
    chmod 700 "$SSH/locked"
    rm -rf "$SSH/locked" "$SSH/link"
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

# ── privileged containers ─────────────────────────────────────────────────────
echo "security-hardening-audit.sh: privileged containers"
# the container names docker/compose.*.yml starts privileged
composed=$(awk 'FNR == 1 { svc = "" }
    /^  [A-Za-z0-9_-]+:[ ]*$/ { svc = $1; sub(/:$/, "", svc); name[svc] = svc }
    /^    container_name:/ { name[svc] = $2 }
    /^    privileged:[ ]*true/ { print name[svc] }' "$ROOT"/docker/compose.*.yml | sort)
excused=$(sed -n '/^privileged_on_purpose() {/,/^}/s/^        \([a-z0-9_|-]*\)) echo .*/\1/p' \
    "$ROOT/scripts/security-hardening-audit.sh" | tr '|' '\n' | sort)
OUT="compose: $composed / audit: $excused"
check "the excused names are what compose makes privileged" test -n "$composed" -a "$composed" = "$excused"
for name in $composed; do
    run security-hardening-audit.sh STUB_PS="$name $AUTH" STUB_PRIV="$name"
    check "$name: no finding"                  says '✓ No running container is privileged without a documented reason'
    check "...named, with the reason"          says "    $name is privileged on purpose: "
done
run security-hardening-audit.sh STUB_PS="cadvisor rogue $AUTH" STUB_PRIV="cadvisor rogue"
check "another privileged container is named"  says '⊘ 1 container(s) run privileged that no compose file here makes privileged: rogue'
check "...not passed over"                     lacks '✓ No running container is privileged'
run security-hardening-audit.sh STUB_PS="$AUTH"
check "none privileged: a pass"                says '✓ No running container is privileged without a documented reason'
check "...and every container has a user"      says '✓ No containers running as root'
run security-hardening-audit.sh STUB_PS="$AUTH" STUB_USERLESS=authentik
check "one without a user is counted"          says '⊘ 1 container(s) may be running as root'
for u in root 0 root:root 0:0 root:1000 0:1000 :1000; do
    run security-hardening-audit.sh STUB_PS="$AUTH" STUB_USER="$u"
    check "user '$u' is root"                  says '⊘ 1 container(s) may be running as root'
    check "...no pass"                         lacks '✓ No containers running as root'
done
for u in 1000:0 10001:10001 node rootless 0abc; do
    run security-hardening-audit.sh STUB_PS="$AUTH" STUB_USER="$u"
    check "user '$u' is not"                   says '✓ No containers running as root'
done
check "...and nothing is 'explicitly set'"     lacks 'explicitly set non-root'
run security-hardening-audit.sh STUB_PS="$AUTH" STUB_GONE=authentik
check "inspect fails: users not checked"       says '⊘ Container users not checked for 1 container(s)'
check "...privileged mode neither"             says '⊘ Privileged mode not checked for 1 container(s)'
check "...no pass for either"                  eval "lacks '✓ No containers running as root' && lacks '✓ No running container is privileged'"
check "...and it is not counted as root"       lacks 'may be running as root'

# ── a docker that does not answer ─────────────────────────────────────────────
echo "security-hardening-audit.sh: docker does not answer"
run security-hardening-audit.sh STUB_PS="$AUTH" STUB_DOCKER_DOWN=1
check "fails"                                  rc_is 1
check "users not checked"                      says '⊘ Container users not checked: cannot query docker'
check "privileged mode not checked"            says '⊘ Privileged containers not checked: cannot query docker'
for name in "Authentik service" "Authentik worker" "Authentik PostgreSQL" "Authentik Redis" Caddy; do
    check "$name: not checked"                 says "✗ $name not checked: cannot query docker"
    check "...not: not running"                lacks "$name not running"
done
for pass_line in '✓ No containers running as root' '✓ No running container is privileged' \
    '✓ No OpenHands sandbox' '✓ OpenHands sandbox' "✓ Network '" '✓ Docker can keep' \
    '✓ Authentik service' '✓ Authentik worker' '✓ Caddy running' '✓ Authentik PostgreSQL' '✓ Authentik Redis' '✓ Every container'; do
    check "no pass: $pass_line"                lacks "$pass_line"
done
echo "validate-phase13.sh: docker does not answer"
run validate-phase13.sh STUB_PS="$AUTH" STUB_DOCKER_DOWN=1
check "fails"                                  rc_is 1
for name in "Authentik server" "Authentik PostgreSQL" "Authentik Redis"; do
    check "$name: not checked"                 says "✗ $name not checked: cannot query docker"
    check "...not: not running"                lacks "$name not running"
done
run validate-phase13.sh STUB_PS="$AUTH" STUB_NO_COMPOSE=1
check "no compose plugin: fails"               rc_is 1
check "...the files are not checked"           says '✗ Docker compose files not checked: docker compose does not answer'
check "...nor compose.auth.yml"                says '✗ docker/compose.auth.yml not checked'
check "...and none is called broken"           eval "lacks 'does not render' && lacks 'has syntax errors' && lacks 'compose files valid'"

# ── UFW status ────────────────────────────────────────────────────────────────
for s in $CHECKS; do
    echo "$s: UFW status"
    run "$s" STUB_NO_SUDO=1
    check "sudo refused: could not be read"    says 'UFW status could not be read'
    check "...not: not enabled"                lacks 'UFW firewall not enabled'
    check "...and no sudo call can prompt"     eval '! grep -Eq "^sudo [^-]" "$LOG"'
    run "$s"
    check "inactive: not enabled"              says '⊘ UFW firewall not enabled'
    run "$s" STUB_UFW_STATUS=active
    check "active: a pass"                     says '✓ UFW firewall enabled'
done

# ── sudo needs a password ─────────────────────────────────────────────────────
echo "security-hardening-audit.sh: says how to give sudo its password"
run security-hardening-audit.sh STUB_PS="$AUTH" STUB_NO_SUDO=1
check "told to run sudo -v first"              says "Run 'sudo -v' first, then run the audit again."
check "...with the reason"                     says 'sudo needs a password'
run security-hardening-audit.sh STUB_PS="$AUTH"
check "sudo answers: nothing about it"         lacks 'sudo needs a password'

# ── volume mounts ─────────────────────────────────────────────────────────────
echo "security-hardening-audit.sh: volume mounts"
VOLUMES_OK='✓ Volume permissions: no compose file mounts'
# the services listed as a finding, "<service>: <source> (<mode>)" each
flagged() { grep -E '^    [A-Za-z0-9_-]+: [^ ]+ \((ro|rw)\)$' <<<"$OUT" | sed 's/^ *//' | LC_ALL=C sort; }
run security-hardening-audit.sh STUB_PS="$AUTH"
BASE_RC=$RC
check "the compose files here: a pass"         says "$VOLUMES_OK"
check "...nothing flagged"                     lacks 'give a container much of the host'
check "...nothing unread"                      lacks 'Volume permissions not checked'
for line in 'openhands mounts /var/run/docker.sock (rw): ' 'loadout-manager mounts /var/run/docker.sock (ro): ' \
    'loadout-manager mounts ./docker/.env (rw): ' \
    'cadvisor mounts / (ro): ' 'cadvisor mounts /var/run (ro): ' 'node-exporter mounts / (ro): '; do
    check "...on purpose, named: ${line%: }"   says "    $line"
done

FAKE="$REPO/docker/compose.zz-test.yml"
cat > "$FAKE" <<'YAMLEOF'
# - /etc:/in-a-comment
services:
  short-rw:
    image: x
    volumes:
      - /etc:/host-etc
  short-ro:
    volumes:
      - /etc:/host-etc:ro
  ro-option:
    volumes:
      - "/root:/r:z,ro"
  ro-in-name:
    volumes:
      - /home:/data/project-root
  ro-in-comment:
    volumes:
      - /usr:/u  # ro
  quoted:
    volumes:
      - '/boot:/b:rw'
  same-indent:
    volumes:
    - /proc:/p
    restart: "no"
  defaulted:
    volumes:
      - ${STUB_DIR:-/sys}:/s
  whole-data:
    volumes:
      - /data/:/d
  part-of-data:
    volumes:
      - /data/models:/m
      - named:/var/lib/x
      - /anonymous
      - /dev/null:/n
      - ../configs/x:/c
      - ./.env:/e
  repo-root:
    volumes:
      - ..:/repo
  compose-dir:
    volumes:
      - ./:/compose
  scripts-dir:
    volumes:
      - ../scripts:/s
  above-repo:
    volumes:
      - ../../other:/o
  dotted:
    volumes:
      - /data/models/../../etc:/e
  home-keys:
    volumes:
      - ${HOME}/.ssh:/k
  socket-ro:
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
  run-ro:
    volumes:
      - /run:/x:ro
  long-rw:
    volumes:
      - type: bind
        source: /etc
        target: /x
        bind:
          read_only: true
  long-ro:
    volumes:
      - type: bind
        source: /etc
        target: /x
        read_only: true   # no write
  long-ro-false:
    volumes:
      - target: /x
        source: /etc
        read_only: false
        type: bind
  long-on-next-line:
    volumes:
      -
        type: bind
        source: "/usr"
        target: /x
  long-volume:
    volumes:
      - type: volume
        source: named
        target: /etc
    tmpfs:
      - /etc:size=1m
volumes:
  named:
YAMLEOF
run security-hardening-audit.sh STUB_PS="$AUTH"
want='above-repo: ../other (rw)
compose-dir: ./docker (rw)
defaulted: /sys (rw)
dotted: /etc (rw)
home-keys: ~/.ssh (rw)
long-on-next-line: /usr (rw)
long-ro-false: /etc (rw)
long-rw: /etc (rw)
part-of-data: ./docker/.env (rw)
quoted: /boot (rw)
repo-root: ./ (rw)
ro-in-comment: /usr (rw)
ro-in-name: /home (rw)
run-ro: /run (ro)
same-indent: /proc (rw)
scripts-dir: ./scripts (rw)
short-rw: /etc (rw)
socket-ro: /var/run/docker.sock (ro)
whole-data: /data (rw)'
check "exactly the broad mounts are flagged"   test "$(flagged)" = "$want"
check "...counted, as a warning"               says '⊘ Volume permissions: 19 mount(s) give a container much of the host'
check "...no pass"                             lacks "$VOLUMES_OK"
check "...nothing unread"                      lacks 'Volume permissions not checked'
check "...and no new failure"                  rc_is "$BASE_RC"

# the excuse is for one service, path and mode
printf 'services:\n  cadvisor:\n    volumes:\n      - /:/rootfs\n' > "$FAKE"
run security-hardening-audit.sh STUB_PS="$AUTH"
check "cadvisor's / writable is not excused"   eval '[[ $(flagged) == "cadvisor: / (rw)" ]]'

printf 'services:\n  a:\n    "volumes":\n      - ./.env:/x:ro\n' > "$FAKE"
run security-hardening-audit.sh STUB_PS="$AUTH"
check "a quoted key, and docker/.env read-only"  eval '[[ $(flagged) == "a: ./docker/.env (ro)" ]]'

# the counts are of services, whatever form the setting has
counted() { sed -nE "s/^✓ $1.*/\\1/p" <<<"$OUT"; }
caps() { counted '([0-9]+) services drop all capabilities'; }
ro_roots() { counted 'Read-only root filesystems configured \(([0-9]+) services\)'; }
rm -f "$FAKE"
run security-hardening-audit.sh STUB_PS="$AUTH"
CAPS=$(caps) ROOTS=$(ro_roots)
cat > "$FAKE" <<'YAMLEOF'
services:
  # read_only: true, cap_drop: [ALL]
  inline:
    cap_drop: [ALL]
    read_only: true
  listed:
    cap_drop:
      - NET_RAW   # first
      # then the rest
      - "ALL"
  not-all:
    cap_drop:
      - NET_RAW
    command:
      - ALL
  volume-option:
    volumes:
      - type: bind
        source: /srv/x
        target: /x
        read_only: true
YAMLEOF
run security-hardening-audit.sh STUB_PS="$AUTH"
check "capability drops: both forms, once per service"  test "$(caps)" = "$((CAPS + 2))"
check "read-only roots: not a volume's option"          test "$(ro_roots)" = "$((ROOTS + 1))"

# what the check cannot read is said, never passed
unread() { # unread <description> <line number> <compose text>
    printf '%b' "$3" > "$FAKE"
    run security-hardening-audit.sh STUB_PS="$AUTH"
    check "$1: not checked"                    says '⊘ Volume permissions not checked for 1 part(s)'
    check "...the line named, no pass"         eval "says '    docker/compose.zz-test.yml:$2' && lacks '$VOLUMES_OK'"
}
unread "a flow list"         3 'services:\n  a:\n    volumes: ["/etc:/x"]\n'
unread "an alias"            3 'services:\n  a:\n    volumes: *v\n'
unread "a flow entry"        4 'services:\n  a:\n    volumes:\n      - {type: bind, source: /etc, target: /x}\n'
unread "an alias entry"      4 'services:\n  a:\n    volumes:\n      - *v\n'
unread "a merged service"    3 'services:\n  a:\n    <<: *base\n'
unread "extends"             3 'services:\n  a:\n    extends: {service: b}\n'
unread "volumes_from"        3 'services:\n  a:\n    volumes_from:\n      - b\n'
unread "include"             1 'include:\n  - other.yml\n'
unread "a variable source"   4 'services:\n  a:\n    volumes:\n      - ${STUB_DIR}:/x\n'
unread "a required variable" 4 'services:\n  a:\n    volumes:\n      - ${STUB_DIR:?set it}:/x\n'
unread "driver_opts"         3 'volumes:\n  v:\n    driver_opts: {o: bind, device: /}\n'
rm -f "$FAKE"

# ── files that cannot be read, and a Caddyfile without routes ─────────────────
CADDYFILE="$REPO/configs/caddy/Caddyfile.security"
LIVE="$WORK/data/caddy/Caddyfile"      # what the running Caddy reads
UP_ALL="$AUTH caddy"
cp "$CADDYFILE" "$WORK/Caddyfile.kept"

echo "validate-phase13.sh: Caddy as deployed"
cp "$CADDYFILE" "$LIVE"
run validate-phase13.sh STUB_PS="$UP_ALL"
check "its container is looked for"            says '✓ Caddy running'
check "the worker's too"                       says '✓ Authentik worker running'
check "the deployed file is compared"          says "✓ $LIVE is the same as configs/caddy/Caddyfile.security"
check "forward auth is counted in it"          says '✓ Caddy Authentik forward auth configured ('
check "TLS too"                                says '✓ TLS configured ('
check "Caddy asks for a sign-in: webui"        says '✓ https://webui.ai.local/ asks for a sign-in'
check "...and a path of ai.local"              says '✓ https://ai.local/prometheus/ asks for a sign-in'
check "...asked on this host"                  log_has '--resolve webui.ai.local:443:127.0.0.1'
check "Authentik is asked whether it is ready" log_has ':9080/-/health/ready/'
BASE=$(sed -n 's/^Automated checks: .* passed, \([0-9]*\) failed$/\1/p' <<<"$OUT")
fails_more() { # fails_more <n>: n failed checks more than with everything in order
    grep -qE "^Automated checks: [0-9]+ passed, $((BASE + $1)) failed\$" <<<"$OUT"
}

for c in caddy:Caddy authentik-worker:"Authentik worker"; do
    run validate-phase13.sh STUB_PS="${UP_ALL/ ${c%%:*}/}"
    check "without ${c%%:*}: one failure"      fails_more 1
    check "...that names it"                   says "✗ ${c#*:} not running"
done
state() { # state <what is said> <failures> <state> <line>
    run validate-phase13.sh STUB_PS="$UP_ALL" STUB_STATES="authentik-redis=$3"
    check "$1" says "$4"
    check "...$2 failure(s)" fails_more "$2"
}
state "unhealthy fails"                 1 running_unhealthy '✗ Authentik Redis is running but unhealthy'
state "restarting fails"                1 restarting_       '✗ Authentik Redis keeps restarting'
state "starting is a warning"           0 running_starting  '⊘ Authentik Redis is starting'
state "no healthcheck: running is enough" 0 running_        '✓ Authentik Redis running'
state "no answer about its state"       1 gone              '✗ Authentik Redis not checked'

site() { # site <description> <answer> <failures> <line>
    run validate-phase13.sh STUB_PS="$UP_ALL" STUB_SITE="$2"
    check "$1" says "$4"
    check "...$3 failure(s)" fails_more "$3"
}
site "a page without a sign-in fails"          "200 " 2 '✗ https://webui.ai.local/ answers without asking for a sign-in'
site "another redirect is not a sign-in"       "302 https://ai.local/prometheus/graph" 2 '✗ https://ai.local/prometheus/ redirects, but not to the Authentik sign-in'
site "the outpost's own start page is one"      "302 https://ai.local/outpost.goauthentik.io/start?rd=x" 0 '✓ https://webui.ai.local/ asks for a sign-in'
site "...and Authentik's login page"            "302 https://auth.ai.local/if/flow/login/" 0 '✓ https://webui.ai.local/ asks for a sign-in'
site "401 is a sign-in"                        "401 " 0 '✓ https://webui.ai.local/ asks for a sign-in'
site "404 is not confirmed, not a pass"        "404 " 0 '⊘ https://webui.ai.local/: sign-in not confirmed (HTTP 404)'
site "Authentik ready, but not for Caddy: fails" "502 " 2 '✗ https://webui.ai.local/: Caddy gets no answer from Authentik (HTTP 502'
site "no answer fails"                         "000 " 2 '✗ https://webui.ai.local/ does not answer'
run validate-phase13.sh STUB_PS="$UP_ALL" STUB_CURL_FAIL=:9080/
check "Authentik not ready: one failure"       fails_more 1
run validate-phase13.sh STUB_PS="$UP_ALL" STUB_CURL_FAIL=:9080/ STUB_SITE="504 "
check "...which explains a 504"                says '⊘ https://webui.ai.local/: sign-in not confirmed (HTTP 504: Authentik is not ready'
check "...so it is not counted twice"          fails_more 1
check "a proxy is not used for this host"      log_has "--noproxy * "

echo "...a deployed file that is not the one in the checkout"
sed '0,/import authentik_forward_auth/s//# &/' "$CADDYFILE" > "$LIVE"
run validate-phase13.sh STUB_PS="$UP_ALL"
check "the difference is a warning"            says "⊘ $LIVE differs from configs/caddy/Caddyfile.security"
check "a site with one place less fails"       says "✗ Caddy Authentik forward auth incomplete in $LIVE: ai.local, localhost ("
check "...and nothing else"                    fails_more 1
printf '# import authentik_forward_auth\n# tls internal\n' > "$LIVE"
run validate-phase13.sh STUB_PS="$UP_ALL"
check "comments do not count: forward auth"    says '✗ Caddy Authentik forward auth not configured'
check "...TLS"                                 says '✗ TLS not configured'
sed 's/tls internal/tls \/certs\/own.pem \/certs\/own.key/' "$CADDYFILE" > "$LIVE"
run validate-phase13.sh STUB_PS="$UP_ALL"
check "a certificate of your own is fine"      fails_more 0
awk '/^kohya\.ai\.local/ {skip=1} !skip {print} /^}/ {skip=0}' "$CADDYFILE" > "$LIVE"
run validate-phase13.sh STUB_PS="$UP_ALL"
check "so is a site that was removed"          fails_more 0
check "...the difference is still said"        says "⊘ $LIVE differs"
{ awk '/^kohya\.ai\.local/ {skip=1} !skip {print} /^}/ {skip=0}' "$CADDYFILE"
  printf 'kohya.ai.local {\n\ttls internal\n}\nother.ai.local {\n\timport authentik_forward_auth\n}\n'; } > "$LIVE"
run validate-phase13.sh STUB_PS="$UP_ALL"
check "another site's does not make up for it" says 'kohya.ai.local (0 of 1)'
# the kohya site with another address line, and with or without its sign-in
kohya() { # kohya <address line> [without]
    awk -v head="$1" -v without="${2:-}" '
        /^kohya\.ai\.local/ { print head; site = 1; next }
        /^}/ { site = 0 }
        site && without != "" && /import authentik_forward_auth/ { next }
        { print }' "$CADDYFILE" > "$LIVE"
    run validate-phase13.sh STUB_PS="$UP_ALL"
}
for head in 'kohya.ai.local, train.ai.local {' 'train.ai.local,kohya.ai.local {' \
    'kohya.ai.local { # training' 'kohya.ai.local {   ' \
    'kohya.ai.local { # GPU training,' 'https://kohya.ai.local {' 'kohya.ai.local:443 {' 'HTTPS://Kohya.AI.local:443 {' \
    $'kohya.ai.local,\ntrain.ai.local {' $'train.ai.local, # training\n\n    kohya.ai.local {'; do
    kohya "$head" without
    check "'$head' is still that site"         says 'kohya.ai.local (0 of 1)'
    check "...one failure"                     fails_more 1
    kohya "$head"
    check "...none when it is complete"        fails_more 0
done
{ cat "$CADDYFILE"; printf 'train.ai.local, kohya.ai.local {\n\ttls internal\n}\n'; } > "$LIVE"
run validate-phase13.sh STUB_PS="$UP_ALL"
check "a second block of a site needs it too"  says 'kohya.ai.local (0 of 1)'
kohya 'train.ai.local {' without
check "another address is another site"        fails_more 0
for head in 'kohya.ai.local:8443 {' 'http://kohya.ai.local {'; do
    kohya "$head" without
    check "'$head' is another site"            fails_more 0
done
{ cat "$CADDYFILE"; echo '# a local note'; } > "$LIVE"
run validate-phase13.sh STUB_PS="$UP_ALL"
check "a local edit alone does not fail"       fails_more 0
rm "$LIVE"
cp "$CADDYFILE" "$WORK/as-root/Caddyfile"
run validate-phase13.sh STUB_PS="$UP_ALL"
check "a file only root can read: read with sudo -n" fails_more 0
rm "$WORK/as-root/Caddyfile"
run validate-phase13.sh STUB_PS="$UP_ALL"
check "no deployed file: one failure"          fails_more 1
check "...that says how to deploy it"          says 'if it does not exist: sudo bash scripts/deploy-phase13.sh)'
cp "$CADDYFILE" "$LIVE"

echo "...Caddy switched off"
echo 'CADDY_ENABLED=false' >> "$REPO/docker/.env"
run validate-phase13.sh STUB_PS="$AUTH" STUB_SITE="000 "
check "said, not failed"                       says '⊘ Caddy is switched off in docker/.env: not checked'
check "...no failure"                          fails_more 0
run validate-phase13.sh STUB_PS="$UP_ALL" STUB_SITE="200 "
check "one that runs all the same is checked"  fails_more 2
sed -i '/^CADDY_ENABLED/d' "$REPO/docker/.env"
run validate-phase13.sh STUB_PS="$AUTH" DISABLED_SERVICES=caddy
check "DISABLED_SERVICES does not switch it off, as at boot" says '✗ Caddy not running'

echo "security-hardening-audit.sh: Authentik and Caddy as they run"
audit() { run security-hardening-audit.sh "$@"; }
audit STUB_PS="$UP_ALL"
BASE=$(sed -n 's/^Automated checks: .* passed, \([0-9]*\) failed$/\1/p' <<<"$OUT")
check "the worker is looked for"               says '✓ Authentik worker running'
check "Caddy too"                              says '✓ Caddy running'
check "the deployed file is compared"          says "✓ $LIVE is the same as configs/caddy/Caddyfile.security"
check "forward auth is counted in it"          says '✓ Caddy Authentik forward auth configured ('
check "TLS too"                                says '✓ TLS configured ('
check "Caddy asks for a sign-in"               says '✓ https://webui.ai.local/ asks for a sign-in'
check "Authentik is asked whether it is ready" log_has ':9080/-/health/ready/'
audit STUB_PS="${UP_ALL/ authentik-worker/}"
check "without the worker: one failure"        eval "fails_more 1 && says '✗ Authentik worker not running'"
audit STUB_PS="$UP_ALL" STUB_STATES="authentik=running_unhealthy"
check "unhealthy fails"                        eval "fails_more 1 && says '✗ Authentik service is running but unhealthy'"
audit STUB_PS="$UP_ALL" STUB_CURL_FAIL=:9080/
check "Authentik not ready fails"              eval "fails_more 1 && says '✗ Authentik API not responding on :9080'"
audit STUB_PS="$UP_ALL" STUB_SITE="200 "
check "a page without a sign-in fails"         eval "fails_more 2 && says '✗ https://webui.ai.local/ answers without'"
sed '0,/import authentik_forward_auth/s//# &/' "$CADDYFILE" > "$LIVE"
audit STUB_PS="$UP_ALL"
check "one place less in the deployed file fails" eval "fails_more 1 && says '✗ Caddy Authentik forward auth incomplete'"
printf '# forward_auth authentik\n# tls internal\n' > "$LIVE"
audit STUB_PS="$UP_ALL"
check "comments do not count"                  eval "says '✗ Caddy Authentik forward auth not configured' && says '✗ TLS not configured'"
cp "$CADDYFILE" "$LIVE"
echo 'CADDY_ENABLED=false' >> "$REPO/docker/.env"
audit STUB_PS="$AUTH"
check "Caddy switched off: said, not failed"   eval "fails_more 0 && says '⊘ Caddy is switched off in docker/.env'"
sed -i '/^CADDY_ENABLED/d' "$REPO/docker/.env"

printf '{\n}\n' > "$CADDYFILE"
cp "$CADDYFILE" "$LIVE"
run validate-phase13.sh STUB_PS="$AUTH"
echo "validate-phase13.sh: a Caddyfile without routes"
check "one line that says none"                grep -qx '⊘ Only 0 Caddy routes found' <<<"$OUT"
check "...and no error from the comparison"    lacks 'integer expression'
check "...forward auth is not configured"      says '✗ Caddy Authentik forward auth not configured'
cp "$WORK/Caddyfile.kept" "$CADDYFILE"
cp "$CADDYFILE" "$LIVE"
if [[ $EUID -ne 0 ]]; then
    chmod 000 "$CADDYFILE"
    echo "a Caddyfile that cannot be read"
    run validate-phase13.sh STUB_PS="$AUTH"
    check "validate: the configuration is not checked" says '✗ Caddy configuration not checked: cannot read configs/caddy/Caddyfile.security'
    check "...nothing called missing"          eval "lacks 'not configured' && lacks 'Caddy routes found'"
    run security-hardening-audit.sh STUB_PS="$AUTH"
    check "audit: neither is it here"          says '✗ Caddy configuration not checked: cannot read configs/caddy/Caddyfile.security'
    check "...nothing called missing"          lacks 'not configured'
    chmod 644 "$CADDYFILE"

    echo "a docker/.env that cannot be read"
    chmod 000 "$REPO/docker/.env"
    run validate-phase13.sh STUB_PS="$AUTH"
    check "validate: secrets not checked"      says '✗ Authentik secrets not checked: docker/.env is not readable'
    check "...not: missing"                    lacks 'Missing secrets'
    run security-hardening-audit.sh STUB_PS="$AUTH"
    check "audit: says which address it compares with" says 'compared with the default'
    chmod 600 "$REPO/docker/.env"

    echo "a compose file that cannot be read"
    chmod 000 "$REPO/docker/compose.webui.yml"
    run security-hardening-audit.sh STUB_PS="$AUTH"
    for what in 'Read-only root filesystems' 'Volume permissions' 'Capability drops' 'no-new-privileges'; do
        check "$what: not checked"             says "⊘ $what not checked: cannot read the compose files"
    done
    check "...and none of them passes"         eval "lacks '✓ Read-only root' && lacks '✓ Volume permissions' && lacks 'services drop all' && lacks '✓ no-new-privileges'"
    chmod 644 "$REPO/docker/compose.webui.yml"
fi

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
