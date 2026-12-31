#!/usr/bin/env bash
# Test harness for scripts/setup-ufw.sh. Runs the real script against stub
# `ufw`, `sudo`, `id`, `ss` and `iptables` on PATH plus a fixture compose dir,
# Caddyfile and ufw etc dir, so it needs no root, no ufw and touches no
# firewall. It asserts the commands the script issues. What it can NOT prove:
# that the real ufw parses these rules, or how Docker's iptables interacts.
#
# Usage: bash scripts/tests/test-setup-ufw.sh      (exit 0 = all tests passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$(cd "$HERE/.." && pwd)/setup-ufw.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}
has()  { grep -Fq -- "$2" "$1"; }          # has <file> <fixed string>
hasnt() { ! grep -Fq -- "$2" "$1"; }

# -- stubs ---------------------------------------------------------------------
STUB="$WORK/bin"
mkdir -p "$STUB"

# ufw stub. Knobs (env):
#   STUB_UFW_LOG=file      every invocation appends its arguments
#   STUB_UFW_STATUS=file   text printed by `ufw status verbose` (missing = fail)
#   STUB_UFW_ADDED=file    rules that were there before (`ufw show added` lines)
#   STUB_STATE=dir         `added`: the rules added since; `kernel/`: what is
#                          loaded, read by the iptables stubs
#   STUB_UFW_FAIL=words    a command that starts with these words fails
#   STUB_UFW_NOLOAD=1      `enable` and `reload` load nothing
#   STUB_UFW_CUT=1         `allow` leaves user.rules cut off, as on a full disk
# `allow` also writes user.rules, loads the rule when ufw is loaded, and `enable`
# and `reload` load the added rules and the block of after.rules.
cat > "$STUB/ufw" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$STUB_UFW_LOG"
mkdir -p "$STUB_STATE/kernel"
touch "$STUB_STATE/added"
added() { [ -z "${STUB_UFW_ADDED:-}" ] || cat "$STUB_UFW_ADDED"; cat "$STUB_STATE/added"; }
if [ -n "${STUB_UFW_FAIL:-}" ] && [[ "$*" == "$STUB_UFW_FAIL"* ]]; then echo "ERROR: stub failure" >&2; exit 1; fi
load() {
    [ -z "${STUB_UFW_NOLOAD:-}" ] || return 0
    : > "$STUB_STATE/kernel/loaded"
    added > "$STUB_STATE/kernel/user"
    cp "$UFW_ETC_DIR/after.rules" "$STUB_STATE/kernel/after" 2>/dev/null || :
}
# as ufw does: with ENABLED=no a reload is skipped, and an enable that finds its
# chains there only sets ENABLED=yes
off() { grep -qs '^ENABLED=no' "$UFW_ETC_DIR/ufw.conf"; }
if [ "$1" = reload ] && [ -n "${STUB_UFW_SIGNAL:-}" ]; then
    case $STUB_UFW_SIGNAL in
        script-*) kill -"${STUB_UFW_SIGNAL#script-}" "$PPID" ;;
        *) kill -"$STUB_UFW_SIGNAL" $$ ;;
    esac
fi
case "$1 $2" in
  "status verbose")
    [ -f "${STUB_UFW_STATUS:-/nonexistent}" ] || { echo "ERROR: You need to be root to run this script" >&2; exit 1; }
    cat "$STUB_UFW_STATUS"
    exit 0 ;;
  "show added") echo "Added user rules (see 'ufw status' for running firewall):"; added ;;
  "--force enable")
    if off; then sed -i 's/^ENABLED=no/ENABLED=yes/' "$UFW_ETC_DIR/ufw.conf"; [ -e "$STUB_STATE/kernel/loaded" ] || load
    else load; fi ;;
  "reload ") if off; then echo "Firewall not enabled (skipping reload)"; else load; fi ;;
esac
case $1 in
  allow)
    line="ufw"
    prev=""
    for a in "$@"; do
        if [ "$prev" = comment ]; then line+=" '$a'"; else line+=" $a"; fi
        prev=$a
    done
    echo "$line" >> "$STUB_STATE/added"
    [ -z "${STUB_UFW_CUT:-}" ] || { printf '*filter\n-A cut' > "$UFW_ETC_DIR/user.rules"; exit 0; }
    printf '*filter\nCOMMIT\n' > "$UFW_ETC_DIR/user.rules"
    [ ! -e "$STUB_STATE/kernel/loaded" ] || added > "$STUB_STATE/kernel/user" ;;
  delete)
    shift
    awk -v r="ufw $*" '{ l = $0; sub(/ comment \047.*$/, "", l) } l != r' "$STUB_STATE/added" > "$STUB_STATE/added.new"
    mv "$STUB_STATE/added.new" "$STUB_STATE/added" ;;
esac
exit 0
EOF

# sudo stub: records that it was used, then runs the command (-n accepted).
# STUB_SUDO_FAIL=1: passwordless sudo is not available (sudo -n exits 1).
cat > "$STUB/sudo" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$STUB_SUDO_LOG"
[ -z "${STUB_SUDO_FAIL:-}" ] || exit 1
[ "$1" = "-n" ] && shift
exec "$@"
EOF

# iptables / ip6tables stub: `-S <chain>` shows what the ufw stub loaded.
# STUB_IPT_EXTRA=rule: one more DOCKER-USER rule, before the others.
cat > "$STUB/iptables" <<'EOF'
#!/usr/bin/env bash
k=$STUB_STATE/kernel
[ "$1" = -S ] || exit 1
case $2 in
  INPUT) if [ -e "$k/loaded" ]; then echo "-P INPUT DROP"; else echo "-P INPUT ACCEPT"; fi ;;
  ufw-user-input)
    [ -e "$k/loaded" ] || exit 1
    echo "-N ufw-user-input"
    sed -E -n "s/ comment '.*//; s/^ufw allow from ([^ ]+)( to any)?( port ([0-9:]+) proto ([a-z]+))?\$/\1 \4 \5/p" "$k/user" |
        while read -r from port proto; do
            rule="-A ufw-user-input"
            [ "$from" = any ] || { [[ $from == */* ]] || from+=/32; rule+=" -s $from"; }
            [ -z "$port" ] || rule+=" -p $proto -m $proto --dport $port"
            echo "$rule -j ACCEPT"
        done ;;
  *)
    echo "-N $2"
    [ -z "${STUB_IPT_EXTRA:-}" ] || [ "$2" != DOCKER-USER ] || echo "$STUB_IPT_EXTRA"
    [ -f "$k/after" ] || exit 0
    sed -E -n "s/^-I DOCKER-USER 1 /-A DOCKER-USER /; /^-A $2 /p" "$k/after" ;;
esac
EOF
cp "$STUB/iptables" "$STUB/ip6tables"

# ip stub: this host's addresses, "address/prefix" per word of STUB_HOST_NETS.
cat > "$STUB/ip" <<'EOF'
#!/usr/bin/env bash
[ -z "${STUB_HOST_IF:-}" ] || echo "1: eth9    inet 192.168.1.104/24 brd + scope global x"
for n in ${STUB_HOST_NETS-192.168.1.104/24}; do echo "2: ${STUB_HOST_IF:-eth0}    inet $n brd + scope global x"; done
echo "3: docker0    inet 172.17.0.1/16 scope global docker0"
EOF

# df stub: STUB_DF_AVAIL KB free.
cat > "$STUB/df" <<'EOF'
#!/usr/bin/env bash
printf 'Filesystem 1024-blocks Used Available Capacity Mounted\n/dev/x 100 1 %s 1%% /\n' "${STUB_DF_AVAIL:-999999}"
EOF

# systemctl stub: STUB_SOCKET is what an active ssh.socket listens on.
cat > "$STUB/systemctl" <<'EOF'
#!/usr/bin/env bash
[ -n "${STUB_SOCKET:-}" ] || exit 3
case " $* " in
  *" is-active "*) [[ "$*" == *ssh.socket ]] ;;
  *" show "*) echo "$STUB_SOCKET" ;;
esac
EOF

# id stub: lets the test choose root / non-root.
cat > "$STUB/id" <<'EOF'
#!/usr/bin/env bash
echo "${STUB_UID:-1000}"
EOF

# ss stub: no listeners; established SSH sessions are the peer addresses in the
# file STUB_SS_PEERS, one "address:port" per line (unset: none). STUB_SS_FAIL=1:
# listing them fails.
cat > "$STUB/ss" <<'EOF'
#!/usr/bin/env bash
case " $* " in *" established "*) ;; *) exit 0 ;; esac
[ -z "${STUB_SS_FAIL:-}" ] || { echo "Cannot open netlink socket" >&2; exit 1; }
[ -f "${STUB_SS_PEERS:-/nonexistent}" ] || exit 0
while read -r peer; do echo "0 0 192.168.1.104:22 $peer"; done < "$STUB_SS_PEERS"
EOF

# iptables-restore stubs: everything is accepted but a line with BADRULE.
cat > "$STUB/iptables-restore" <<'EOF'
#!/usr/bin/env bash
! grep -q BADRULE
EOF
cp "$STUB/iptables-restore" "$STUB/ip6tables-restore"
chmod +x "$STUB"/*
export STUB_STATE="$WORK/state"
export UFW_DEFAULT_FILE="$WORK/default-ufw"
echo "IPV6=yes" > "$UFW_DEFAULT_FILE"

# -- fixtures ------------------------------------------------------------------
FX="$WORK/docker"
mkdir -p "$FX" "$WORK/etc-ufw"
cat > "$FX/compose.a.yml" <<'EOF'
name: fixture
services:
  open-webui:
    image: x
    ports:
      - "3000:8080"
  loadout-manager:
    image: x
    ports:
      - "8800:8800"   # trailing comment
  postgres:
    image: x
    ports:
      - "5432:5432"
  mystery:
    image: x
    ports:
      - "7777:7777"
  local-only:
    image: x
    ports:
      - "127.0.0.1:6000:6000"
  bridge-only:
    image: x
    ports:
      - "${MCP_BIND:-172.17.0.1}:3102:3102"
networks:
  default:
    name: n
EOF
cat > "$WORK/Caddyfile" <<'EOF'
chat.example {
	reverse_proxy open-webui:8080
}
EOF
printf '*filter\nCOMMIT\n' > "$WORK/etc-ufw/after.rules"

CIDR=192.168.1.0/24

# run_script <outfile> <args...>   (env: STUB_UID, STUB_UFW_STATUS)
# The script's process tree is read from a fake /proc (T_PROC, see `session`):
# its parent is pid 9000000+, which only exists when a test describes it.
run_script() {
    local out=$1
    shift
    : > "$STUB_UFW_LOG"; : > "$STUB_SUDO_LOG"
    # a host with nothing added or loaded, unless the test keeps the last one
    [ -n "${T_KEEP:-}" ] || rm -rf "$STUB_STATE"
    env -u SSH_CONNECTION -u SSH_CLIENT -u TERM_PROGRAM -u VSCODE_IPC_HOOK_CLI \
        ${T_TERM_PROGRAM:+"TERM_PROGRAM=$T_TERM_PROGRAM"} \
        ${T_SSH_CONNECTION:+"SSH_CONNECTION=$T_SSH_CONNECTION"} \
        UFW_PROC_DIR="${T_PROC:-$WORK/proc-none}" STUB_SS_PEERS="${STUB_SS_PEERS:-}" STUB_SS_FAIL="${STUB_SS_FAIL:-}" \
        PATH="$STUB:$PATH" \
        STUB_UFW_LOG="$STUB_UFW_LOG" STUB_SUDO_LOG="$STUB_SUDO_LOG" \
        STUB_UID="${STUB_UID:-1000}" STUB_UFW_STATUS="${STUB_UFW_STATUS:-}" \
        STUB_SUDO_FAIL="${STUB_SUDO_FAIL:-}" \
        UFW_ETC_DIR="${T_ETC:-$WORK/etc-ufw}" SSHD_CONFIG="${T_SSHD:-$WORK/no-sshd-config}" \
        UFW_COMPOSE_DIR="${T_COMPOSE:-$FX}" UFW_CADDYFILE="${T_CADDY:-$WORK/Caddyfile}" \
        bash -c 'd=$UFW_PROC_DIR/$$; mkdir -p "$d"; echo bash > "$d/comm"; : > "$d/environ"
                 printf "Name:\tbash\nPPid:\t9000000\n" > "$d/status"
                 bash "$0" "$@"; exit $?' "$SCRIPT" "$@" > "$out" 2>&1
}

STUB_UFW_LOG="$WORK/ufw.log"; STUB_SUDO_LOG="$WORK/sudo.log"
: > "$STUB_UFW_LOG"; : > "$STUB_SUDO_LOG"

# A fully-correct active status (only for the SSH + one service rule + defaults).
GOOD="$WORK/status-good.txt"
cat > "$GOOD" <<'EOF'
Status: active
Default: deny (incoming), allow (outgoing), disabled (routed)

To                         Action      From
--                         ------      ----
22/tcp                     ALLOW IN    192.168.1.0/24
EOF
INACTIVE="$WORK/status-inactive.txt"
printf 'Status: inactive\n' > "$INACTIVE"

# -- 1. dry run issues nothing -----------------------------------------------------
echo "dry run"
STUB_UID=1000 STUB_UFW_STATUS="" run_script "$WORK/dry.out" --allow-from "$CIDR"
check "dry run exits 0" test $? -eq 0
check "dry run prints DRY RUN banner" has "$WORK/dry.out" "DRY RUN"
check "dry run never calls state-changing ufw" hasnt "$STUB_UFW_LOG" "allow from"
check "dry run never enables ufw" hasnt "$STUB_UFW_LOG" "enable"
check "dry run does not allow loopback-only 8004 (Huihui, #213)" hasnt "$WORK/dry.out" "port 8004 proto tcp"
check "dry run does not allow loopback-only 8005 (Huihui Coder, #213)" hasnt "$WORK/dry.out" "port 8005 proto tcp"
check "dry run does not allow loopback-only 8014 (Huihui bf16, #213)" hasnt "$WORK/dry.out" "port 8014 proto tcp"
check "dry run does not allow loopback-only 8015 (Huihui Coder bf16, #213)" hasnt "$WORK/dry.out" "port 8015 proto tcp"

# -- 2. CIDR is mandatory for dry-run/apply ------------------------------------------
echo "cidr handling"
run_script "$WORK/nocidr.out"; rc=$?
check "no CIDR is refused with usage exit code 2" test $rc -eq 2
run_script "$WORK/zero.out" --allow-from 0.0.0.0/0; rc=$?
check "a /0 CIDR is refused" test $rc -eq 2

# -- 3. --apply: exact command sequence ----------------------------------------------
echo "apply (as stubbed root, inactive ufw)"
STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/apply.out" --allow-from "$CIDR" --apply
check "apply exits 0" test $? -eq 0
check "apply allows ssh from the CIDR" has "$STUB_UFW_LOG" "allow from 192.168.1.0/24 to any port 22 proto tcp comment beta-ws: ssh (management)"
check "apply allows Loadout Manager 8800 from the CIDR only" has "$STUB_UFW_LOG" "allow from 192.168.1.0/24 to any port 8800 proto tcp"
check "apply sets default deny incoming" has "$STUB_UFW_LOG" "default deny incoming"
check "apply sets default allow outgoing" has "$STUB_UFW_LOG" "default allow outgoing"
check "apply enables ufw" has "$STUB_UFW_LOG" "--force enable"
check "apply never opens a rule to anywhere" hasnt "$STUB_UFW_LOG" "allow from any"
check "apply does not open the internal-only Postgres port" hasnt "$STUB_UFW_LOG" "port 5432"
for p in 3003 7860 8188 8501 8889 9090 5000 8190 6333 6334 9091 5001 3010 8000 8001 8002 8003 8004 8005 8014 8015 9099 3004; do
  check "apply does not open loopback-only port $p (#257, #304, #329, #369, #213, #291)" hasnt "$STUB_UFW_LOG" "port $p proto"
done
# lockout protection: SSH allow is issued before default policy and enable
ssh_line=$(grep -n "port 22 proto tcp" "$STUB_UFW_LOG" | head -1 | cut -d: -f1)
def_line=$(grep -n "default deny incoming" "$STUB_UFW_LOG" | head -1 | cut -d: -f1)
en_line=$(grep -n -- "--force enable" "$STUB_UFW_LOG" | head -1 | cut -d: -f1)
check "ssh rule precedes default-deny" test "${ssh_line:-999}" -lt "${def_line:-0}"
check "default-deny precedes enable" test "${def_line:-999}" -lt "${en_line:-0}"

# `ufw disable` leaves the loaded DOCKER-USER rules in place, so the rollback hint must name them.
FLUSH_HINT="also run:  sudo iptables -F DOCKER-USER"
check "rollback hint: no DOCKER-USER flush without --docker-user" hasnt "$WORK/apply.out" "$FLUSH_HINT"
mkdir -p "$WORK/etc-ufw-hint"; printf '*filter\nCOMMIT\n' > "$WORK/etc-ufw-hint/after.rules"
T_ETC="$WORK/etc-ufw-hint" STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/apply-du.out" --allow-from "$CIDR" --docker-user --apply; rc=$?
check "--docker-user --apply succeeds" test $rc -eq 0
check "rollback hint: --docker-user names the DOCKER-USER flush" has "$WORK/apply-du.out" "$FLUSH_HINT"
T_ETC="$WORK/etc-ufw-hint" STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/apply-du2.out" --allow-from "$CIDR" --apply
check "rollback hint: also for a block from an earlier run" has "$WORK/apply-du2.out" "$FLUSH_HINT"

# -- 4. --apply needs root -----------------------------------------------------------
echo "apply as non-root"
STUB_UID=1000 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/apply-nonroot.out" --allow-from "$CIDR" --apply; rc=$?
check "apply as non-root is refused" test $rc -eq 1
check "apply as non-root changes nothing" hasnt "$STUB_UFW_LOG" "allow from"

# -- 5. idempotence: nothing re-added when already present ---------------------------
echo "idempotence"
ALL="$WORK/status-all.txt"
{
    printf 'Status: active\nDefault: deny (incoming), allow (outgoing), disabled (routed)\n\nTo  Action  From\n--  ------  ----\n'
    printf '22/tcp ALLOW IN 192.168.1.0/24\n'
    printf '172.16.0.0/12 ALLOW IN Anywhere\n' >/dev/null
    # every enabled mgmt entry in the script's PORT_TABLE
    sed -n '/^read -r -d .. PORT_TABLE/,/^EOF$/p' "$SCRIPT" | grep -E '^[a-z]+[[:space:]]+[0-9]+(:[0-9]+)?[[:space:]]+(tcp|udp)[[:space:]]+mgmt' |
        awk '{print $2 "/" $3 " ALLOW IN 192.168.1.0/24"}'
} > "$ALL"
STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/idem0.out" --allow-from "$CIDR" --apply
T_KEEP=1 STUB_UID=0 STUB_UFW_STATUS="$ALL" run_script "$WORK/idem.out" --allow-from "$CIDR" --apply
check "re-apply exits 0" test $? -eq 0
check "re-apply adds no port or ssh allow rule" hasnt "$STUB_UFW_LOG" "allow from 192.168.1.0/24"
check "re-apply skips default policy" hasnt "$STUB_UFW_LOG" "default "
check "re-apply does not re-enable an active ufw" hasnt "$STUB_UFW_LOG" "enable"

# -- 6. --check -----------------------------------------------------------------------
echo "check (read-only report)"
STUB_UID=1000 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/check-inactive.out" --check --allow-from "$CIDR"; rc=$?
check "check on inactive ufw exits 1" test $rc -eq 1
check "check reports ufw inactive" has "$WORK/check-inactive.out" "ufw is INACTIVE"
check "check is read-only (only status reads reach ufw)" hasnt "$STUB_UFW_LOG" "allow"
check "check reads ufw via sudo -n when not root" has "$STUB_SUDO_LOG" "-n ufw status verbose"
check "check flags a published port missing from PORT_TABLE" has "$WORK/check-inactive.out" "FINDING  7777/tcp"
check "check flags internal-only Postgres published on 0.0.0.0" has "$WORK/check-inactive.out" "EXPOSED  5432/tcp"
check "check flags a port that Caddy also fronts" has "$WORK/check-inactive.out" "EXPOSED  3000/tcp"
check "check does not call 8800 'ok' when ufw is inactive (rule missing)" hasnt "$WORK/check-inactive.out" "ok       8800/tcp"
check "check says the live rule for 8800 is missing" has "$WORK/check-inactive.out" "note     8800/tcp"
check "check skips loopback binds" has "$WORK/check-inactive.out" "6000/tcp"
check "check skips loopback binds as ok" has "$WORK/check-inactive.out" "loopback only"
check "check skips bridge-IP binds as ok" has "$WORK/check-inactive.out" "bound to 172.17.0.1 only"

STUB_UID=0 STUB_UFW_STATUS="$GOOD" run_script "$WORK/check-good.out" --check --allow-from "$CIDR"; rc=$?
check "check on active deny/allow ufw reports defaults ok" has "$WORK/check-good.out" "default incoming = deny"
check "check lists a missing service rule" has "$WORK/check-good.out" "missing rule  8800/tcp ALLOW 192.168.1.0/24"
check "check does not list the present ssh rule as missing" hasnt "$WORK/check-good.out" "missing SSH rule"
check "check as root does not use sudo" test ! -s "$STUB_SUDO_LOG"

STUB_UID=0 STUB_UFW_STATUS="$GOOD" run_script "$WORK/check-nocidr.out" --check; rc=$?
check "check without a CIDR still runs and notes rules are unverified" has "$WORK/check-nocidr.out" "per-port allow rules not verified"

# Caddy may use another name of a service than its compose key.
NAMES="$WORK/docker-names"; mkdir -p "$NAMES"
cat > "$NAMES/compose.names.yml" <<'EOF'
services:
  loadout-manager:
    ports:
      - "8800:8800"
    networks:
      ai-loadout:
        # comment between the key and its list
        aliases:
          # and here
          - other-name
          - "loadout-manager-caddy"   # trailing comment
      ai-workstation:
  open-webui:
    container_name: webui-1
    ports:
      - "3000:8080"
  grafana:
    ports:
      - "9000:3000"
    networks:
      n:
        aliases: [graphs, dash.board]
  minio:
    ports:
      - "443:9001"
    command:
      - prometheus-alias
networks:
  n:
    name: n
EOF
cat > "$WORK/Caddyfile-names" <<'EOF'
	reverse_proxy loadout-manager-caddy:8800
	reverse_proxy webui-1:8080 {
	reverse_proxy dash.board:3000
	reverse_proxy prometheus-alias:9001
EOF
T_COMPOSE="$NAMES" T_CADDY="$WORK/Caddyfile-names" STUB_UID=0 STUB_UFW_STATUS="$GOOD" \
    run_script "$WORK/check-names.out" --check --allow-from "$CIDR"
check "check finds a port Caddy fronts by a network alias" has "$WORK/check-names.out" "Caddy fronts loadout-manager-caddy:8800"
check "...by container_name" has "$WORK/check-names.out" "Caddy fronts webui-1:8080"
check "...by an alias in [a, b] form" has "$WORK/check-names.out" "Caddy fronts dash.board:3000"
check "...and takes no other list for aliases" hasnt "$WORK/check-names.out" "EXPOSED  443/tcp"
sed 's/dash\.board/dashXboard/; s/:8800/:8801/' "$WORK/Caddyfile-names" > "$WORK/Caddyfile-other"
T_COMPOSE="$NAMES" T_CADDY="$WORK/Caddyfile-other" STUB_UID=0 STUB_UFW_STATUS="$GOOD" \
    run_script "$WORK/check-other.out" --check --allow-from "$CIDR"
check "check wants the whole name" hasnt "$WORK/check-other.out" "EXPOSED  9000/tcp"
check "check wants the same port" hasnt "$WORK/check-other.out" "EXPOSED  8800/tcp"
# the repo's own files: the Loadout Manager is behind Caddy and published
T_COMPOSE="$HERE/../../docker" T_CADDY="$HERE/../../configs/caddy/Caddyfile.security" STUB_UID=0 STUB_UFW_STATUS="$GOOD" \
    run_script "$WORK/check-repo.out" --check --allow-from "$CIDR"
check "check reports 8800 in this repo as fronted by Caddy" has "$WORK/check-repo.out" "EXPOSED  8800/tcp"

run_script "$WORK/check-apply.out" --check --apply; rc=$?
check "--check combined with --apply is a usage error" test $rc -eq 2

# -- 6b. --check must not pass when it cannot verify, and must verify live state ------------
echo "check (verification)"
CLEAN="$WORK/docker-clean"; mkdir -p "$CLEAN"
cat > "$CLEAN/compose.clean.yml" <<'EOF'
services:
  loadout-manager:
    image: x
    ports:
      - "8800:8800"
  local-only:
    image: x
    ports:
      - "127.0.0.1:6000:6000"
networks:
  default:
    name: n
EOF
# an active ufw status with a rule for ssh and for EVERY mgmt PORT_TABLE entry
FULL="$WORK/status-full.txt"
{
    printf 'Status: active\nDefault: deny (incoming), allow (outgoing), disabled (routed)\n\nTo  Action  From\n--  ------  ----\n'
    printf '22/tcp                     ALLOW IN    192.168.1.0/24\n'
    sed -n -E 's/^[a-z]+[[:space:]]+([0-9]+)[[:space:]]+(tcp|udp)[[:space:]]+mgmt.*/\1\/\2                     ALLOW IN    192.168.1.0\/24/p' "$SCRIPT"
} > "$FULL"
BLOCK_ETC="$WORK/etc-ufw-block"; mkdir -p "$BLOCK_ETC"
printf '*filter\nCOMMIT\n' > "$BLOCK_ETC/after.rules"
T_ETC="$BLOCK_ETC" STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/clean-apply.out" --allow-from "$CIDR" --docker-user --apply

T_KEEP=1 T_COMPOSE="$CLEAN" T_ETC="$BLOCK_ETC" STUB_UID=0 STUB_UFW_STATUS="$FULL" \
    run_script "$WORK/check-clean.out" --check --allow-from "$CIDR"; rc=$?
check "fully verified clean host exits 0" test $rc -eq 0
check "clean host: 8800 is 'ok' with the live rule verified" has "$WORK/check-clean.out" "ok       8800/tcp"
check "clean host: live DOCKER-USER chain verified" has "$WORK/check-clean.out" "live DOCKER-USER chain jumps to ufw-mgmt-docker"
check "clean host: no unverified checks" has "$WORK/check-clean.out" "0 unverified check(s)"

# unprivileged: ufw status and iptables unreadable -> UNKNOWN, exit 3, not 0
T_COMPOSE="$CLEAN" T_ETC="$BLOCK_ETC" STUB_UID=1000 STUB_SUDO_FAIL=1 \
    run_script "$WORK/check-unpriv.out" --check --allow-from "$CIDR"; rc=$?
check "unreadable ufw/iptables state exits 3, not 0" test $rc -eq 3
check "unreadable state is reported as UNKNOWN" has "$WORK/check-unpriv.out" "UNKNOWN: cannot read 'ufw status'"
check "unreadable live chain is reported as UNKNOWN" has "$WORK/check-unpriv.out" "live DOCKER-USER chain not readable"
check "result line says unverified is not a pass" has "$WORK/check-unpriv.out" "this is not a pass"
check "unverified: 8800 is not called ok" hasnt "$WORK/check-unpriv.out" "ok       8800/tcp"
check "unverified: 8800 is tagged unverified" has "$WORK/check-unpriv.out" "unverified 8800/tcp"

# a real finding wins over unverified
T_COMPOSE="$FX" STUB_UID=1000 STUB_SUDO_FAIL=1 run_script "$WORK/check-unpriv2.out" --check --allow-from "$CIDR"; rc=$?
check "findings plus unverified state exits 1" test $rc -eq 1

# after.rules block present in the file but chain not loaded in the kernel
rm -f "$STUB_STATE/kernel/after"
T_KEEP=1 T_COMPOSE="$CLEAN" T_ETC="$BLOCK_ETC" STUB_UID=0 STUB_UFW_STATUS="$FULL" \
    run_script "$WORK/check-noload.out" --check --allow-from "$CIDR"; rc=$?
check "block in after.rules but chain not loaded exits 1" test $rc -eq 1
check "says the block is not loaded" has "$WORK/check-noload.out" "but NOT loaded"

# after.rules not readable by the user and no sudo: UNKNOWN, exit 3
if [ "$EUID" -ne 0 ]; then
    LOCKED_ETC="$WORK/etc-ufw-locked"; mkdir -p "$LOCKED_ETC"
    cp "$BLOCK_ETC/after.rules" "$LOCKED_ETC/after.rules"; chmod 000 "$LOCKED_ETC/after.rules"
    T_COMPOSE="$CLEAN" T_ETC="$LOCKED_ETC" STUB_UID=1000 STUB_UFW_STATUS="$FULL" STUB_SUDO_FAIL=1 \
        run_script "$WORK/check-locked.out" --check --allow-from "$CIDR"; rc=$?
    check "unreadable after.rules without sudo exits 3" test $rc -eq 3
    check "unreadable after.rules is reported" has "$WORK/check-locked.out" "after.rules not readable"
    chmod 600 "$LOCKED_ETC/after.rules"
fi

# compose entries the audit cannot classify are reported, not skipped
UNP="$WORK/docker-unparsed"; mkdir -p "$UNP"
cat > "$UNP/compose.odd.yml" <<'EOF'
services:
  v6:
    image: x
    ports:
      - "[::1]:8080:80"
  ranged:
    image: x
    ports:
      - "8000-8010:8000-8010"
  longform:
    image: x
    ports:
      - target: 80
  fine:
    image: x
    ports:
      - "8800:8800"
EOF
T_COMPOSE="$UNP" T_ETC="$BLOCK_ETC" STUB_UID=0 STUB_UFW_STATUS="$FULL" \
    run_script "$WORK/check-unparsed.out" --check --allow-from "$CIDR"; rc=$?
check "unparseable port entries make --check exit 1" test $rc -eq 1
check "unparseable entries are reported as UNPARSED" has "$WORK/check-unparsed.out" 'UNPARSED'
check "IPv6 bind entry is named" has "$WORK/check-unparsed.out" '[::1]:8080:80'
check "range entry is named" has "$WORK/check-unparsed.out" '8000-8010:8000-8010'
check "long-form entry is reported" has "$WORK/check-unparsed.out" 'target: 80'
check "parseable entries are still classified" has "$WORK/check-unparsed.out" "ok       8800/tcp"

# -- 7. real compose files are all classified (drift guard) -----------------------------
echo "repo compose drift"
REAL_DOCKER="$(cd "$HERE/../.." && pwd)/docker"
: > "$STUB_UFW_LOG"; : > "$STUB_SUDO_LOG"
env -u SSH_CONNECTION -u SSH_CLIENT -u TERM_PROGRAM -u VSCODE_IPC_HOOK_CLI UFW_PROC_DIR="$WORK/proc-none" PATH="$STUB:$PATH" STUB_UFW_LOG="$STUB_UFW_LOG" STUB_SUDO_LOG="$STUB_SUDO_LOG" \
    STUB_UID=0 STUB_UFW_STATUS="$GOOD" UFW_ETC_DIR="$WORK/etc-ufw" SSHD_CONFIG="$WORK/none" \
    UFW_COMPOSE_DIR="$REAL_DOCKER" bash "$SCRIPT" --check > "$WORK/real.out" 2>&1
check "every port published in docker/compose.*.yml is in PORT_TABLE or internal-only" hasnt "$WORK/real.out" "NOT in PORT_TABLE"
for p in 8000 8001 8002 8003 8004 8005 8014 8015 9099; do
  check "real compose: vLLM/whisper $p is loopback only (#213)" grep -Eq "ok +$p/tcp +[a-z0-9-]+ .*loopback only" "$WORK/real.out"
done
check "real compose: every published port parses (no UNPARSED)" hasnt "$WORK/real.out" "UNPARSED"
check "real compose: dify-api 5001 is loopback only (#329)" grep -Eq "ok +5001/tcp +dify-api .*loopback only" "$WORK/real.out"
check "real compose: dify-web 3010 is loopback only (#369)" grep -Eq "ok +3010/tcp +dify-web .*loopback only" "$WORK/real.out"
check "real compose: openhands-overseer 3004 is loopback only (#291)" grep -Eq "ok +3004/tcp +openhands-overseer .*loopback only" "$WORK/real.out"
check "real compose: n8n 5678 is loopback only (#474)" grep -Eq "ok +5678/tcp +n8n .*loopback only" "$WORK/real.out"
check "real compose: langfuse 3002 is loopback only (#474)" grep -Eq "ok +3002/tcp +langfuse .*loopback only" "$WORK/real.out"

# -- 8. --apply must not lock out the operator's own SSH client (#449) ------------------
echo "operator lockout guard"

# session <name> <process>... : a fake /proc, nearest ancestor first, ending at
# pid 1. A process is "comm" or "comm|VAR=value|VAR=value" (its environment).
# Sets T_PROC.
session() {
    local dir="$WORK/proc-$1" pid=9000000 spec ppid i
    local -a f
    shift
    for spec in "$@"; do
        IFS='|' read -r -a f <<<"$spec"
        mkdir -p "$dir/$pid"
        printf '%s\n' "${f[0]}" > "$dir/$pid/comm"
        ppid=$(( pid + 1 )); [ $# -gt 1 ] || ppid=1
        printf 'Name:\t%s\nPPid:\t%s\n' "${f[0]}" "$ppid" > "$dir/$pid/status"
        : > "$dir/$pid/environ"
        for (( i = 1; i < ${#f[@]}; i++ )); do printf '%s\0' "${f[$i]}" >> "$dir/$pid/environ"; done
        shift; pid=$(( pid + 1 ))
    done
    T_PROC=$dir
}
peers() { STUB_SS_PEERS="$WORK/peers.txt"; printf '%s\n' "$@" > "$STUB_SS_PEERS"; }
nopeers() { STUB_SS_PEERS=""; }

from() { printf 'SSH_CONNECTION=%s 50000 %s %s' "$1" "${2:-192.168.1.104}" "${3:-22}"; }
VPN=10.8.0.7
LAN=192.168.1.50

apply() { STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/op.out" --allow-from "$CIDR" --apply "$@"; rc=$?; }
refused() { # refused <description> <address named in the refusal>
    check "$1: --apply is refused" test "$rc" -eq 1
    check "$1: nothing was changed" bash -c '! grep -Eq "allow from|default |enable|reload" "$0"' "$STUB_UFW_LOG"
    check "$1: the refusal names $2" grep -Fq -- "$2" <(grep '^ERROR: refusing to --apply' "$WORK/op.out")
}
applied() {
    check "$1: --apply goes ahead" test "$rc" -eq 0
    check "$1: ufw is enabled" has "$STUB_UFW_LOG" "--force enable"
}

# `sudo bash setup-ufw.sh`: sudo stripped the variable, the login shell has it
session vpn sudo "bash|$(from $VPN)" sshd-session sshd-session sshd systemd
peers "$VPN:50000"
apply; refused "sudo from a VPN" "$VPN"
STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/op-dry.out" --allow-from "$CIDR"; rc=$?
check "sudo from a VPN: the dry run says --apply would refuse" has "$WORK/op-dry.out" "--apply would REFUSE"
apply --allow-client-outside-mgmt; applied "sudo from a VPN with --allow-client-outside-mgmt"

session lan sudo "bash|$(from $LAN)" sshd-session sshd
peers "$LAN:50000" "203.0.113.9:40000"
apply; applied "sudo from inside the CIDR, with another peer outside"
# VS Code Remote and the like: the address read can be an older login's
warned() { # warned <description> <peer>...
    local desc=$1 p
    shift
    for p in "$@"; do
        check "$desc: the warning names $p" grep -Fq -- "$p" <(grep '^WARNING: other established SSH' "$WORK/op.out")
    done
    check "$desc: it says this can be you (VS Code Remote)" has "$WORK/op.out" "can be YOU"
}
quiet() { check "$1: no warning about other connections" hasnt "$WORK/op.out" "other established SSH"; }
warned "identified inside, one peer outside" "203.0.113.9"
check "identified inside, one peer outside: says it loses access" has "$WORK/op.out" "cut off or unable to reconnect"
warning_lines() { grep -n '^WARNING: other established SSH' "$WORK/op.out" | cut -d: -f1; }
line_of() { grep -n -- "$1" "$WORK/op.out" | head -1 | cut -d: -f1; }
check "identified inside: the warning comes before any change" test \
    "$(warning_lines | head -1)" -lt "$(line_of '^\[1/6\]')"
check "identified inside: the warning is repeated after Done." test \
    "$(warning_lines | tail -1)" -gt "$(line_of '^Done\.')"
check "the repeated warning says to keep this session open" \
    grep -q "keep this session open" <(tail -1 "$WORK/op.out")
peers "$LAN:50000" "203.0.113.9:40000" "[2001:db8::5]:40001" "192.168.1.60:40002"
STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/op.out" --allow-from "$CIDR"; rc=$?
check "identified inside, preview run: exits 0" test "$rc" -eq 0
warned "identified inside, preview run" "203.0.113.9" "2001:db8::5"
check "preview run: the warning is repeated at the end" test \
    "$(warning_lines | tail -1)" -gt "$(line_of '^DRY RUN complete')"
check "preview run: an inside peer is not named" bash -c '! grep "^WARNING: other established SSH" "$0" | grep -Fq 192.168.1.60' "$WORK/op.out"
peers "$LAN:50000" "[::ffff:192.168.1.60]:40000" "127.0.0.1:40001"
apply; applied "identified inside, only inside peers"
quiet "identified inside, only inside peers"
STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/op.out" --allow-from "$CIDR"; rc=$?
quiet "identified inside, only inside peers, preview run"

session mapped sudo "bash|$(from ::ffff:$LAN)" sshd-session sshd
apply; applied "IPv4-mapped client inside the CIDR"

session sudo-i bash sudo sudo "bash|$(from $VPN)" sshd-session sshd
nopeers
apply; refused "sudo -i (two shells deep)" "$VPN"

session ssh-client sudo "bash|SSH_CLIENT=$VPN 50000 22" sshd
apply; refused "SSH_CLIENT only" "$VPN"

# the value nearest to sshd is the one sshd set
session override sudo "bash|$(from $LAN)" "bash|$(from $VPN)" sshd-session sshd
apply; refused "a later shell carries another SSH_CONNECTION" "$VPN"

# tmux / screen: what the pane inherited can be from an earlier login
session tmux-in sudo "bash|$(from $LAN)" "tmux: server|$(from $LAN)" systemd
peers "[::ffff:$VPN]:50000"
T_SSH_CONNECTION="$LAN 1 192.168.1.104 22" apply; refused "tmux with an old inside address, now on a VPN" "$VPN"
T_SSH_CONNECTION="" apply --allow-client-outside-mgmt; applied "tmux with --allow-client-outside-mgmt"

session tmux-out sudo "bash|$(from $VPN)" screen systemd
peers "$LAN:50000" "[::1]:40000"
apply; applied "screen with an old outside address, now inside the CIDR"
check "screen: the address set aside as stale is mentioned" has "$WORK/op.out" "ignoring SSH_CONNECTION=$VPN"
peers "[::ffff:$LAN]:50000" "127.0.0.1:40000"
apply; applied "screen, IPv4-mapped peer inside the CIDR"
peers "$LAN:50000" "[2001:db8::5]:40000"
apply; refused "screen with an IPv6 peer" "2001:db8::5"
nopeers
apply; refused "screen, outside address and no established peer" "$VPN"
peers "127.0.0.1:40000" "[::1]:40000"
apply; refused "screen, outside address and only loopback peers" "$VPN"

# console: no SSH anywhere
session console sudo bash login systemd
nopeers
apply; applied "console login without SSH peers"
peers "$LAN:50000"
apply; applied "console login, someone else connected from inside"
peers "203.0.113.9:40000"
apply; refused "operator unknown and a peer outside" "203.0.113.9"

# a connection from this host does not say where the operator is
session self sudo "bash|$(from 127.0.0.1 127.0.0.1)" sshd-session sshd
peers "$VPN:50000" "127.0.0.1:40000"
apply; refused "ssh localhost inside a VPN session" "$VPN"
session self-lan sudo "bash|$(from 192.168.1.104)" sshd-session sshd
peers "$VPN:50000" "192.168.1.104:40000"
apply; refused "ssh to the host's own address" "$VPN"
peers "127.0.0.1:40000"
session self sudo "bash|$(from 127.0.0.1 127.0.0.1)" sshd-session sshd
apply; applied "ssh localhost from the console"
peers "[fe80::1%eth0]:40000"
session console sudo bash login systemd
apply; refused "IPv6 link-local peer with a zone" "fe80::1"

session blind sudo bash sshd-session sshd
nopeers
apply; refused "SSH session whose client cannot be read at all" "cannot tell where"

# a screen server stays a child of the frontend that started it while that one is
# attached: the walk reaches the sshd of that older login, not yours
session screen-att sudo "bash|$(from $LAN)" screen screen "bash|$(from $LAN)" sshd-session sshd
peers "$LAN:50000" "$VPN:50001"
apply; refused "screen -x from a VPN into a session started on the LAN" "$VPN"
peers "$LAN:50000" "192.168.1.60:50001"
apply; applied "screen still attached, every peer inside"
for mux in "tmux: server" "tmux: client" SCREEN dtach abduco zellij; do
    session mux sudo "bash|$(from $LAN)" "$mux" "bash|$(from $LAN)" sshd-session sshd
    peers "$LAN:50000" "$VPN:50001"
    apply; refused "$mux below a live sshd, a peer outside" "$VPN"
done

# mosh: no SSH connection stays open, so the start address counts
session mosh sudo "bash|$(from $VPN)" "mosh-server|$(from $VPN)" systemd
peers "$LAN:50000"
apply; refused "mosh started from outside, another peer inside" "$VPN"
check "mosh: the address is not called stale" hasnt "$WORK/op.out" "earlier login"
apply --allow-client-outside-mgmt; applied "mosh from outside with --allow-client-outside-mgmt"
session mosh sudo "bash|$(from $LAN)" "mosh-server|$(from $LAN)" systemd
apply; applied "mosh started from inside, every peer inside"
peers "$VPN:50000"
apply; refused "mosh started from inside, a peer outside" "$VPN"

# ss fails: "no peers" proves nothing
export STUB_SS_FAIL=1
nopeers
session screen-att sudo "bash|$(from $LAN)" screen screen "bash|$(from $LAN)" sshd-session sshd
apply; refused "ss fails in a screen session" "could not check"
session mosh sudo "bash|$(from $LAN)" "mosh-server|$(from $LAN)" systemd
apply; refused "ss fails in a mosh session" "could not check"
session console sudo bash "tmux: server" systemd
apply; refused "ss fails under tmux without any SSH_CONNECTION" "could not check"
session self sudo "bash|$(from 127.0.0.1 127.0.0.1)" sshd-session sshd
apply; refused "ss fails after ssh localhost" "could not check"
session lan sudo "bash|$(from $LAN)" sshd-session sshd
apply; applied "ss fails, plain SSH session from inside"
check "ss fails, plain SSH session: says other connections were not checked" has "$WORK/op.out" "could not check for other"
session console sudo bash login systemd
apply; applied "ss fails on a plain console"
check "ss fails on a plain console: says the check did not run" has "$WORK/op.out" "could not run"
unset STUB_SS_FAIL

check "the unknown-services advice lists TCP and UDP" has "$WORK/op.out" "ss -ltnup"

# VS Code Remote (#458): one server for every window, so a terminal carries the
# SSH_CONNECTION of the login that started it, here one from the LAN
IPC="VSCODE_IPC_HOOK_CLI=/run/user/1000/vscode-ipc-do-not-print.sock"
vscode() { # vscode <name> <environment of the terminal's shell...>
    local name=$1
    shift
    local IFS='|'
    session "$name" sudo "bash|$(from $LAN)|$*" "node|$(from $LAN)" "node|$(from $LAN)" \
        "sh|$(from $LAN)" "bash|$(from $LAN)" sshd-session sshd
}
vscode code TERM_PROGRAM=vscode "$IPC"
peers "$LAN:50000" "$VPN:50001"
apply; refused "VS Code terminal, a peer outside" "$VPN"
check "VS Code: the refusal names the override" grep -q -- "--allow-client-outside-mgmt" <(grep '^ERROR: refusing' "$WORK/op.out")
check "VS Code: the refusal says why" grep -q "VS Code terminal" <(grep '^ERROR: refusing' "$WORK/op.out")
check "VS Code: the socket path is not printed" hasnt "$WORK/op.out" "do-not-print"
apply --allow-client-outside-mgmt; applied "VS Code with --allow-client-outside-mgmt"
peers "$LAN:50000" "192.168.1.60:50001"
apply; applied "VS Code terminal, every peer inside"
peers "$LAN:50000" "$VPN:50001"
vscode code-term TERM_PROGRAM=vscode
apply; refused "TERM_PROGRAM=vscode alone" "$VPN"
vscode code-ipc "$IPC"
apply; refused "VSCODE_IPC_HOOK_CLI alone" "$VPN"
session code-sudo-i bash sudo "bash|$IPC" "node|$(from $LAN)" "bash|$(from $LAN)" sshd-session sshd
apply; refused "VS Code, then sudo -i (the variables further up)" "$VPN"
session plain sudo "bash|$(from $LAN)" sshd-session sshd
T_TERM_PROGRAM=vscode apply; refused "sudo that keeps TERM_PROGRAM" "$VPN"
# a plain login is not affected by a colleague's or a container's connection
session plain sudo "bash|$(from $LAN)|TERM_PROGRAM=WezTerm" sshd-session sshd
peers "$LAN:50000" "172.18.0.5:40000" "203.0.113.9:40001"
apply; applied "plain LAN login, a container and a colleague outside"
session desk sudo "bash|TERM_PROGRAM=vscode" code code systemd
nopeers
apply; applied "VS Code on the host's own desktop, no SSH connection"
export STUB_SS_FAIL=1
vscode code TERM_PROGRAM=vscode "$IPC"
apply; refused "ss fails in a VS Code terminal" "could not check"
unset STUB_SS_FAIL

# the session's own port is allowed, and nothing else from an environment is shown
session port sudo "bash|API_TOKEN=do-not-print|$(from $LAN 192.168.1.104 2222)" sshd-session sshd
apply; applied "SSH on port 2222"
check "the port of the operator's session gets an SSH rule" has "$STUB_UFW_LOG" "from 192.168.1.0/24 to any port 2222 proto tcp"
check "no other environment content is printed" hasnt "$WORK/op.out" "do-not-print"
session junk sudo "bash|SSH_CONNECTION=not-an-address-secret 1 2 3|NOTE=x
SSH_CONNECTION=$VPN 1 2 3" sshd-session sshd
peers "$LAN:50000"
apply; applied "a garbage SSH_CONNECTION and a look-alike line inside another variable"
check "a value that is no address is not printed" hasnt "$WORK/op.out" "not-an-address-secret"
unset T_PROC STUB_SS_PEERS

# the same on the real /proc: a shell with SSH_CONNECTION under a process named
# sshd-session (a copy of bash), and the script's own environment without it
cp "$(command -v bash)" "$WORK/sshd-session"
: > "$STUB_UFW_LOG"; : > "$STUB_SUDO_LOG"
env -u SSH_CONNECTION -u SSH_CLIENT -u TERM_PROGRAM -u VSCODE_IPC_HOOK_CLI -u UFW_PROC_DIR PATH="$STUB:$PATH" \
    STUB_UFW_LOG="$STUB_UFW_LOG" STUB_SUDO_LOG="$STUB_SUDO_LOG" STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" \
    UFW_ETC_DIR="$WORK/etc-ufw" SSHD_CONFIG="$WORK/none" UFW_COMPOSE_DIR="$FX" \
    "$WORK/sshd-session" -c 'SSH_CONNECTION="203.0.113.5 50000 192.168.1.104 2222" bash -c \
        "env -u SSH_CONNECTION bash \"\$0\" \"\$@\"; exit \$?" "$0" "$@"; exit $?' \
    "$SCRIPT" --allow-from "$CIDR" --apply > "$WORK/op.out" 2>&1; rc=$?
refused "real /proc, SSH_CONNECTION only in the parent shell" "203.0.113.5"
check "real /proc: the parent session's port is detected" grep -Eq "^SSH port\(s\) +:.*2222" "$WORK/op.out"

# and with a process named screen in between, the established peers decide
cp "$(command -v bash)" "$WORK/screen"
: > "$STUB_UFW_LOG"; : > "$STUB_SUDO_LOG"
printf '%s\n' "$VPN:50000" > "$WORK/peers.txt"
env -u SSH_CONNECTION -u SSH_CLIENT -u TERM_PROGRAM -u VSCODE_IPC_HOOK_CLI -u UFW_PROC_DIR PATH="$STUB:$PATH" STUB_SS_PEERS="$WORK/peers.txt" \
    STUB_UFW_LOG="$STUB_UFW_LOG" STUB_SUDO_LOG="$STUB_SUDO_LOG" STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" \
    UFW_ETC_DIR="$WORK/etc-ufw" SSHD_CONFIG="$WORK/none" UFW_COMPOSE_DIR="$FX" \
    "$WORK/sshd-session" -c 'SSH_CONNECTION="192.168.1.50 50000 192.168.1.104 22" \
        "$0" -c "\"\$0\" \"\$@\"; exit \$?" bash "$@"; exit $?' \
    "$WORK/screen" "$SCRIPT" --allow-from "$CIDR" --apply > "$WORK/op.out" 2>&1; rc=$?
refused "real /proc, screen under a live sshd" "$VPN"

# and with TERM_PROGRAM=vscode only in a parent shell
: > "$STUB_UFW_LOG"; : > "$STUB_SUDO_LOG"
env -u SSH_CONNECTION -u SSH_CLIENT -u TERM_PROGRAM -u VSCODE_IPC_HOOK_CLI -u UFW_PROC_DIR \
    PATH="$STUB:$PATH" STUB_SS_PEERS="$WORK/peers.txt" \
    STUB_UFW_LOG="$STUB_UFW_LOG" STUB_SUDO_LOG="$STUB_SUDO_LOG" STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" \
    UFW_ETC_DIR="$WORK/etc-ufw" SSHD_CONFIG="$WORK/none" UFW_COMPOSE_DIR="$FX" \
    "$WORK/sshd-session" -c 'SSH_CONNECTION="192.168.1.50 50000 192.168.1.104 22" TERM_PROGRAM=vscode bash -c \
        "env -u TERM_PROGRAM -u SSH_CONNECTION bash \"\$0\" \"\$@\"; exit \$?" "$0" "$@"; exit $?' \
    "$SCRIPT" --allow-from "$CIDR" --apply > "$WORK/op.out" 2>&1; rc=$?
refused "real /proc, VS Code variable in the parent shell" "$VPN"

# -- 7. the loaded rules are compared with the request --------------------------------
echo "loaded rules"
# new_etc <name>: a fresh ufw etc dir with whole rule files
new_etc() {
    E="$WORK/etc-$1"; mkdir -p "$E"
    printf '*filter\nCOMMIT\n' > "$E/after.rules"
    printf '*filter\n:ufw-user-input - [0:0]\nCOMMIT\n' > "$E/user.rules"
}
# go <status file> <args...>: --apply as root on $E, output in $WORK/g.out, status in $rc
go() {
    local status=$1; shift
    T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$status" run_script "$WORK/g.out" --allow-from "$CIDR" "$@" --apply
    rc=$?
}
stopped() { check "$1: exits 1" test $rc -eq 1; check "$1: does not say Done" hasnt "$WORK/g.out" "Done. Verify"; }
went() { check "$1: exits 0" test $rc -eq 0; check "$1: says Done" has "$WORK/g.out" "Done. Verify"; }

new_etc reload
go "$INACTIVE" --docker-user
went "first apply"
check "first apply: says the loaded rules match" has "$WORK/g.out" "the loaded rules match this request"
T_KEEP=1 STUB_UFW_FAIL=reload go "$ALL" --docker-user --allow-from 192.168.2.0/24
stopped "failed reload"
check "failed reload: says so and names the next command" has "$WORK/g.out" "ufw reload failed"
T_KEEP=1 go "$ALL" --docker-user --allow-from 192.168.2.0/24
went "rerun after a failed reload"
check "rerun after a failed reload: reloads" has "$STUB_UFW_LOG" "reload"
rm -f "$STUB_STATE/kernel/after"
T_KEEP=1 go "$ALL" --docker-user --allow-from 192.168.2.0/24
went "DOCKER-USER chain gone"
check "DOCKER-USER chain gone: reloads" has "$STUB_UFW_LOG" "reload"
sed -i '/--ctorigdstport 8800 /d' "$STUB_STATE/kernel/after"
T_KEEP=1 T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$ALL" run_script "$WORK/g.out" --check --allow-from "$CIDR" --allow-from 192.168.2.0/24
check "--check: a loaded filter that lacks a rule is a finding" has "$WORK/g.out" "loaded Docker rules do not match"
cp "$E/after.rules" "$STUB_STATE/kernel/after"
T_KEEP=1 T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$ALL" run_script "$WORK/g.out" --check --allow-from 192.168.2.0/24 --allow-from "$CIDR"
check "--check: the order of the CIDRs is no difference" hasnt "$WORK/g.out" "does not match"
T_KEEP=1 T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$ALL" run_script "$WORK/g.out" --check --allow-from "$CIDR"
check "--check: a block for other networks is a finding" has "$WORK/g.out" "block in after.rules does not match this request"
sed -i '/ port 8800 /d' "$STUB_STATE/added"
cp "$STUB_STATE/added" "$STUB_STATE/kernel/user"
sed -i '/ port 3000 /d' "$STUB_STATE/kernel/user"
T_KEEP=1 T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$ALL" run_script "$WORK/g.out" --check --allow-from "$CIDR"
check "--check: a host rule that is not loaded is a finding" has "$WORK/g.out" "not loaded: allow from 192.168.1.0/24 port 3000/tcp"

new_etc noload
STUB_UFW_NOLOAD=1 go "$INACTIVE" --docker-user
stopped "rules that do not load"
check "rules that do not load: says so" has "$WORK/g.out" "do not match this request"

new_etc foreign
go "$INACTIVE" --docker-user
STUB_IPT_EXTRA="-A DOCKER-USER -s 203.0.113.1/32 -j ACCEPT" T_KEEP=1 go "$ALL" --docker-user
stopped "another tool's rule before the filter"
check "another tool's rule: is named" has "$WORK/g.out" "would delete these rules of others"
check "another tool's rule: no reload deletes it" hasnt "$STUB_UFW_LOG" "reload"

# -- 8. rules that are already there ---------------------------------------------------
echo "existing rules"
ADDED="$WORK/added.txt"
for r in "deny 22/tcp" "deny 22" "deny from 192.168.1.0/24" "reject 22/tcp" "deny from 192.168.1.50" "limit 22/tcp"; do
    echo "ufw $r" > "$ADDED"; new_etc block
    STUB_UFW_ADDED="$ADDED" go "$INACTIVE"
    stopped "'$r' first"
    check "'$r' first: nothing is added or enabled" test "$(grep -cE '^(allow|default|--force|delete|insert)' "$STUB_UFW_LOG")" -eq 0
    check "'$r' first: the delete command is printed" has "$WORK/g.out" "sudo ufw delete $r"
done
check "limit: the allow to insert first is printed" has "$WORK/g.out" "sudo ufw insert 1 allow from 192.168.1.0/24 to any port 22 proto tcp"
STUB_UFW_ADDED="$ADDED" T_ETC="$E" STUB_UID=1000 STUB_UFW_STATUS="" run_script "$WORK/g.out" --allow-from "$CIDR"; rc=$?
STUB_UFW_ADDED="$ADDED" T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/g.out" --allow-from "$CIDR"; rc=$?
check "dry run: exits 0 with a blocking rule" test $rc -eq 0
check "dry run: says --apply would refuse" has "$WORK/g.out" "(--apply would REFUSE here)"
STUB_UFW_ADDED="$ADDED" T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$ALL" run_script "$WORK/g.out" --check --allow-from "$CIDR"
check "--check: reports the rule before the SSH allow" has "$WORK/g.out" "'ufw limit 22/tcp' comes before the SSH allow"
printf '%s\n' "ufw allow from 192.168.1.0/24 to any port 22 proto tcp" "ufw deny 22/tcp" > "$ADDED"; new_etc after
STUB_UFW_ADDED="$ADDED" go "$INACTIVE"; went "a deny after the SSH allow"
echo "ufw deny from 203.0.113.0/24" > "$ADDED"; new_etc other
STUB_UFW_ADDED="$ADDED" go "$INACTIVE"; went "a deny for another network"

new_etc left
go "$INACTIVE"
printf '%s\n' "ufw allow 8000/tcp" "ufw allow from 192.168.1.0/24 to any port 2222 proto tcp comment 'beta-ws: ssh (management)'" > "$ADDED"
T_KEEP=1 STUB_UFW_ADDED="$ADDED" go "$ALL" --allow-from 192.168.1.50
went "a narrower request"
check "leftovers are reported" has "$WORK/g.out" "rules this script added earlier"
check "a rule open to any source is reported" has "$WORK/g.out" "these rules are open to any source"
check "... with its delete command" has "$WORK/g.out" "sudo ufw delete allow 8000/tcp"
check "leftovers are not deleted unasked" hasnt "$STUB_UFW_LOG" "delete"
STUB_UFW_ADDED="$ADDED" T_KEEP=1 T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$ALL" run_script "$WORK/g.out" --check --allow-from 192.168.1.50
check "--check: a leftover rule is a finding" has "$WORK/g.out" "leftover rule of this script"
check "--check: an open rule is a finding" has "$WORK/g.out" "rule open to any source: ufw allow 8000/tcp"
# the run's own CIDR replaces the harness's /24
T_KEEP=1 STUB_UFW_ADDED="$ADDED" T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$ALL" \
    run_script "$WORK/g.out" --allow-from 192.168.1.50 --apply --remove-leftovers; rc=$?
check "--remove-leftovers exits 0" test $rc -eq 0
check "--remove-leftovers deletes this script's old rule" has "$STUB_UFW_LOG" "delete allow from 192.168.1.0/24 to any port 8800 proto tcp"
check "--remove-leftovers keeps an SSH rule on a port not found now" hasnt "$STUB_UFW_LOG" "delete allow from 192.168.1.0/24 to any port 2222"
check "... and says why" has "$WORK/g.out" "kept, because it may be how you get in"
check "--remove-leftovers leaves rules of others" hasnt "$STUB_UFW_LOG" "delete allow 8000"
run_script "$WORK/g.out" --check --remove-leftovers; rc=$?
check "--check with --remove-leftovers is a usage error" test $rc -eq 2

# -- 9. overlap with the Docker subnets ------------------------------------------------
echo "subnet overlap"
new_etc over
STUB_HOST_NETS="172.20.1.5/24" go "$INACTIVE"
stopped "a host network inside the Docker subnets"
check "overlap: nothing is added" hasnt "$STUB_UFW_LOG" "allow from"
check "overlap: names both and the ways out" has "$WORK/g.out" "--allow-subnet-overlap"
T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/g.out" --allow-from 172.20.0.0/24 --apply; rc=$?
stopped "a management network inside the Docker subnets"
STUB_HOST_NETS="172.20.1.5/24" go "$INACTIVE" --allow-subnet-overlap; went "--allow-subnet-overlap"
STUB_HOST_NETS="172.20.1.5/24" go "$INACTIVE" --no-docker-subnets; went "--no-docker-subnets"

# -- 10. free space and whole rule files -----------------------------------------------
echo "rule files"
new_etc full
STUB_DF_AVAIL=100 go "$INACTIVE"
stopped "little free space"
check "little free space: nothing is added" hasnt "$STUB_UFW_LOG" "allow from"
new_etc cut
cp "$E/user.rules" "$WORK/user.rules.before"
STUB_UFW_CUT=1 go "$INACTIVE"
stopped "a rule file cut off while writing"
check "cut off: says so" has "$WORK/g.out" "was not written whole"
check "cut off: the file is put back" cmp -s "$E/user.rules" "$WORK/user.rules.before"
check "cut off: ufw is not enabled" hasnt "$STUB_UFW_LOG" "enable"
check "cut off: no copies stay" test -z "$(find "$E" -name '.setup-ufw-saved.*')"
new_etc broken
printf '*filter\n-A half' > "$E/user6.rules"
go "$INACTIVE"
stopped "a rule file that is not whole beforehand"
check "not whole beforehand: nothing is added" hasnt "$STUB_UFW_LOG" "allow from"

# -- 11. SSH ports from ListenAddress and a systemd socket -----------------------------
echo "ssh ports"
new_etc ports
printf 'ListenAddress 192.168.1.104:2222\nListenAddress [::]:2223\nListenAddress ::1\n' > "$WORK/sshd-listen"
T_SSHD="$WORK/sshd-listen" go "$INACTIVE"
check "ListenAddress host:port gets an SSH rule" has "$STUB_UFW_LOG" "port 2222 proto tcp comment beta-ws: ssh"
check "ListenAddress [v6]:port gets an SSH rule" has "$STUB_UFW_LOG" "port 2223 proto tcp comment beta-ws: ssh"
STUB_SOCKET="[::]:2224 (Stream)" go "$INACTIVE"
check "the port of an active ssh.socket gets an SSH rule" has "$STUB_UFW_LOG" "port 2224 proto tcp comment beta-ws: ssh"

# -- 12. rules that match, ENABLED=no, stock rule files -------------------
echo "matching rules"
new_etc same
printf '%s\n' "ufw allow from 192.168.1.0/24 to any port 22 proto tcp comment 'my ssh'" \
    "ufw allow from 172.16.0.0/12 comment 'my docker'" \
    "ufw allow from 192.168.1.0/24 to any port 9000 proto tcp" > "$ADDED"
STUB_UFW_ADDED="$ADDED" go "$INACTIVE"; went "rules that match, inactive ufw"
check "a matching SSH rule is not added again" hasnt "$STUB_UFW_LOG" "port 22 proto tcp"
check "a matching subnet rule is not added again" hasnt "$STUB_UFW_LOG" "allow from 172.16.0.0/12"
check "a matching port rule is not added again" hasnt "$STUB_UFW_LOG" "port 9000 proto tcp"
check "the other port rules are added" has "$STUB_UFW_LOG" "port 3000 proto tcp"

echo "ENABLED=no"
new_etc off
go "$INACTIVE"
echo "ENABLED=no" > "$E/ufw.conf"
: > "$STUB_STATE/kernel/user"
T_KEEP=1 T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$ALL" run_script "$WORK/g.out" --check --allow-from "$CIDR"
check "--check: ENABLED=no on a loaded ufw is a finding" has "$WORK/g.out" "ufw.conf says ENABLED=no"
T_KEEP=1 T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$ALL" run_script "$WORK/g.out" --allow-from "$CIDR"
check "a preview does not enable" hasnt "$STUB_UFW_LOG" "--force"
T_KEEP=1 go "$ALL"; went "rerun with ENABLED=no"
check "enables before it reloads" test "$(grep -E '^(--force enable|reload)' "$STUB_UFW_LOG" | tr '\n' ,)" = "--force enable,reload,"
new_etc off-loaded
go "$INACTIVE"
echo "ENABLED=no" > "$E/ufw.conf"
T_KEEP=1 go "$ALL"; went "ENABLED=no with every rule loaded"
check "... is enabled again" has "$E/ufw.conf" "ENABLED=yes"
new_etc fresh
echo "ENABLED=no" > "$E/ufw.conf"
go "$INACTIVE"; went "an inactive ufw"
check "an inactive ufw is only enabled" test "$(grep -E '^(--force enable|reload)' "$STUB_UFW_LOG" | tr '\n' ,)" = "--force enable,"

new_etc signals
go "$INACTIVE" --docker-user
STUB_UFW_SIGNAL=HUP T_KEEP=1 go "$ALL" --docker-user --allow-from 192.168.2.0/24
went "a signal during the reload (HUP to ufw)"
STUB_UFW_SIGNAL=INT T_KEEP=1 go "$ALL" --docker-user --allow-from 192.168.3.0/24
went "a signal during the reload (INT to ufw)"
STUB_UFW_SIGNAL=TERM T_KEEP=1 go "$ALL" --docker-user --allow-from 192.168.4.0/24
went "a signal during the reload (TERM to ufw)"
net=5
for sig in INT:130 TERM:143; do
    STUB_UFW_SIGNAL="script-${sig%:*}" T_KEEP=1 go "$ALL" --docker-user --allow-from "192.168.$net.0/24"
    check "a signal during the reload (${sig%:*} to the script): stops with its status" test $rc -eq "${sig#*:}"
    check "... says ufw finished first (${sig%:*})" has "$WORK/g.out" "was completed first"
    check "... does not say Done (${sig%:*})" hasnt "$WORK/g.out" "Done. Verify"
    check "... with the new rules loaded (${sig%:*})" has "$STUB_STATE/kernel/after" "192.168.$net.0/24"
    net=$(( net + 1 ))
done

new_etc rate
go "$INACTIVE" --docker-user
sed -i 's|--limit 3/min|--limit 9/min|' "$E/after.rules"; cp "$E/after.rules" "$STUB_STATE/kernel/after"
T_KEEP=1 go "$ALL" --docker-user; went "a block that changes in its log rate only"
check "a changed block is reloaded even when the loaded rules compare equal" has "$STUB_UFW_LOG" "reload"

echo "rules before a service port, and replaced rules"
new_etc svc
for r in "deny 3000/tcp" "limit 3000/tcp"; do
    echo "ufw $r" > "$ADDED"
    T_ETC="$E" STUB_UFW_ADDED="$ADDED" STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/g.out" --allow-from "$CIDR"
    check "'$r': the preview reports it" has "$WORK/g.out" "sudo ufw delete $r"
    STUB_UFW_ADDED="$ADDED" go "$INACTIVE"; went "'$r' before a service port"
    check "'$r': --apply reports it" has "$WORK/g.out" "sudo ufw delete $r"
    STUB_UFW_ADDED="$ADDED" T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$ALL" run_script "$WORK/g.out" --check --allow-from "$CIDR"
    check "'$r': --check reports it" has "$WORK/g.out" "'ufw $r' comes before the allow rule for a port"
done
for r in deny reject limit; do
    echo "ufw $r from 192.168.1.0/24 to any port 3000 proto tcp" > "$ADDED"
    T_ETC="$E" STUB_UFW_ADDED="$ADDED" STUB_UID=0 STUB_UFW_STATUS="$INACTIVE" run_script "$WORK/g.out" --allow-from "$CIDR"
    check "a $r that the allow replaces: the preview says so" has "$WORK/g.out" "note: replaces the rule: ufw $r from 192.168.1.0/24"
    STUB_UFW_ADDED="$ADDED" go "$INACTIVE"
    check "... and --apply says so ($r)" has "$WORK/g.out" "note: replaces the rule: ufw $r from 192.168.1.0/24"
done
printf '%s\n' "ufw deny in on eth0 from 192.168.1.0/24 to any port 3000 proto tcp" \
    "ufw deny from 192.168.1.0/24 to 192.168.1.104 port 3000 proto tcp" \
    "ufw deny from 192.168.1.0/24 to any port 3000" > "$ADDED"
STUB_UFW_ADDED="$ADDED" go "$INACTIVE"
check "a rule with an interface, another destination or protocol is not replaced" hasnt "$WORK/g.out" "note: replaces"

echo "a logged SSH rule"
new_etc logged
printf 'Status: active\nDefault: deny (incoming), allow (outgoing), disabled (routed)\n\nTo  Action  From\n--  ------  ----\n22/tcp ALLOW IN 192.168.1.0/24 (log) # mine\n' > "$WORK/status-log.txt"
for tag in log log-all; do
    sed "s/(log)/($tag)/" "$WORK/status-log.txt" > "$WORK/status-tag.txt"
    T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$WORK/status-tag.txt" run_script "$WORK/g.out" --check --allow-from "$CIDR"
    check "--check sees an SSH rule marked ($tag)" hasnt "$WORK/g.out" "missing SSH rule"
done

echo "stock rule files and damaged ones"
new_etc stock
printf '*filter\n-A ufw-before-input -j BADRULE\nCOMMIT\n' > "$E/before.rules"
printf '*filter\n-A ufw-after-input -j BADRULE\nCOMMIT\n' > "$E/after.rules"
go "$INACTIVE"; went "before.rules and after.rules are not test-loaded"
new_etc baduser
printf '*filter\n-A BADRULE\nCOMMIT\n' > "$E/user.rules"
go "$INACTIVE"; stopped "a user.rules that iptables-restore rejects"
new_etc badblock
printf '*filter\nCOMMIT\n%s\n*filter\n-A BADRULE\nCOMMIT\n%s\n' "$(sed -n 's/^DOCKER_BEGIN="\(.*\)"$/\1/p' "$SCRIPT")" "$(sed -n 's/^DOCKER_END="\(.*\)"$/\1/p' "$SCRIPT")" > "$E/after.rules"
go "$INACTIVE"; stopped "a managed block that iptables-restore rejects"
new_etc bad6
printf '*filter\n-A BADRULE\nCOMMIT\n' > "$E/user6.rules"
go "$INACTIVE"; stopped "a rejected user6.rules with IPV6=yes"
echo "IPV6=no" > "$UFW_DEFAULT_FILE"
go "$INACTIVE"; went "... and with IPV6=no"
echo "IPV6=yes" > "$UFW_DEFAULT_FILE"
new_etc marker
printf '*filter\nCOMMIT\n%s\n*filter\nCOMMIT\n' "$(sed -n 's/^DOCKER_BEGIN="\(.*\)"$/\1/p' "$SCRIPT")" > "$E/after.rules"
go "$INACTIVE" --docker-user; stopped "a block without its end marker"
check "... nothing is added" hasnt "$STUB_UFW_LOG" "allow from"
new_etc leftcopy
cp "$E/user.rules" "$E/.setup-ufw-saved.user.rules"
printf '*filter\n-A half' > "$E/user.rules"
go "$INACTIVE"; stopped "a cut-off file with a saved copy"
check "names the copy and how to put it back" has "$WORK/g.out" "sudo cp $(readlink -f "$E")/.setup-ufw-saved.user.rules $E/user.rules"
new_etc link
mkdir -p "$WORK/elsewhere"; mv "$E/user.rules" "$WORK/elsewhere/user.rules"; ln -s "$WORK/elsewhere/user.rules" "$E/user.rules"
cp "$WORK/elsewhere/user.rules" "$WORK/user.rules.before"
STUB_UFW_CUT=1 go "$INACTIVE"; stopped "a cut-off symlinked user.rules"
check "the symlink stays a symlink" test -L "$E/user.rules"
check "its file is put back" cmp -s "$E/user.rules" "$WORK/user.rules.before"
check "no copies stay beside it" test -z "$(find "$E" "$WORK/elsewhere" -name '.setup-ufw-saved.*')"

echo "interfaces"
new_etc ifaces
echo "ufw deny in on eth0 to any port 22" > "$ADDED"
STUB_UFW_ADDED="$ADDED" go "$INACTIVE"; stopped "a deny on the network interface"
echo "ufw deny in on br-lan to any port 22" > "$ADDED"
STUB_UFW_ADDED="$ADDED" go "$INACTIVE"; stopped "a deny on a bridge that is not Docker's"
echo "ufw deny in on br-0123456789ab to any port 22" > "$ADDED"
STUB_UFW_ADDED="$ADDED" go "$INACTIVE"; went "a deny on a Docker bridge"
STUB_HOST_IF=br-lan STUB_HOST_NETS="172.20.1.5/24" go "$INACTIVE"; stopped "a host network on br-lan inside the subnets"
STUB_HOST_IF=br-0123456789ab STUB_HOST_NETS="172.20.0.1/16" go "$INACTIVE"; went "a Docker bridge is not a host network"
STUB_HOST_NETS="172.20.1.5/24" T_ETC="$E" STUB_UID=0 STUB_UFW_STATUS="$ALL" run_script "$WORK/g.out" --check --allow-from "$CIDR"
check "--check reports the overlap" has "$WORK/g.out" "FINDING: these overlap"

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" -eq 0 ]
