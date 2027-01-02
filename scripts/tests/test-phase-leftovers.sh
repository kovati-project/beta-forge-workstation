#!/usr/bin/env bash
# Test harness for #455 and #469: deploy and validate leftovers.
#   phase 09, 13  a database that is already there is never recreated (#233);
#                 a missing one is created
#   phase 09      a volume that was never initialised gets the first start again;
#                 an initialised one is left alone; missing roles and a Langfuse
#                 that never answers are said
#   phase 08, 13  a container that is restarting after a crash is not running
#   phase 08, 11  DISABLED_SERVICES is honoured by deploy and validate
#   phase 13      the SSH rule check looks at the port sshd uses and at the rules,
#                 not for "22" anywhere in the output, and says when it cannot
#   validate      containers are matched by their exact name
#   phase 07      validate does not require a JupyterLab that deploy does not
#                 start; a pre-/jupyter container is named at once, by deploy
#                 and validate, with the command that recreates it
#   wait-helpers  a hanging probe counts towards the limit; a limit that is not a
#                 whole number still ends
#
# The scripts run in a throwaway repo against stub `docker`, `curl`, `sudo`, `ip`
# and `sleep`. Nothing touches Docker, the network or the firewall.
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
for s in deploy-phase07 deploy-phase08 deploy-phase11 validate-phase07 validate-phase08 \
         validate-phase11 validate-phase12 validate-phase13 security-hardening-audit setup-ufw; do
    cp "$ROOT/scripts/$s.sh" "$REPO/scripts/"
done
sed -i "s#/data/#$WORK/data/#g" "$REPO"/scripts/deploy-phase0*.sh
cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
sed -i "s#/data/#$WORK/data/#g" "$REPO"/scripts/lib/caddy-ca.sh   # never the host's Caddy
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
# docker: STUB_PS = the running containers. Of those, STUB_RESTARTING are restarting after
# a crash, STUB_BOUNCING have a new start time at every look, and STUB_SETTLES are
# restarting at the first two looks only.
cat > "$STUB/docker" <<'STUBEOF'
#!/usr/bin/env bash
echo "docker $*" >> "$LOG"
case "$1" in
  ps) for n in ${STUB_PS:-}; do echo "$n"; done ;;
  version) echo "${STUB_DOCKER_VERSION-29.10.2}" ;;
  inspect)
    # only the state is answered; no labels, so remove_orphan finds nothing, except for
    # STUB_LEFTOVER (stopped) and STUB_LEFTOVER_RUNNING: containers of another project
    n=${!#}
    if [[ "$n" == "${STUB_LEFTOVER:-}" || "$n" == "${STUB_LEFTOVER_RUNNING:-}" ]] &&
       [[ "$*" != *State.Status* && "$*" != *State.Restarting* ]]; then
      [[ "$*" != *compose.project* ]] || echo elsewhere
      [[ "$*" != *'{{.State.Running}}'* ]] || { [[ "$n" == "${STUB_LEFTOVER:-}" ]] && echo false || echo true; }
      exit 0
    fi
    [[ "$*" != *'{{.State.Status}} {{if .State.Health}}'* ]] || { echo "running healthy"; exit 0; }
    [[ "$*" == *State.Running* && " ${STUB_PS:-} " == *" $n "* ]] || exit 1
    [[ "$*" == *State.Restarting* ]] || { echo true; exit 0; }
    looks=$(grep -c "^docker inspect .*State.Restarting.* $n\$" "$LOG")
    restarting=false started=t0
    [[ " ${STUB_RESTARTING:-} " != *" $n "* ]] || restarting=true
    [[ " ${STUB_BOUNCING:-} " != *" $n "* ]] || started=t$looks
    [[ " ${STUB_SETTLES:-} " != *" $n "* ]] || (( looks > 2 )) || restarting=true
    echo "none true $restarting $started" ;;
esac
exit 0
STUBEOF
# curl: /status answers STUB_STATUS_JSON; ports in STUB_DOWN refuse; STUB_404
# ports answer 404 (so `-f` fails, and `-w %{http_code}` prints it), STUB_401 ports 401.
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
[[ " ${STUB_LATE:-} " == *" $port "* ]] && (( $(grep -cxF "curl $url" "$LOG") < 3 )) && exit 7
status=200
[[ " ${STUB_404:-} " == *" $port "* ]] && status=404
[[ " ${STUB_401:-} " == *" $port "* ]] && status=401
(( code )) && printf '%s' "$status"
(( fail && status >= 400 )) && exit 22
exit 0
STUBEOF
# sudo: answers the reads of validate-phase13, logs and ignores the rest.
# STUB_SUDO_REFUSE=1: `sudo -n` finds no cached credentials and fails.
cat > "$STUB/sudo" <<'STUBEOF'
#!/usr/bin/env bash
echo "sudo $*" >> "$LOG"
[[ -z "${STUB_SUDO_REFUSE:-}" ]] || { echo "sudo: a password is required" >&2; exit 1; }
[[ "$1" == -n ]] && shift
case "$*" in
  "ufw status") echo "Status: active" ;;
  "ufw show added") printf "Added user rules (see 'ufw status' for running firewall):\n%b\n" "${STUB_UFW:-(None)}" ;;
  "ss -Hltnp") printf '%b' "${STUB_SS:-}" ;;
  "sshd -T") printf '%b' "${STUB_SSHD_T:-}" ;;
esac
exit 0
STUBEOF
# ip: this host has one LAN address; STUB_IP replaces the list
cat > "$STUB/ip" <<'STUBEOF'
#!/usr/bin/env bash
printf '%b' "${STUB_IP:-1: lo    inet 127.0.0.1/8 scope host lo\n2: eno1    inet 192.168.1.103/24 brd 192.168.1.255 scope global eno1\n3: docker0    inet 172.17.0.1/16 scope global docker0\n}"
STUBEOF
printf '#!/usr/bin/env bash\necho "sleep $*" >> "$LOG"\n' > "$STUB/sleep"
chmod +x "$STUB"/*
export LOG
unset DISABLED_SERVICES JUPYTER_TOKEN

: > "$WORK/Caddyfile"       # the deployed one: never the host's
run() { # run <script> [VAR=value ...]: sets OUT and RC
    local script=$1
    shift
    : > "$LOG"
    OUT=$(cd "$REPO" && env PATH="$STUB:$PATH" SSHD_CONFIG="$WORK/sshd_config" PHASE07_TIMEOUT=12 \
          CADDYFILE="$WORK/Caddyfile" \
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
check "deploy: ...and leaves out mcp-code-exec, not started"  lacks 'MCP code-exec'
run deploy-phase08.sh ENABLE_MCP_CODE_EXEC=1 STUB_PS="n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay mcp-code-exec"
check "deploy: ENABLE_MCP_CODE_EXEC=1: exits 0"             rc_is 0
check "deploy: ...starts mcp-code-exec"                     log_has 'up -d --build .*mcp-code-exec$'
check "deploy: ...and lists it in the summary"              says 'MCP code-exec    → mcp-code-exec:3102/mcp'
run deploy-phase08.sh STUB_PS="n8n mcp-filesystem"
check "deploy: nothing opted out: a missing server fails"   rc_is 1
# every server is up, so only the refusal can fail the run
run deploy-phase08.sh STUB_PS="n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay" STUB_LEFTOVER=n8n STUB_LEFTOVER_RUNNING=mcp-relay
check "deploy: a running container of another project: fails"  rc_is 1
check "deploy: ...it is named"                               says 'REFUSING to remove running container mcp-relay'
check "deploy: ...and nothing is removed, n8n before it neither" log_lacks '^docker rm'
# a crash loop: `docker ps` lists a container that is restarting
MCP_ALL="n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay"
pauses() { [[ "$(grep -c '^sleep ' "$LOG")" -eq "$1" ]]; }
run deploy-phase08.sh STUB_PS="$MCP_ALL"
check "deploy: all servers stay up: exits 0"                rc_is 0
check "deploy: ...after one 5 s look for all of them"       pauses 5
run deploy-phase08.sh STUB_PS="$MCP_ALL" STUB_RESTARTING="mcp-fetch mcp-browser"
check "deploy: restarting servers: fails"                   rc_is 1
check "deploy: ...one is named"                             says '✗ mcp-fetch not running (or restarting)'
check "deploy: ...and the other"                            says '✗ mcp-browser not running (or restarting)'
check "deploy: ...the others still count"                   says '✓ n8n running'
check "deploy: ...and the count says so"                    says '4/6 services running'
check "deploy: ...10 s at most, not for each"               pauses 10
run deploy-phase08.sh STUB_PS="$MCP_ALL" STUB_BOUNCING=mcp-relay
check "deploy: a new start time at every look: fails"       rc_is 1
check "deploy: ...and it is named"                          says '✗ mcp-relay not running (or restarting)'
run deploy-phase08.sh STUB_PS="$MCP_ALL" STUB_SETTLES=mcp-fetch
check "deploy: one restart, then steady: exits 0"           rc_is 0
# mcp-fetch and mcp-browser need the isolated gateway mode of Docker 28 (#68)
for version in 27.5.1 ""; do
    run deploy-phase08.sh STUB_DOCKER_VERSION="$version" STUB_PS="n8n mcp-filesystem mcp-fetch mcp-browser mcp-egress mcp-relay"
    check "deploy: Docker '$version': refused"                  rc_is 1
    check "deploy: ...and says why"                             says 'mcp-fetch and mcp-browser need Docker 28 or newer'
    check "deploy: ...before anything is started"               log_lacks 'compose .* up '
done
run deploy-phase08.sh STUB_DOCKER_VERSION=27.5.1 DISABLED_SERVICES="mcp-fetch mcp-browser" STUB_PS="n8n mcp-filesystem"
check "deploy: Docker 27 is fine with both opted out"       rc_is 0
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
check "the firewall is only read, never asking for a password" \
    bash -c '! grep -Ev "^(curl|docker) |^sudo -n (ufw (status|show added)|ss -Hltnp|sshd -T)$" "$0"' "$LOG"

# rules that let no IPv4 operator in (#469)
ssh_rule "an IPv6-only source, all ports"          none    22 'ufw allow from fe80::/10'
ssh_rule "an IPv6-only source, the port"           none    22 'ufw allow from 2001:db8::/32 to any port 22'
ssh_rule "from this host only"                     none    22 'ufw allow from 127.0.0.1'
ssh_rule "from the loopback network"               none    22 'ufw limit from 127.0.0.0/8 to any port 22'
ssh_rule "to a multicast address"                  none    22 'ufw allow to 224.0.0.251'
ssh_rule "to another host's address"               none    22 'ufw allow to 10.9.9.9 port 22'
ssh_rule "to the Docker bridge only"               none    22 'ufw allow to 172.17.0.1 port 22'
ssh_rule "to this host's address"                  allowed 22 'ufw allow from 10.1.0.0/24 to 192.168.1.103 port 22'
ssh_rule "to this host's network"                  allowed 22 'ufw allow to 192.168.1.0/24 port 22'
ssh_rule "an interface deny before the allow"      denied  22 'ufw deny in on eno1 to any port 22\nufw allow 22/tcp'
ssh_rule "...of all ports"                         denied  22 'ufw deny in on eno1\nufw allow from 10.1.0.0/24 to any port 22'
ssh_rule "...the same interface allowed later"     denied  22 'ufw deny in on eno1 to any port 22\nufw allow in on eno1 to any port 22'
ssh_rule "...another interface allowed by name"    allowed 22 'ufw deny in on eno1 to any port 22\nufw allow in on tailscale0 to any port 22'
ssh_rule "a deny to this address before the allow" denied  22 'ufw deny to 192.168.1.103 port 22\nufw limit 22/tcp'
ssh_rule "a deny to another address"               allowed 22 'ufw deny to 10.9.9.9 port 22\nufw allow 22/tcp'
ssh_rule "a deny on a Docker interface"            allowed 22 'ufw deny in on docker0 to any port 22\nufw allow 22/tcp'
ssh_rule "an interface deny after the allow"       allowed 22 'ufw allow 22/tcp\nufw deny in on eno1 to any port 22'

# what setup-ufw.sh itself writes must pass: the commands of its dry run
mkdir -p "$WORK/ufwbin" "$WORK/ufw-etc"
for c in ufw ss sudo ip systemctl; do printf '#!/usr/bin/env bash\nexit 1\n' > "$WORK/ufwbin/$c"; done
chmod +x "$WORK/ufwbin"/*
setup_ufw_rules_pass() { # setup_ufw_rules_pass <port> <setup-ufw.sh args...>
    local port=$1 rules
    shift
    rules=$(env -u SSH_CONNECTION -u SSH_CLIENT PATH="$WORK/ufwbin:$PATH" UFW_ETC_DIR="$WORK/ufw-etc" \
            SSHD_CONFIG="$WORK/sshd_config" bash "$REPO/scripts/setup-ufw.sh" "$@" 2>&1 \
            | sed -n 's/^ *\[dry-run\] \(ufw allow .*\)/\1/p')
    OUT=$rules
    [[ -n "$rules" ]] && [[ "$(PATH="$STUB:$PATH" bash -c 'source "$0"; ufw_ssh_rule "$1"' \
        "$ROOT/scripts/lib/ssh-access.sh" "$port" <<<"$rules")" == allowed ]]
}
rm -f "$WORK/sshd_config"
check "setup-ufw.sh: a management network"          setup_ufw_rules_pass 22 --allow-from 192.168.1.0/24
check "setup-ufw.sh: with --docker-user"            setup_ufw_rules_pass 22 --allow-from 192.168.1.0/24 --docker-user
check "setup-ufw.sh: one admin host"                setup_ufw_rules_pass 22 --allow-from 192.168.1.50
check "setup-ufw.sh: a network in 172.16.0.0/12"    setup_ufw_rules_pass 22 --allow-from 172.20.0.0/24 --no-docker-subnets
check "setup-ufw.sh: another SSH port"              setup_ufw_rules_pass 2222 --allow-from 10.1.0.0/24 --allow-from 10.2.0.7 --ssh-port 2222

# sudo refused: not being able to read is not "not there" (#469)
run validate-phase13.sh STUB_SUDO_REFUSE=1
check "sudo refused: the rules could not be read"   says 'SSH firewall rule not checked: the ufw rules could not be read'
check "...not: not found"                           lacks 'SSH firewall rule not found'
check "...and the status likewise"                  says 'UFW status could not be read'
check "...not: not enabled"                         lacks 'UFW firewall not enabled'
check "...no sudo call that can prompt"             log_lacks '^sudo [^-]'

# ── phase 11: DISABLED_SERVICES ───────────────────────────────────────────────
echo "phase 11 and DISABLED_SERVICES"
run deploy-phase11.sh DISABLED_SERVICES=openhands
check "deploy: openhands opted out: exits 0"        rc_is 0
check "deploy: it is not started"                   log_lacks 'compose .* up '
check "deploy: ...and says so"                      says 'openhands is in DISABLED_SERVICES; not starting it'
run deploy-phase11.sh
check "deploy: otherwise it is"                     log_has 'up -d openhands$'
run validate-phase11.sh DISABLED_SERVICES=openhands
check "validate: opted out and not there: not checked" lacks 'OpenHands container'
check "validate: ...nor its port"                   lacks 'OpenHands responding'
run validate-phase11.sh DISABLED_SERVICES=openhands STUB_PS=openhands
check "validate: opted out but running: checked"    says '✓ OpenHands container running'

# ── exact container names ─────────────────────────────────────────────────────
echo "exact container names"
run validate-phase11.sh STUB_PS=openhands-runtime-abc123
check "phase 11: a sandbox container is not OpenHands" says '✗ OpenHands container not running'
run validate-phase12.sh STUB_PS=whisper-watch
check "phase 12: another name is not Whisper"       says 'Whisper container not running'
run validate-phase12.sh STUB_PS=whisper
check "phase 12: whisper is"                        says '✓ Whisper container running'

# ── phase 12 without a working Whisper (#591) ────────────────────────────────
echo "validate-phase12.sh: the round trip never ends the script"
run validate-phase12.sh STUB_PS="piper piper-openai" STUB_DOWN=9099
check "Whisper not running: the round trip is skipped" says 'Round trip skipped (Whisper is not running)'
check "...and the summary is printed"               says 'Automated checks:'
check "...and the manual checklist"                 says 'Manual verification checklist:'
run validate-phase12.sh STUB_PS="piper piper-openai whisper" STUB_DOWN=9099
check "Whisper running but not answering: a failure" says '✗ Round trip mismatch: no response'
check "...and the summary is printed"               bash -c 'grep -Eq "^Automated checks: [0-9]+ passed, [1-9][0-9]* failed" <<<"$0"' "$OUT"
for s in validate-phase13.sh security-hardening-audit.sh; do
    run "$s" STUB_PS="authentik-postgres authentik-redis authentik-worker"
    check "$s: postgres and redis alone are not the Authentik server" \
        bash -c '! grep -Eq "✓ Authentik (server|service) running" <<<"$0"' "$OUT"
    check "$s: ...they count for themselves"        says '✓ Authentik PostgreSQL running'
    run "$s" STUB_PS=authentik
    check "$s: the server alone is found"           bash -c 'grep -Eq "✓ Authentik (server|service) running" <<<"$0"' "$OUT"
    check "$s: ...and it is not its database"       says '✗ Authentik PostgreSQL not running'
done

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
run validate-phase07.sh STUB_PS="label-studio jupyterlab" STUB_404=8888
check "validate: a pre-/jupyter container fails"   says '✗ JupyterLab HTTP responding'
check "validate: ...says to recreate it"           says 'docker compose -f docker/compose.training.yml up -d --force-recreate jupyterlab'
check "validate: ...and does not recreate it itself" log_lacks 'compose .* up .*jupyterlab'
run validate-phase07.sh STUB_PS="label-studio jupyterlab" STUB_DOWN=8888
check "validate: not answering at all: no recreate hint" lacks 'force-recreate'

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

# The storage step's NOTEs on file owners are shown again after everything else.
STORAGE_STUB="$REPO/scripts/setup-storage-phase07.sh"
cat > "$STORAGE_STUB" <<'STUBEOF'
#!/usr/bin/env bash
echo "Creating directories"
echo "NOTE: root owns files or folders in /x"
echo "  sudo find /x -user root"
echo ""
echo "Storage done"
exit "${STUB_STORAGE_RC:-0}"
STUBEOF
note=$'NOTE: root owns files or folders in /x\n  sudo find /x -user root'
ends_with_note() { [[ "$OUT" == *"$note" ]]; }
notes() { grep -c '^NOTE: root owns' <<<"$OUT"; }
env_token tok-not-a-real-secret
run deploy-phase07.sh STUB_PS=jupyterlab
check "deploy: the storage output is shown"          says 'Storage done'
check "deploy: its NOTE once more at the end"        ends_with_note
check "deploy: ...so twice in all"                   test "$(notes)" = 2
run deploy-phase07.sh STUB_PS=jupyterlab STUB_404=8888
check "deploy: also when the deploy fails"           rc_is 1
check "deploy: ...at the end"                        ends_with_note
run deploy-phase07.sh STUB_STORAGE_RC=3
check "deploy: a failing storage step ends it"       rc_is 3
check "deploy: ...with its output"                   says 'Storage done'
check "deploy: ...before the compose check"          lacks '[3/4]'
printf '#!/usr/bin/env bash\nexit 0\n' > "$STORAGE_STUB"
run deploy-phase07.sh STUB_PS=jupyterlab
check "deploy: no NOTE, nothing added"               lacks 'NOTE: root owns'
env_token changeme

# ── phases 09 and 13 leave existing databases alone (#233) ───────────────────
echo "phases 09 and 13 and the databases"
cp "$ROOT"/scripts/{deploy-phase09,validate-phase09,deploy-phase13}.sh "$REPO/scripts/"
sed -i "s#/data/#$WORK/data/#g" "$REPO"/scripts/deploy-phase09.sh "$REPO"/scripts/deploy-phase13.sh
printf '#!/usr/bin/env bash\nexit 0\n' > "$REPO/scripts/setup-minio-buckets.sh"
: > "$REPO/scripts/setup-qdrant.py"
mkdir -p "$REPO/configs/postgres" "$WORK/dbbin"
echo "-- stub" > "$REPO/configs/postgres/init.sql"
chmod 600 "$REPO/configs/postgres/init.sql"
env_token tok-not-a-real-secret
# docker: STUB_HAVE = database containers that exist; STUB_STALE = those made from
# an older image and definition; STUB_UNHEALTHY = those whose healthcheck fails.
# STUB_RESTARTING = restarting after a crash. The postgres volume is there with
# STUB_HAVE or STUB_VOLUME; its directory is STUB_PGDATA (default: one with a
# PG_VERSION), and the script's look into it runs there. STUB_PROBE_FAIL=1: that
# look fails; STUB_PROBE_HANG=1: it answers only after 5 s. STUB_PG_ABSENT: the
# roles postgres lacks, of which it names those the query asks about.
# The mode of init.sql at each `up` of postgres goes to the log.
cat > "$WORK/dbbin/docker" <<'STUBEOF'
#!/usr/bin/env bash
echo "docker $*" >> "$LOG"
in_list() { [[ " $1 " == *" $2 "* ]]; }
last=${!#}
case "$1" in
  compose)
    file=""; prev=""
    for a in "$@"; do [[ "$prev" == -f ]] && file=$a; prev=$a; done
    [[ " $* " != *" up "* || " $* " != *" postgres "* || "$file" != *storage* ]] \
        || echo "init.sql at up: $(stat -c %a "$PG_INIT_FILE")" >> "$LOG"
    case " $* " in
      *" config --services "*)
        awk '/^services:/ {s=1; next} /^[a-z]/ {s=0}
             s && /^  [a-z0-9-]+:[ ]*$/ {n=$1; sub(/:$/, "", n); print n}' "$file" ;;
      *" config --hash "*) echo "$last newhash" ;;
      *" config "*) printf 'services:\n  %s:\n    image: stub/%s:new\n' "$last" "$last" ;;
    esac ;;
  volume) [[ -n "${STUB_HAVE:-}${STUB_VOLUME:-}" ]] || exit 1 ;;
  exec) [[ -z "${STUB_PG_DOWN:-}" ]] || exit 1
        if [[ "$*" == *psql* ]]; then
          missing=""
          for r in ${STUB_PG_ABSENT:-}; do [[ "$*" != *"'$r'"* ]] || missing="${missing:+$missing }$r"; done
          echo "$missing"
        fi ;;
  run) if [[ "$*" == *PG_VERSION* ]]; then
         [[ -z "${STUB_PROBE_FAIL:-}" ]] || exit 125
         # output closed: a sleep left behind by a kill must not hold the script's pipe
         [[ -z "${STUB_PROBE_HANG:-}" ]] || command -p sleep 5 > /dev/null 2>&1
         script=$last
         sh -c "${script//\/pgdata/${STUB_PGDATA:-$PGDATA_DEFAULT}}"
       fi ;;
  image) echo sha:new ;;
  inspect)
    case "$*" in
      # remove_orphan: the containers there are belong to the project of their phase
      *compose.project*)
        case "$last" in authentik*) echo ai-auth-stack ;; *) echo ai-storage ;; esac ;;
      "inspect --type container "*) in_list "${STUB_HAVE:-}" "$last" || exit 1 ;;
      *State.Health*)
        health=healthy restarting=false
        ! in_list "${STUB_UNHEALTHY:-}" "$last" || health=unhealthy
        ! in_list "${STUB_RESTARTING:-}" "$last" || restarting=true
        echo "$health true $restarting t0" ;;
      *config-hash*) if in_list "${STUB_STALE:-}" "$last"; then echo oldhash; else echo newhash; fi ;;
      *'{{.Image}}'*) if in_list "${STUB_STALE:-}" "$last"; then echo sha:old; else echo sha:new; fi ;;
      *Config.Image*) echo "stub/x:old" ;;
      *) exit 1 ;;   # remove_orphan: no container of another project
    esac ;;
  ps) for n in authentik authentik-worker authentik-postgres authentik-redis; do echo "$n"; done ;;
esac
exit 0
STUBEOF
printf '#!/usr/bin/env bash\nexit 0\n' > "$WORK/dbbin/caddy"   # never the host's `caddy trust`
# timeout: the real one, with the 60 s limit of a docker call cut to 1 s
cat > "$WORK/dbbin/timeout" <<'STUBEOF'
#!/usr/bin/env bash
a=("$@")
for i in "${!a[@]}"; do
  [[ "${a[i]}" != 60 || "${a[i+1]:-}" != docker ]] || { echo "timeout $*" >> "$LOG"; a[i]=1; }
done
exec "$REAL_TIMEOUT" "${a[@]}"
STUBEOF
REAL_TIMEOUT=$(command -v timeout)
export REAL_TIMEOUT
chmod +x "$WORK"/dbbin/*
export PG_INIT_FILE="$REPO/configs/postgres/init.sql" PGDATA_DEFAULT="$WORK/pgdata"
mkdir -p "$PGDATA_DEFAULT"
echo 16 > "$PGDATA_DEFAULT/PG_VERSION"
db() { # db <script> [VAR=value ...]
    local script=$1
    shift
    run "$script" PATH="$WORK/dbbin:$STUB:$PATH" PHASE09_TIMEOUT=4 PHASE09_PG_TIMEOUT=4 PHASE13_AUTHENTIK_TIMEOUT=4 "$@"
}
# ups <stack>: the arguments of every `compose ... up` on it
ups() { sed -n "s/^docker compose -f .*compose\.$1\.yml up //p" "$LOG"; }
has_up() { grep -qxF -- "$2" < <(ups "$1"); }
# no `up` may be able to recreate an existing database: none names one without
# --no-recreate, and none is without a service list
no_db_recreate() {
    local may
    may=$({ ups storage; ups auth; } | grep -v -- --no-recreate)
    ! grep -Eq -- ' (postgres|qdrant)( |$)|^-d$' <<<"$may"
}
init_mode() { [[ "$(stat -c %a "$REPO/configs/postgres/init.sql")" == 600 ]]; }

db deploy-phase09.sh
check "phase09, fresh install: exits 0"                     rc_is 0
check "phase09, prints the ingest venv interpreter (#26)" says 'ingest-venv/bin/python scripts/ingest-documents.py'
check "...Open WebUI needs no setup, and its Qdrant address" says 'http://qdrant:6333, inside the Docker network'
check "...not a loopback address to type into it"           lacks 'Admin → Documents'
check "...postgres and qdrant are created, with their deps" has_up storage '-d --no-recreate qdrant postgres'
check "...minio runs after its init"                        has_up storage '-d minio'
check "...langfuse is started"                              has_up storage '-d --no-deps langfuse'
check "...no database can be recreated"                     no_db_recreate
check "...init.sql is mode 600 again"                       init_mode
check "...nothing to update by hand"                        lacks 'Manual update needed'

db validate-phase09.sh
check "validate-phase09, prints the venv creation (#26)"    says 'python3 -m venv ~/.local/share/beta-forge/ingest-venv'
check "...and the pip install"                              says 'ingest-venv/bin/pip install requests qdrant-client pypdf cryptography'
check "...and the venv interpreter"                         says 'ingest-venv/bin/python scripts/ingest-documents.py'
check "...and the Qdrant address Open WebUI has"            says "$(sed -n 's/^ *- QDRANT_URI=//p' "$ROOT/docker/compose.webui.yml") and the model"
check "...not one inside its own container"                 lacks 'URL: http://localhost:6333'

db deploy-phase09.sh STUB_HAVE="postgres qdrant" STUB_STALE="postgres qdrant"
check "phase09, databases behind the repo: exits 0"         rc_is 0
check "...they are only started"                            has_up storage '-d --no-recreate --no-deps qdrant postgres'
check "...no database can be recreated"                     no_db_recreate
check "...says how to recreate postgres"                    says 'compose.storage.yml up -d --no-deps postgres'
check "...and qdrant, with its init"                        says 'compose.storage.yml up -d qdrant'
check "...stopping it first, with 60 s"                    says 'docker stop -t 60 qdrant && docker compose'
check "...after a backup"                                   says 'Back up first: bash scripts/backup.sh volumes'
check "...the other services are still applied"             has_up storage '-d --no-deps langfuse'

db deploy-phase09.sh STUB_HAVE="postgres qdrant"
check "phase09, current databases: no manual step"          lacks 'Manual update needed'
check "...and none is recreated"                            no_db_recreate

db deploy-phase09.sh STUB_HAVE=postgres
check "phase09, only qdrant missing: postgres is kept"      has_up storage '-d --no-recreate --no-deps postgres'
check "...qdrant is created"                                has_up storage '-d --no-recreate qdrant'

# a collection that does not match stays so however often the setup is run
echo 'raise SystemExit(1)' > "$REPO/scripts/setup-qdrant.py"
db deploy-phase09.sh
check "phase09, collection setup fails: exits 1"            rc_is 1
check "...and points at what was reported"                  says 'fix what is reported above, then run this phase again'
check "...not at running the setup again as it is"          lacks 're-run: python3 scripts/setup-qdrant.py'
: > "$REPO/scripts/setup-qdrant.py"

db deploy-phase09.sh DISABLED_SERVICES=langfuse
check "phase09, langfuse opted out: exits 0"                rc_is 0
check "...it is not started"                                log_lacks 'compose .* up .*langfuse'
check "...and says so"                                      says 'Langfuse is in DISABLED_SERVICES; not started'

# docker/.env is read, not run: an exported DISABLED_SERVICES wins over the file's
printf 'DISABLED_SERVICES=\n' > "$REPO/docker/.env"
db deploy-phase09.sh DISABLED_SERVICES=langfuse
check "phase09, exported opt-out over an empty one in .env"  rc_is 0
check "...langfuse is not started"                          log_lacks 'compose .* up .*langfuse'
# ...and a space separated list without quotes is not a command
printf 'DISABLED_SERVICES=langfuse mcp-fetch\n' > "$REPO/docker/.env"
printf '#!/usr/bin/env bash\necho "mcp-fetch $*" >> "$LOG"\nexit 127\n' > "$WORK/dbbin/mcp-fetch"
chmod +x "$WORK/dbbin/mcp-fetch"
db deploy-phase09.sh
check "phase09, unquoted list in .env: exits 0"             rc_is 0
check "...no word of it is run"                             log_lacks '^mcp-fetch'
check "...langfuse is not started"                          log_lacks 'compose .* up .*langfuse'
rm "$WORK/dbbin/mcp-fetch"
env_token tok-not-a-real-secret

# what depends on an unhealthy database is not started; the rest is
started() { grep -Eq -- "(^| )$2( |\$)" < <(ups "$1"); }
not_started() { ! started "$1" "$2"; }

for d in postgres qdrant; do
    db deploy-phase09.sh STUB_HAVE="postgres qdrant" STUB_UNHEALTHY="$d" DB_WAIT_TIMEOUT=4
    check "phase09, unhealthy $d: fails"                    rc_is 1
    check "...and names it"                                 says "$d is not healthy"
    check "...without claiming the containers started"      lacks 'Containers started'
    check "...or going on to the service checks"            lacks 'Setup Complete'
    check "...without recreating it"                        no_db_recreate
    check "...minio, which needs no database, is started"   started storage minio
    if [[ "$d" == postgres ]]; then
        check "...langfuse, which needs it, is not"         not_started storage langfuse
        check "...and the message says so"                  says 'Not started: langfuse, which depends on postgres.'
    else
        check "...langfuse, which does not need it, is"     started storage langfuse
        check "...and nothing is reported as held back"     lacks 'Not started:'
    fi
done

db deploy-phase09.sh STUB_HAVE="postgres qdrant" STUB_UNHEALTHY="postgres qdrant" DB_WAIT_TIMEOUT=4
check "phase09, both unhealthy: each is named"              eval 'says "postgres is not healthy" && says "qdrant is not healthy"'
check "...langfuse is held back for postgres only"          says 'Not started: langfuse, which depends on postgres.'

db deploy-phase09.sh STUB_UNHEALTHY=postgres DB_WAIT_TIMEOUT=4
check "phase09, first init, unhealthy postgres: fails"      rc_is 1
check "...langfuse is not started"                          not_started storage langfuse
check "...init.sql is mode 600 again"                       init_mode

for v in 3601 99999999999999999999; do
    db deploy-phase09.sh PHASE09_PG_TIMEOUT=$v STUB_PG_DOWN=1
    check "phase09, PHASE09_PG_TIMEOUT=$v: cut to 3600"    says 'PHASE09_PG_TIMEOUT is over 3600; using 3600.'
    check "...for the first-init wait too"                  says 'PostgreSQL not ready after 3600s'
    check "...with no word about DB_WAIT_TIMEOUT"           lacks 'DB_WAIT_TIMEOUT is not'
done
# zero-padded, as for every wait setting: one to four digits, else not a number
db deploy-phase09.sh PHASE09_PG_TIMEOUT=0090 STUB_PG_DOWN=1
check "phase09, PHASE09_PG_TIMEOUT=0090 is 90"              says 'PostgreSQL not ready after 90s'
for v in 00090 05000 009999; do
    db deploy-phase09.sh PHASE09_PG_TIMEOUT=$v STUB_PG_DOWN=1
    check "phase09, PHASE09_PG_TIMEOUT=$v is not a number"  says 'PHASE09_PG_TIMEOUT is not a whole number from 0 to 3600; using 180.'
    check "...so it is not said to be over 3600"            lacks 'is over 3600'
done
db deploy-phase09.sh PHASE09_PG_TIMEOUT=soon
check "phase09, PHASE09_PG_TIMEOUT that is no number: 180"  says 'PHASE09_PG_TIMEOUT is not a whole number from 0 to 3600; using 180.'
check "...and the phase goes on"                            rc_is 0

db deploy-phase13.sh
check "phase13, fresh install: exits 0"                     rc_is 0
check "...authentik's postgres is created"                  has_up auth '-d --no-recreate postgres'
check "...redis is started"                                 has_up auth '-d --no-deps redis'
check "...then authentik"                                   has_up auth '-d --no-deps authentik authentik-worker'
check "...no database can be recreated"                     no_db_recreate

db deploy-phase13.sh STUB_HAVE=authentik-postgres STUB_STALE=authentik-postgres
check "phase13, database behind the repo: exits 0"          rc_is 0
check "...it is only started"                               has_up auth '-d --no-recreate --no-deps postgres'
check "...no database can be recreated"                     no_db_recreate
check "...says how to recreate it"                          says 'compose.auth.yml up -d --no-deps postgres'

db deploy-phase13.sh STUB_HAVE=authentik-postgres STUB_UNHEALTHY=authentik-postgres DB_WAIT_TIMEOUT=4
check "phase13, unhealthy database: fails"                  rc_is 1
check "...and names it"                                     says 'authentik-postgres is not healthy'
check "...without recreating it"                            no_db_recreate
check "...authentik is not started"                         not_started auth authentik
check "...nor its worker"                                   not_started auth authentik-worker
check "...redis, which needs no database, is"               started auth redis
check "...and the message says so"                          eval 'says "Not started: authentik, which depends on authentik-postgres." && says "Not started: authentik-worker, which depends on authentik-postgres."'

db deploy-phase13.sh STUB_HAVE=authentik-postgres STUB_UNHEALTHY=authentik-redis DB_WAIT_TIMEOUT=4
check "phase13, unhealthy redis: fails"                     rc_is 1
check "...and names it"                                     says 'ERROR: authentik-redis is not healthy'
check "...authentik is not started"                         not_started auth authentik
check "...nor its worker"                                   not_started auth authentik-worker
check "...redis is not protected from a recreate"           has_up auth '-d --no-deps redis'

# ── phase 09: the volume is there, is PostgreSQL initialised? ────────────────
# init.sql is 600 and holds passwords: it is opened only for a first start.
up_mode() { log_has "^init.sql at up: $1\$" && log_lacks "^init.sql at up: $2\$"; }
FIRST_WAIT='First PostgreSQL initialisation'
PROBE='^docker run .* -v ai-storage_postgres-data:/pgdata:ro '
mkdir -p "$WORK/pg-empty" "$WORK/pg-lost/lost+found" "$WORK/pg-files/base" "$WORK/pg-cut/base" \
    "$WORK/pg-dot"
: > "$WORK/pg-cut/PG_VERSION"   # the image takes an empty one for none
: > "$WORK/pg-dot/.hidden"      # initdb counts it

db deploy-phase09.sh
check "phase09, no volume yet: init.sql readable at up"     up_mode 644 600
check "...600 again afterwards"                             init_mode
check "...and no look into a volume, which would make it"   log_lacks "$PROBE"

# the first start failed after the volume was made (a busy port, Ctrl-C)
db deploy-phase09.sh STUB_HAVE=postgres STUB_PGDATA="$WORK/pg-empty"
check "phase09, never initialised volume: exits 0" rc_is 0
check "...says so"                                      says 'never initialised'
check "...init.sql is readable while postgres starts"   up_mode 644 600
check "...the first start is waited for"                says "$FIRST_WAIT"
check "...and init.sql is 600 again"                    init_mode
check "...looked at read-only"                              log_has "$PROBE"

# files, but no PG_VERSION with content: maybe a database that lost it. initdb refuses
# a directory with lost+found too
for dir in pg-lost pg-files pg-cut pg-dot; do
    rm -f "$WORK/warnings09"
    db deploy-phase09.sh STUB_HAVE=postgres STUB_PGDATA="$WORK/$dir" DEPLOY_WARNINGS_FILE="$WORK/warnings09"
    check "phase09, unusable volume ($dir): init.sql stays 600" up_mode 600 644
    check "...no first start is waited for"                 lacks "$FIRST_WAIT"
    check "...not called never initialised"                 lacks 'never initialised'
    check "...the warning is collected"                     grep -q 'files but no usable PG_VERSION.*has no role langfuse' "$WORK/warnings09"
    check "...and nothing is removed"                       log_lacks '^docker (volume rm|rm|.* down)'
done

# the look into the volume has a limit
db deploy-phase09.sh STUB_HAVE=postgres STUB_PGDATA="$WORK/pg-empty" STUB_PROBE_HANG=1
check "phase09, the look hangs: exits 0"                    rc_is 0
check "...it has 60 s"                                      log_has '^timeout --foreground -k 5 60 docker run '
check "...taken as cannot tell"                             says 'could not look into the PostgreSQL volume'
check "...so init.sql is not opened"                        up_mode 600 644
db deploy-phase09.sh STUB_VOLUME=1 STUB_PGDATA="$WORK/pg-empty" STUB_PG_DOWN=1
check "phase09, never initialised, and it fails again: rc 1" rc_is 1
check "...points to the runbook"                            says 'has no role langfuse'
check "...the volume was there before: no rm is advised"    lacks 'volume rm'
check "...and it is said why"                               says 'may hold data: do not remove it'
check "...init.sql is 600 again"                            init_mode
check "...and the volume is not removed"                    log_lacks '^docker (volume rm|.* down)'
db deploy-phase09.sh STUB_PG_DOWN=1
check "phase09, a new volume that never gets ready: rc 1"   rc_is 1
check "...rm is advised for the volume this run made"       says 'docker volume rm ai-storage_postgres-data'

# an install from before this check: no marker of any kind, left alone
db deploy-phase09.sh STUB_HAVE="postgres qdrant"
check "phase09, initialised install: exits 0"               rc_is 0
check "...init.sql stays 600 while postgres starts"         up_mode 600 644
check "...no first start is waited for"                     lacks "$FIRST_WAIT"
check "...and nothing is warned about"                      lacks 'WARNING'

rm -f "$WORK/warnings09"
db deploy-phase09.sh STUB_HAVE="postgres qdrant" STUB_PROBE_FAIL=1 DEPLOY_WARNINGS_FILE="$WORK/warnings09"
check "phase09, the volume cannot be read: exits 0"         rc_is 0
check "...init.sql is not opened"                           up_mode 600 644
check "...no first start is waited for"                     lacks "$FIRST_WAIT"
check "...and the warning is collected"                     grep -q 'could not look into the PostgreSQL volume' "$WORK/warnings09"

# initdb done but init.sql not: nothing runs it again, so it is said
rm -f "$WORK/warnings09"
db deploy-phase09.sh STUB_HAVE="postgres qdrant" STUB_PG_ABSENT="langfuse n8n dify" DEPLOY_WARNINGS_FILE="$WORK/warnings09"
check "phase09, roles are missing: a warning, exit 0"       rc_is 0
check "...which names them and the runbook"                 grep -q 'database of: langfuse\. See docs/troubleshooting-runbook.md' "$WORK/warnings09"
check "...the runbook has that entry"                       grep -qF '"has no role langfuse"' "$ROOT/docs/troubleshooting-runbook.md"
check "...and no volume is removed"                         log_lacks '^docker volume rm'
db deploy-phase09.sh STUB_HAVE="postgres qdrant"
check "phase09, all roles there: no warning"                lacks 'database of:'
db deploy-phase09.sh STUB_HAVE="postgres qdrant" STUB_PG_ABSENT=n8n
check "phase09, no n8n role (n8n runs on SQLite): no warning" lacks 'database of:'
db deploy-phase09.sh STUB_HAVE="postgres qdrant" STUB_UNHEALTHY=postgres DB_WAIT_TIMEOUT=4
check "phase09, unhealthy postgres: points to the runbook"  says 'has no role langfuse'
db deploy-phase09.sh STUB_HAVE="postgres qdrant" STUB_UNHEALTHY=qdrant DB_WAIT_TIMEOUT=4
check "phase09, unhealthy qdrant: not about postgres"       lacks 'has no role langfuse'

# ── phase 09 waits for Langfuse ──────────────────────────────────────────────
asked() { test "$(grep -cxF 'curl http://localhost:3002' "$LOG")" "$1" "$2"; }
db deploy-phase09.sh STUB_LATE=3002
check "phase09, Langfuse answers late: exits 0"             rc_is 0
check "...and is reported running"                          says '✓ Langfuse running on :3002'
check "...without a warning"                                lacks 'Langfuse not answering'
rm -f "$WORK/warnings09"
db deploy-phase09.sh STUB_DOWN=3002 DEPLOY_WARNINGS_FILE="$WORK/warnings09"
check "phase09, Langfuse never answers: still exits 0"      rc_is 0
check "...waited for it"                                    asked -gt 1
check "...not reported running"                             lacks '✓ Langfuse'
check "...and the warning is collected"                     grep -q 'Langfuse not answering on :3002 after 4s; check: docker logs langfuse' "$WORK/warnings09"
db deploy-phase09.sh STUB_DOWN=3002 DISABLED_SERVICES=langfuse
check "phase09, Langfuse opted out: not asked for"          asked -eq 0
check "...and not warned about"                             lacks 'Langfuse not answering'
db deploy-phase09.sh STUB_DOWN=3002 STUB_HAVE="postgres qdrant" STUB_UNHEALTHY=postgres DB_WAIT_TIMEOUT=4
check "phase09, Langfuse held back: not waited for"         asked -eq 0
db deploy-phase09.sh STUB_DOWN="3002 6333"
check "phase09, already failing: not waited for"            eval 'rc_is 1 && asked -eq 0'
check "...Qdrant does not answer"                           says '✗ Qdrant not responding'
db deploy-phase09.sh STUB_401=6333
check "phase09, Qdrant wants an API key: fails"             rc_is 1
check "...says so"                                          says '✗ Qdrant on :6333 gives no access (HTTP 401)'
check "...and where to look"                                says 'QDRANT__SERVICE__API_KEY, ...READ_ONLY_API_KEY or ...ALT_API_KEY'
check "...not that it does not respond"                     lacks 'Qdrant not responding'

# ── phase 13: a crash loop is not running ────────────────────────────────────
db deploy-phase13.sh STUB_RESTARTING=authentik-worker
check "phase13, restarting worker: fails"                   rc_is 1
check "...it is named"                                      says '✗ authentik-worker not running (or restarting)'
check "...the others are reported running"                  says '✓ authentik-redis running'

# ── the depends_on reader behind that ────────────────────────────────────────
echo "compose dependencies"
cat > "$WORK/deps.yml" <<'YMLEOF'
name: x
services:
  # a comment at service level
  db:
    image: y
  inline:
    depends_on: ["db", other]   # trailing comment
  listed:
    depends_on:
      # comment
      - db
  mapped:
    depends_on:
      listed:
        condition: service_started
    environment:
      - db
  plain:
    environment:
      - db
volumes:
  db:
YMLEOF
deps() { # deps <compose file> <service>: its direct dependencies, one line
    bash -c 'source "$0"; compose_dependencies "$1" "$2"' "$ROOT/scripts/lib/databases.sh" "$1" "$2" | xargs
}
deps_are() { [[ "$(deps "$1" "$2")" == "$3" ]]; }
on_db() { bash -c 'source "$0"; depends_on_any "$1" "$2" "other db"' "$ROOT/scripts/lib/databases.sh" "$WORK/deps.yml" "$1"; }
not_on_db() { ! on_db "$1"; }
check "deps: inline list"                                   deps_are "$WORK/deps.yml" inline 'db other'
check "deps: block list"                                    deps_are "$WORK/deps.yml" listed db
check "deps: map, and no other list counts"                 deps_are "$WORK/deps.yml" mapped listed
check "deps: none"                                          deps_are "$WORK/deps.yml" plain ''
check "deps: indirect"                                      on_db mapped
check "deps: not dependent"                                 not_on_db plain
# via: only the listed services are followed
on_db_via() { bash -c 'source "$0"; depends_on_any "$1" "$2" db "$3"' "$ROOT/scripts/lib/databases.sh" "$WORK/deps.yml" "$1" "$2"; }
check "deps: indirect through a listed service"             on_db_via mapped listed
check "deps: not through one that is not listed"            eval '! on_db_via mapped other'
check "deps: nor with an empty list"                        eval '! on_db_via mapped ""'
check "deps: a direct one needs no listing"                 on_db_via listed ""
check "deps: real langfuse"                                 deps_are "$ROOT/docker/compose.storage.yml" langfuse postgres
check "deps: real authentik"                                deps_are "$ROOT/docker/compose.auth.yml" authentik 'postgres redis'
check "deps: real authentik-worker"                         deps_are "$ROOT/docker/compose.auth.yml" authentik-worker 'postgres redis'

# ── wait_db_healthy ──────────────────────────────────────────────────────────
echo "wait_db_healthy"
mkdir -p "$WORK/waitbin"
# docker: the n-th inspect answers the n-th line of $SEQ (the last one from then
# on); `gone` fails as for a container that does not exist
cat > "$WORK/waitbin/docker" <<'STUBEOF'
#!/usr/bin/env bash
echo look >> "$SEQ.looks"
line=$(sed -n "$(wc -l < "$SEQ.looks")p" "$SEQ")
[[ -n "$line" ]] || line=$(tail -n1 "$SEQ")
[[ "$line" != gone ]] || { echo "Error: No such object: ${!#}" >&2; exit 1; }
echo "$line"
STUBEOF
printf '#!/usr/bin/env bash\necho "$1" >> "$SEQ.sleeps"\n' > "$WORK/waitbin/sleep"
chmod +x "$WORK"/waitbin/*
# waits <limit> <interval> <state>...: one state per look; sets RC, OUT, LOOKS, SLEPT
waits() {
    local limit=$1 gap=$2
    shift 2
    export SEQ="$WORK/seq"
    rm -f "$SEQ.looks" "$SEQ.sleeps"
    printf '%s\n' "$@" > "$SEQ"
    OUT=$(PATH="$WORK/waitbin:$PATH" DB_WAIT_TIMEOUT=$limit DB_STABLE_INTERVAL=$gap \
          timeout 30 bash -c 'set -euo pipefail; source "$0"; wait_db_healthy db' "$ROOT/scripts/lib/databases.sh" 2>&1)
    RC=$?
    LOOKS=$(wc -l < "$SEQ.looks")
    SLEPT=$(xargs < <(cat "$SEQ.sleeps" 2>/dev/null))
}
looks() { [[ "$LOOKS" -eq "$1" ]]; }
slept() { [[ "$SLEPT" == "$1" ]]; }
UP='none true false t1'
waits 10 '' 'healthy true false t1'
check "healthy: passes at once"                             rc_is 0
check "...one look"                                         looks 1
waits 10 '' 'starting true false t1' 'healthy true false t1'
check "starting, then healthy: passes"                      rc_is 0
waits 4 '' 'unhealthy true false t1'
check "unhealthy until the limit: fails"                    rc_is 1
waits 10 '' gone
check "cannot be inspected: fails"                          rc_is 1
check "...and says so"                                      says 'Cannot inspect the container db'
waits 10 '' "$UP"
check "no healthcheck, running: passes"                     rc_is 0
check "...after three more looks"                           looks 4
check "...2 seconds apart, until 5 have passed"             slept '2 2 2'
waits 10 3 "$UP"
check "DB_STABLE_INTERVAL sets how long"                    slept '2 2'
waits 1 5 "$UP"
check "a limit below the gap still gets its second look"    rc_is 0
waits 10 0 "$UP"
check "an interval of 0 is not taken"                       slept '2 2 2'
waits 60 '' 'none true false t1' 'none true false t2' 'none true false t3' 'none true false t4' \
    'none true false t5' 'none true false t6' 'none true false t7' 'none true false t8'
check "no healthcheck, restarted between looks: passes only once steady" looks 11
waits 12 '' 'none true false t'{1,2,3,4,5,6,7}
check "no healthcheck, crash loop: fails at the limit"      rc_is 1
waits 10 '' 'none true true t1'
check "no healthcheck, restarting: fails"                   rc_is 1
waits 10 '' 'none false false t1'
check "no healthcheck, stopped: fails"                      rc_is 1
waits 20 '' 'none true true t1' "$UP"
check "no healthcheck, steady after a restart: passes"      rc_is 0
check "...on looks at the same start"                       looks 5
total_slept() { [[ $(($(tr ' ' '+' <<< "${SLEPT:-0}"))) -eq "$1" ]]; }
ignored() { says "$1 is not a whole number from" && ! says "$2"; }
waits 10 100000 "$UP"
check "an interval over 300 is not taken"                   slept '2 2 2'
check "...and the warning names only the variable"          ignored DB_STABLE_INTERVAL 100000
LONG=$(printf '9%.0s' {1..400})
waits 10 "$LONG" "$UP"
check "nor one of 400 digits"                               slept '2 2 2'
waits 3601 '' 'unhealthy true false t1'
check "a limit over 3600 is the default"                    total_slept 180
check "...with a warning"                                   ignored DB_WAIT_TIMEOUT 3601
waits "$LONG" '' 'unhealthy true false t1'
check "...also one of 400 digits"                           total_slept 180
waits hunter2 '' 'unhealthy true false t1'
check "a limit that is no number is the default"            total_slept 180
check "...and is not printed"                               ignored DB_WAIT_TIMEOUT hunter2
waits 010 08 "$UP"
check "leading zeros are decimal"                           total_slept 8
waits 10 300 "$UP"
check "an interval over the limit passes at the limit"      slept '2 2 2 2 2'
check "...with the last look there"                         rc_is 0
waits 5 '' 'starting true false t1'
check "...nor an odd limit with 2 second pauses"            slept '2 2 1'
waits 12 '' 'none true false t'{1,2,3,4,5,6,6}
check "the last look does not pass a new start"             rc_is 1

same_as() { [[ "$OUT" == "$1" ]]; }
# the verdicts the API is checked against too (test_db_gate.py)
ran=0
while IFS='|' read -r limit gap states verdict count seconds; do
    [[ -n "$limit$gap$states" && "$limit" != "#"* ]] || continue
    IFS=';' read -r -a seq <<< "$states"
    waits "$limit" "$gap" "${seq[@]}"
    got="$([[ $RC == 0 ]] && echo pass || echo fail) $LOOKS $(($(tr ' ' '+' <<< "${SLEPT:-0}")))"
    check "wait cases, $limit|$gap|${seq[*]:0:1}...: $verdict, $count looks, $seconds s" \
        eval '[[ "$got" == "$verdict $count $seconds" ]]'
    ran=$((ran + 1))
done < "$ROOT/scripts/tests/db-wait-verdicts.cases"
check "all the wait cases ran"                              eval '[[ $ran -ge 14 ]]'

# the values the API is checked against too (test_db_gate.py), whatever the locale
# cases <locale>: db_wait_seconds on every line; prints the lines that differ
cases() {
    LC_ALL=$1 bash -c 'set -euo pipefail; source "$0"
        nines=$(printf "9%.0s" {1..400}) zeros=$(printf "0%.0s" {1..5000}) number=0 ran=0
        while IFS= read -r line; do
            number=$((number + 1))
            [[ -n "$line" && "$line" != "#"* ]] || continue
            IFS="|" read -r setting field used warns <<< "$line"
            field=${field//"{nines}"/$nines}
            printf -v raw "%b" "${field//"{zeros}"/$zeros}"
            case $setting in
                timeout)  args="DB_WAIT_TIMEOUT 180 0 3600"; want="DB_WAIT_TIMEOUT is not a whole number from 0 to 3600; using 180." ;;
                interval) args="DB_STABLE_INTERVAL 5 1 300"; want="DB_STABLE_INTERVAL is not a whole number from 1 to 300; using 5." ;;
            esac
            [[ "$warns" == yes ]] || want=""
            export "${args%% *}=$raw"
            got=$(db_wait_seconds $args 2>"$2") || got="exit $?"
            [[ "$got" == "$used" && "$(<"$2")" == "$want" ]] || echo "line $number: $got $(<"$2")"
            ran=$((ran + 1))
        done < "$1"
        [ "$ran" -gt 40 ] || echo "only $ran cases ran"' \
        "$ROOT/scripts/lib/databases.sh" "$ROOT/scripts/tests/db-wait-settings.cases" "$WORK/case.err" 2>&1
}
for loc in C C.UTF-8 en_US.UTF-8; do
    if [[ "$loc" == en_US.UTF-8 ]] && ! grep -qix 'en_US\.utf-\?8' <<< "$(locale -a)"; then
        echo "  skip wait settings in $loc: the locale is not installed"
        continue
    fi
    OUT=$(cases "$loc")
    check "wait settings read as the API reads them ($loc)"  same_as ''
done

# several are waited for together: one timeout for the group, not one each
mkdir -p "$WORK/groupbin"
# docker: a name in $BAD is unhealthy; one in $SLOW starts until its third look;
# one in $BARE has no healthcheck and runs steadily
cat > "$WORK/groupbin/docker" <<'STUBEOF'
#!/usr/bin/env bash
name=${!#}
echo "$name" >> "$SEQ.looks"
in_list() { [[ " $1 " == *" $name "* ]]; }
if in_list "${BAD:-}"; then echo "unhealthy true false t1"
elif in_list "${SLOW:-}" && [[ "$(grep -cx -- "$name" "$SEQ.looks")" -lt 3 ]]; then echo "starting true false t1"
elif in_list "${BARE:-}"; then echo "none true false t1"
else echo "healthy true false t1"; fi
STUBEOF
cp "$WORK/waitbin/sleep" "$WORK/groupbin/sleep"
chmod +x "$WORK"/groupbin/*
# group <limit> <service>...: wait_for_services on compose.auth.yml's services; sets
# RC, OUT ("<services>|<containers>" not healthy), TOTAL (seconds slept), MSGS
group() {
    local limit=$1
    shift
    export SEQ="$WORK/group"
    rm -f "$SEQ.looks" "$SEQ.sleeps"
    OUT=$(PATH="$WORK/groupbin:$PATH" DB_WAIT_TIMEOUT=$limit timeout 30 bash -c 'set -euo pipefail; source "$0"
        wait_for_services compose.auth.yml "$@"; echo "$UNHEALTHY_SVCS|$UNHEALTHY_DBS"' \
        "$ROOT/scripts/lib/databases.sh" "$@" 2>"$WORK/group.err")
    RC=$?
    TOTAL=$(awk '{t += $1} END {print t + 0}' "$SEQ.sleeps" 2>/dev/null || echo 0)
}
unhealthy_are() { [[ "$OUT" == "$1" ]]; }
total() { [[ "$TOTAL" -eq "$1" ]]; }
BAD="authentik-postgres authentik-redis" group 10 postgres redis
check "two unhealthy: one shared timeout, not one each"     total 10
check "...both are named, in the order given"               unhealthy_are 'postgres redis|authentik-postgres authentik-redis'
BAD=authentik-postgres SLOW=authentik-redis group 10 postgres redis
check "a slow one next to an unhealthy one: passes"         unhealthy_are 'postgres|authentik-postgres'
check "...within the same timeout"                          total 10
SLOW=authentik-redis BARE=authentik-postgres group 30 postgres redis
check "with and without a healthcheck together: all pass"   unhealthy_are '|'
check "...the one without once 5 seconds have passed"       total 6
# a long interval does not set how often the other is looked at
DB_STABLE_INTERVAL=300 SLOW=authentik-redis BARE=authentik-postgres group 180 postgres redis
check "with an interval of 300 s: all pass"                 unhealthy_are '|'
check "...the one with a healthcheck on its third look"     eval '[[ $(grep -cx authentik-redis "$SEQ.looks") -eq 3 ]]'
check "...and no pause is longer than 2 seconds"            eval '[[ $(sort -u "$SEQ.sleeps") == 2 ]]'
group 10
check "nothing to wait for: passes at once"                 unhealthy_are '|'

# every Redis in the compose files is waited for, and has a healthcheck to wait on
redis_waited_for() {
    local file svc found=0
    for file in "$ROOT"/docker/compose.*.yml; do
        while read -r svc; do
            found=$((found + 1))
            bash -c 'source "$0"; is_wait_only_service "$1" "$2" || is_db_service "$1" "$2"' \
                "$ROOT/scripts/lib/databases.sh" "$(basename "$file")" "$svc" \
                || { OUT="not waited for: $(basename "$file") $svc"; return 1; }
        done < <(awk '/^  [^ #]/ { s = $1; sub(/:$/, "", s) } /^    image:.*(redis|valkey):/ { print s }' "$file")
    done
    [[ "$found" -ge 2 ]]
}
check "every Redis in docker/compose.*.yml is waited for"   redis_waited_for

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

# A limit from the environment that (( )) cannot compare ("60s", "1.5", "08") never
# became true: the wait went on for ever, or ended at once under set -u.
QUICK="$WORK/quick"   # nothing answers, and `sleep` only notes how long was asked for
mkdir -p "$QUICK"
printf '#!/bin/sh\nexit 7\n' > "$QUICK/curl"
printf '#!/bin/sh\necho "$1" >> "$SLEEPS"\n' > "$QUICK/sleep"
printf '#!/bin/sh\ncase "$*" in *Health*) echo starting ;; *) echo false ;; esac\n' > "$QUICK/docker"
chmod +x "$QUICK"/*
limited() { # limited <function> <args...>: sets RC, OUT (stdout), ERR and SLEPT (seconds)
    : > "$WORK/sleeps"
    SLEEPS="$WORK/sleeps" PATH="$QUICK:$PATH" timeout 20 bash -c 'set -euo pipefail; source "$0"; "$@"' \
        "$ROOT/scripts/lib/wait-helpers.sh" "$@" > "$WORK/limited.out" 2> "$WORK/limited.err"
    RC=$?
    OUT=$(head -c 500 "$WORK/limited.out")
    ERR=$(head -c 500 "$WORK/limited.err")
    SLEPT=$(awk '{ s += $1 } END { print s + 0 }' "$WORK/sleeps")
}
# the probes' own seconds count too, so a little less than the limit is slept
slept() { [[ "$SLEPT" -gt "$1" && "$SLEPT" -le "$2" ]] || { echo "       slept ${SLEPT}s, exit $RC: $ERR"; return 1; }; }
warned() { [[ "$ERR" == *"$1"* ]]; }
quiet()  { [[ -z "$ERR" ]]; }
for bad in 60s 1.5 soon ''; do
    limited wait_for_url http://localhost:1/ "$bad"
    check "wait_for_url '$bad': gives up"                   rc_is 1
    check "wait_for_url '$bad': waits the default"          slept 150 300
    check "wait_for_url '$bad': names the value"            warned "wait limit '$bad' is not a whole number of seconds; using 300"
done
# value|more than this is slept|the limit; read as octal, ' 060 ' would be 48
for good in '08|2|8' ' 060 |50|60'; do
    IFS='|' read -r value low limit <<< "$good"   # keeps the blanks of the value
    limited wait_for_url http://localhost:1/ "$value"
    check "wait_for_url '$value': gives up"                 rc_is 1
    check "wait_for_url '$value': decimal, $limit s"        slept "$low" "$limit"
    check "wait_for_url '$value': no warning"               quiet
done
limited wait_for_url http://localhost:1/ 8 2s
check "wait_for_url, interval '2s': gives up"               rc_is 1
check "wait_for_url, interval '2s': pauses 2 s"             eval 'grep -qx 2 "$WORK/sleeps" && ! grep -qvx 2 "$WORK/sleeps"'
check "wait_for_url, interval '2s': names it"               warned "wait interval '2s' is not a whole number"
limited wait_for_containers 60s nothing
check "wait_for_containers '60s': gives up"                 rc_is 1
check "wait_for_containers '60s': waits the default"        slept 150 300
check "wait_for_containers '60s': names the value"          warned "'60s'"
limited wait_for_healthy 60s nothing
check "wait_for_healthy '60s': gives up"                    rc_is 1
check "wait_for_healthy '60s': waits the default"           slept 150 300
check "wait_for_healthy '60s': stdout is the status only"   test "$OUT" = starting
check "wait_for_healthy '60s': warns on stderr"             warned "'60s'"
limited wait_for_healthy ' 08' nothing
check "wait_for_healthy ' 08': gives up after 8 s"          slept 4 8

# ── a write of docker/.env that did not finish: no phase applies it (#555) ───
echo "an unfinished write of docker/.env"
cp "$ROOT"/scripts/{deploy-phase10,deploy-all}.sh "$REPO/scripts/"
mkdir -p "$REPO/configs/prometheus"
: > "$REPO/configs/prometheus/prometheus.yml"; : > "$REPO/configs/prometheus/alerts.yml"
env_token tok-not-a-real-secret
printf 'JUPYTER_TOKEN=fake-complete-content\n' > "$REPO/docker/.env.bak-write-abc123"
for script in deploy-phase09.sh deploy-phase10.sh deploy-all.sh; do
    db "$script"
    check "$script, unfinished write: fails"           rc_is 1
    check "$script: says how to restore"               says 'docker/.env && rm '
    check "$script: applies nothing"                   log_lacks 'compose .* up '
done

# the phases deploy-all runs, when run on their own. The model and the directories
# they look for are there, so a phase that goes on downloads and creates nothing.
for p in 03 04 06 12 13; do
    sed "s#/data/#$WORK/data/#g" "$ROOT/scripts/deploy-phase$p.sh" > "$REPO/scripts/deploy-phase$p.sh"
done
cp "$ROOT/scripts/deploy-ui.sh" "$REPO/scripts/"
mkdir -p "$WORK"/data/models/{vllm/qwen3.8-27b-fp8,hf-cache,comfyui/checkpoints} "$WORK/data/outputs/comfyui"
: > "$WORK/data/models/vllm/qwen3.8-27b-fp8/config.json"
for n in 03 04 06 11 12 13; do
    db "deploy-phase$n.sh"
    check "phase$n on its own, unfinished write: fails"    rc_is 1
    check "phase$n: says how to restore"                   says 'docker/.env && rm '
    check "phase$n: starts, removes and applies nothing"   log_lacks '^(docker|sudo) '
done
rm -f "$REPO/docker/.env.bak-write-abc123"

# ── phase 09 when init.sql cannot be rendered ────────────────────────────────
# A line of docker/.env in the way is for the operator to edit: a new full set of
# secrets is not the advice. The real init-secrets.sh, on the temp docker/.env.
echo "phase 09 and a docker/.env line in the way"
cp "$ROOT/scripts/init-secrets.sh" "$REPO/scripts/"
cp "$ROOT/configs/postgres/init.sql.template" "$REPO/configs/postgres/"
pw='LANGFUSE_DB_PASSWORD=aaaaaaaaaaaaaaaaaaaa\nDIFY_DB_PASSWORD=bbbbbbbbbbbbbbbbbbbb\n'
for case in 'a second assignment|LANGFUSE_DB_PASSWORD=aaaaaaaaaaaaaaaaaaaa\nA="x" DIFY_DB_PASSWORD=bbbbbbbbbbbbbbbbbbbb\n' \
            "an unclosed quote|${pw}A=\"fake-open\n" \
            'a password the scripts do not read|LANGFUSE_DB_PASSWORD: aaaaaaaaaaaaaaaaaaaa\nDIFY_DB_PASSWORD=bbbbbbbbbbbbbbbbbbbb\n'; do
    # shellcheck disable=SC2059
    printf "${case#*|}LANGFUSE_SALT=fake-salt\nJUPYTER_TOKEN=fake-token\n" > "$REPO/docker/.env"
    rm -f "$REPO/configs/postgres/init.sql"
    db deploy-phase09.sh
    check "phase09, ${case%%|*}: fails"                    rc_is 1
    check "phase09, ${case%%|*}: says to edit the line"    says 'Edit the line of docker/.env named above by hand'
    check "phase09, ${case%%|*}: no full regeneration"     lacks 'run: bash scripts/init-secrets.sh'
done
printf 'LANGFUSE_SALT=fake-salt\n' > "$REPO/docker/.env"
db deploy-phase09.sh
check "phase09, no passwords at all: still says to run init-secrets" says 'run: bash scripts/init-secrets.sh'
printf '#!/usr/bin/env bash\nexit 0\n' > "$REPO/scripts/init-secrets.sh"

echo ""
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
