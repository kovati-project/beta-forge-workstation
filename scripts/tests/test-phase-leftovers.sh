#!/usr/bin/env bash
# Test harness for #455: phase 07/08/13 leftovers.
#   phase 08      DISABLED_SERVICES is honoured by deploy and validate
#   phase 13      the SSH rule check looks at the port sshd uses and at the rules,
#                 not for "22" anywhere in the output
#   phase 07      validate does not require a JupyterLab that deploy does not
#                 start; a pre-/jupyter container is named at once
#   wait-helpers  a hanging probe counts towards the limit
#
# The scripts run in a throwaway repo against stub `docker`, `curl`, `sudo` and
# `sleep`. Nothing touches Docker, the network or the firewall.
#
# Usage: bash scripts/tests/test-phase-leftovers.sh      (exit 0 = all passed)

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
says()      { grep -qF -- "$1" <<<"$OUT"; }
lacks()     { ! grep -qF -- "$1" <<<"$OUT"; }
rc_is()     { [[ "$RC" -eq "$1" ]]; }
log_has()   { grep -Eq -- "$1" "$LOG"; }
log_lacks() { ! grep -Eq -- "$1" "$LOG"; }

# ── throwaway repo ────────────────────────────────────────────────────────────
REPO="$WORK/repo"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/loadout-manager"
for s in deploy-phase07 deploy-phase08 validate-phase07 validate-phase08 validate-phase13; do
    cp "$ROOT/scripts/$s.sh" "$REPO/scripts/"
done
sed -i "s#/data/#$WORK/data/#g" "$REPO"/scripts/deploy-phase0*.sh
cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
cp "$ROOT"/docker/compose.*.yml "$REPO/docker/"
cp "$ROOT/loadout-manager/profiles.yaml" "$REPO/loadout-manager/"
for s in setup-storage-phase07 init-secrets; do
    printf '#!/usr/bin/env bash\nexit 0\n' > "$REPO/scripts/$s.sh"
done
env_token() { printf 'JUPYTER_TOKEN=%s\n' "$1" > "$REPO/docker/.env"; }
env_token tok-not-a-real-secret

# ── stubs ─────────────────────────────────────────────────────────────────────
STUB="$WORK/bin"
LOG="$WORK/calls.log"
mkdir -p "$STUB"
# docker: STUB_PS = the running containers
cat > "$STUB/docker" <<'STUBEOF'
#!/usr/bin/env bash
echo "docker $*" >> "$LOG"
case "$1" in
  ps) for n in ${STUB_PS:-}; do echo "$n"; done ;;
  inspect)
    # only `.State.Running` is answered; no labels, so remove_orphan finds nothing
    [[ "$*" == *State.Running* && " ${STUB_PS:-} " == *" ${!#} "* ]] || exit 1
    echo true ;;
esac
exit 0
STUBEOF
# curl: /status answers STUB_STATUS_JSON; ports in STUB_DOWN refuse; STUB_404
# ports answer 404 (so `-f` fails, and `-w %{http_code}` prints it).
cat > "$STUB/curl" <<'STUBEOF'
#!/usr/bin/env bash
url="" fail=0 code=0
for a in "$@"; do
  case "$a" in
    http*) url=$a ;;
    -w) code=1 ;;
    --*) ;;
    -*f*) fail=1 ;;
  esac
done
echo "curl $url" >> "$LOG"
if [[ "$url" == */status ]]; then
  printf '%s' "${STUB_STATUS_JSON:-{\"active_profile\":\"idle\",\"switching\":false\}}"
  exit 0
fi
port=${url#*://*:}; port=${port%%/*}
[[ " ${STUB_DOWN:-} " == *" $port "* ]] && exit 7
status=200
[[ " ${STUB_404:-} " == *" $port "* ]] && status=404
(( code )) && printf '%s' "$status"
(( fail && status == 404 )) && exit 22
exit 0
STUBEOF
# sudo: answers the three reads of validate-phase13, logs and ignores the rest
cat > "$STUB/sudo" <<'STUBEOF'
#!/usr/bin/env bash
echo "sudo $*" >> "$LOG"
[[ "$1" == -n ]] && shift
case "$*" in
  "ufw show added") printf "Added user rules (see 'ufw status' for running firewall):\n%b\n" "${STUB_UFW:-(None)}" ;;
  "ss -Hltnp") printf '%b' "${STUB_SS:-}" ;;
  "sshd -T") printf '%b' "${STUB_SSHD_T:-}" ;;
esac
exit 0
STUBEOF
printf '#!/usr/bin/env bash\nexit 0\n' > "$STUB/sleep"
chmod +x "$STUB"/*
export LOG
unset DISABLED_SERVICES JUPYTER_TOKEN

run() { # run <script> [VAR=value ...]: sets OUT and RC
    local script=$1
    shift
    : > "$LOG"
    OUT=$(cd "$REPO" && env PATH="$STUB:$PATH" SSHD_CONFIG="$WORK/sshd_config" PHASE07_TIMEOUT=12 \
          PHASE08_TIMEOUT=4 "$@" timeout 60 bash "scripts/$script" 2>&1 </dev/null)
    RC=$?
    OUT=$(sed 's/\x1b\[[0-9;]*m//g' <<<"$OUT")    # the validate scripts colour their marks
}

# ── phase 08: DISABLED_SERVICES ───────────────────────────────────────────────
echo "phase 08 and DISABLED_SERVICES"
run deploy-phase08.sh DISABLED_SERVICES="mcp-fetch mcp-browser" STUB_PS="n8n mcp-filesystem"
check "deploy: two MCP servers opted out: exits 0"          rc_is 0
check "deploy: they are not started"                        log_lacks 'compose .* up .*mcp-(fetch|browser)'
check "deploy: the others are"                              log_has 'up -d --build n8n mcp-filesystem$'
check "deploy: the summary leaves them out"                 lacks 'MCP fetch '
run deploy-phase08.sh STUB_PS="n8n mcp-filesystem"
check "deploy: nothing opted out: a missing server fails"   rc_is 1
run validate-phase08.sh DISABLED_SERVICES="mcp-fetch,mcp-browser" STUB_PS="n8n mcp-filesystem"
check "validate: an opted-out server that is not there is not checked" lacks 'MCP fetch: initialize'
check "validate: ...and says so"                            says 'mcp-browser is in DISABLED_SERVICES; not checked'
check "validate: the others still are"                      says 'MCP filesystem: initialize'
run validate-phase08.sh DISABLED_SERVICES=mcp-fetch STUB_PS="n8n mcp-fetch"
check "validate: an opted-out server that runs is checked"  says 'MCP fetch: initialize'

# ── phase 13: the SSH rule ────────────────────────────────────────────────────
echo "phase 13 SSH firewall rule"
SS22='LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=900,fd=3))\n'
# ssh_rule <description> <allowed|denied|none> <port> <rules> [ss output]
ssh_rule() {
    local desc=$1 want=$2 port=$3 line
    case $want in
        allowed) line="✓ SSH firewall rule configured (port $port)" ;;
        denied)  line="⊘ SSH port $port is denied" ;;
        none)    line="⊘ SSH firewall rule not found for port $port" ;;
    esac
    run validate-phase13.sh STUB_UFW="$4" STUB_SS="${5-$SS22}"
    check "$desc" says "$line"
}
ssh_rule "port 8322 is not the SSH rule"           none    22 'ufw allow 8322/tcp'
ssh_rule "an address in 10.22.x.x is not either"   none    22 'ufw allow from 10.22.0.0/16 to any port 443 proto tcp'
ssh_rule "a comment naming port 22 is not either"  none    22 "ufw allow 80/tcp comment 'not port 22'"
ssh_rule "no rules"                                none    22 '(None)'
ssh_rule "allow 22/tcp"                            allowed 22 'ufw allow 22/tcp'
ssh_rule "setup-ufw.sh's rule"                     allowed 22 "ufw allow from 192.168.1.0/24 to any port 22 proto tcp comment 'beta-ws: SSH'"
ssh_rule "a limit rule from a network"             allowed 22 'ufw limit from 10.0.0.0/8 to any port 22'
ssh_rule "the OpenSSH app profile"                 allowed 22 'ufw allow OpenSSH'
ssh_rule "the app profile from a network"          allowed 22 'ufw allow from 10.1.0.0/24 to any app OpenSSH'
ssh_rule "a port list"                             allowed 22 'ufw allow from 10.1.0.5 to any port 80,22,443 proto tcp'
ssh_rule "a port range"                            allowed 22 'ufw allow 20:30/tcp'
ssh_rule "all ports from an admin network"         allowed 22 'ufw allow from 192.168.1.50'
ssh_rule "on one interface"                        allowed 22 'ufw allow in on tailscale0 to any port 22'
ssh_rule "udp only"                                none    22 'ufw allow 22/udp'
ssh_rule "outgoing only"                           none    22 'ufw allow out 22/tcp'
ssh_rule "a route rule"                            none    22 'ufw route allow from any to any port 22'
ssh_rule "a source port"                           none    22 'ufw allow from 10.1.0.0/24 port 22'
ssh_rule "only the Docker subnets rule"            none    22 "ufw allow from 172.16.0.0/12 comment 'beta-ws: docker subnet'"
ssh_rule "only a Docker interface"                 none    22 'ufw allow in on docker0'
ssh_rule "deny only"                               denied  22 'ufw deny 22/tcp'
ssh_rule "deny before allow wins"                  denied  22 'ufw deny 22\nufw allow from 10.1.0.0/24 to any port 22'
ssh_rule "allow before deny wins"                  allowed 22 'ufw allow from 10.1.0.0/24 to any port 22\nufw deny 22/tcp'
ssh_rule "a deny for one other host"               allowed 22 'ufw deny from 203.0.113.9 to any port 22\nufw limit 22/tcp'
ssh_rule "the denied source is not let in again"   none    22 'ufw deny from 10.1.0.0/24\nufw allow from 10.1.0.0/24 to any port 22'
SS2222='LISTEN 0 128 [::]:2222 [::]:* users:(("sshd",pid=900,fd=4),("systemd",pid=1,fd=60))\n'
ssh_rule "sshd on 2222: a rule for 22 is not it"   none    2222 'ufw allow 22/tcp' "$SS2222"
ssh_rule "sshd on 2222: its rule"                  allowed 2222 'ufw allow 2222/tcp' "$SS2222"
# forwarding listeners of a session are not the SSH port
ssh_rule "X11 forwarding on loopback is ignored"   allowed 22 'ufw allow 22/tcp' \
    "$SS22"'LISTEN 0 128 127.0.0.1:6010 0.0.0.0:* users:(("sshd",pid=950,fd=9))\n'
check "...no line for port 6010"                   lacks '6010'
run validate-phase13.sh STUB_UFW='ufw allow 2022/tcp' STUB_SS='' STUB_SSHD_T='port 2022\n'
check "no listener seen: sshd -T"                  says '✓ SSH firewall rule configured (port 2022)'
printf '# Port 22\nPort 2200\n' > "$WORK/sshd_config"
run validate-phase13.sh STUB_UFW='ufw allow 2200/tcp' STUB_SS=''
check "no sshd -T either: the config files"        says '✓ SSH firewall rule configured (port 2200)'
rm -f "$WORK/sshd_config"
check "the firewall is only read"                  bash -c '! grep -Ev "^(curl|docker) |^sudo (ufw (status|show added)|-n ss -Hltnp|-n sshd -T)$" "$0"' "$LOG"

# ── phase 07: JupyterLab that is not started on purpose ───────────────────────
echo "phase 07 JupyterLab"
GPU0_BUSY='{"active_profile":"inference-pair-a","switching":false}'
run validate-phase07.sh STUB_PS=label-studio STUB_DOWN=8888 STUB_STATUS_JSON="$GPU0_BUSY"
check "validate: not running while a loadout holds GPU0: not checked" lacks 'JupyterLab container running'
check "validate: ...and says why"                  says "JupyterLab not checked: not running, loadout 'inference-pair-a' holds GPU0"
run validate-phase07.sh STUB_PS=label-studio STUB_DOWN=8888
check "validate: not running with GPU0 free: a failure" says '✗ JupyterLab container running'
run validate-phase07.sh STUB_PS="label-studio jupyterlab" STUB_STATUS_JSON="$GPU0_BUSY"
check "validate: running: checked"                 says '✓ JupyterLab HTTP responding'
env_token changeme
run validate-phase07.sh STUB_PS="label-studio jupyterlab" STUB_DOWN=8888
check "validate: no usable token and not answering: not checked" says "JupyterLab not checked: JUPYTER_TOKEN is empty"
run validate-phase07.sh STUB_PS="label-studio jupyterlab"
check "validate: answering all the same: checked"  says '✓ JupyterLab HTTP responding'

env_token tok-not-a-real-secret
run deploy-phase07.sh STUB_PS=jupyterlab STUB_404=8888
check "deploy: a pre-/jupyter container fails"     rc_is 1
check "deploy: ...says to recreate it"             says 'up -d --force-recreate jupyterlab'
check "deploy: ...without waiting out the limit"   test "$(grep -c '^curl http://localhost:8888' "$LOG")" -eq 1
check "deploy: ...and does not recreate it itself" log_lacks 'compose .* up .*jupyterlab'
env_token changeme
run deploy-phase07.sh STUB_PS=jupyterlab STUB_404=8888
check "deploy: the same with an unusable token: a warning, not a failure" rc_is 0
check "deploy: ...which asks for a token first"    says 'Set a real JUPYTER_TOKEN in docker/.env first'

# ── wait-helpers: the probe's own time counts ─────────────────────────────────
echo "wait-helpers limits"
SLOW="$WORK/slow"
mkdir -p "$SLOW"
# a hanging port: each probe takes all of --max-time (real sleep)
cat > "$SLOW/curl" <<'STUBEOF'
#!/usr/bin/env bash
while [ $# -gt 0 ]; do [ "$1" = --max-time ] && { sleep "$2"; break; }; shift; done
exit 28
STUBEOF
printf '#!/usr/bin/env bash\nsleep 3\necho false\n' > "$SLOW/docker"
chmod +x "$SLOW"/*
timed() { # timed <function> <args...>: sets RC and TOOK (seconds)
    local start=$SECONDS
    PATH="$SLOW:$PATH" timeout 60 bash -c 'set -euo pipefail; source "$0"; "$@"' \
        "$ROOT/scripts/lib/wait-helpers.sh" "$@"
    RC=$?
    TOOK=$(( SECONDS - start ))
    OUT="took ${TOOK}s, exit $RC"
}
# counting sleeps only, these took about 19 s and 18 s
timed wait_for_url http://localhost:1/ 4 2
check "wait_for_url: gives up"                     rc_is 1
check "wait_for_url: near its 4 s limit"           test "$TOOK" -le 9
timed wait_for_containers 6 nothing
check "wait_for_containers: gives up"              rc_is 1
check "wait_for_containers: near its 6 s limit"    test "$TOOK" -le 12

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
