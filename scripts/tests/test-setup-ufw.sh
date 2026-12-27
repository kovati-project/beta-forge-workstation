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
# `ufw show added` is rebuilt from the `allow` commands logged so far, so the
# script's lockout check sees the SSH rules it just issued.
cat > "$STUB/ufw" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$STUB_UFW_LOG"
case "$1 $2" in
  "status verbose")
    [ -f "${STUB_UFW_STATUS:-/nonexistent}" ] || { echo "ERROR: You need to be root to run this script" >&2; exit 1; }
    cat "$STUB_UFW_STATUS" ;;
  "show added")
    grep '^allow ' "$STUB_UFW_LOG" | sed 's/^/ufw /' ;;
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

# iptables stub: `iptables -S DOCKER-USER` prints the file STUB_IPT_OUT, or
# fails when it is unset (chain unreadable: no privilege).
cat > "$STUB/iptables" <<'EOF'
#!/usr/bin/env bash
[ -f "${STUB_IPT_OUT:-/nonexistent}" ] || exit 1
cat "$STUB_IPT_OUT"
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

# iptables-restore stub (only reached with --docker-user; not used here).
cat > "$STUB/iptables-restore" <<'EOF'
#!/usr/bin/env bash
cat >/dev/null
exit 0
EOF
chmod +x "$STUB"/*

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
touch "$WORK/etc-ufw/after.rules"

CIDR=192.168.1.0/24

# run_script <outfile> <args...>   (env: STUB_UID, STUB_UFW_STATUS)
# The script's process tree is read from a fake /proc (T_PROC, see `session`):
# its parent is pid 9000000+, which only exists when a test describes it.
run_script() {
    local out=$1
    shift
    : > "$STUB_UFW_LOG"; : > "$STUB_SUDO_LOG"
    env -u SSH_CONNECTION -u SSH_CLIENT -u TERM_PROGRAM -u VSCODE_IPC_HOOK_CLI \
        ${T_TERM_PROGRAM:+"TERM_PROGRAM=$T_TERM_PROGRAM"} \
        ${T_SSH_CONNECTION:+"SSH_CONNECTION=$T_SSH_CONNECTION"} \
        UFW_PROC_DIR="${T_PROC:-$WORK/proc-none}" STUB_SS_PEERS="${STUB_SS_PEERS:-}" STUB_SS_FAIL="${STUB_SS_FAIL:-}" \
        PATH="$STUB:$PATH" \
        STUB_UFW_LOG="$STUB_UFW_LOG" STUB_SUDO_LOG="$STUB_SUDO_LOG" \
        STUB_UID="${STUB_UID:-1000}" STUB_UFW_STATUS="${STUB_UFW_STATUS:-}" \
        STUB_SUDO_FAIL="${STUB_SUDO_FAIL:-}" STUB_IPT_OUT="${STUB_IPT_OUT:-}" \
        UFW_ETC_DIR="${T_ETC:-$WORK/etc-ufw}" SSHD_CONFIG="$WORK/no-sshd-config" \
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
mkdir -p "$WORK/etc-ufw-hint"; touch "$WORK/etc-ufw-hint/after.rules"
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
STUB_UID=0 STUB_UFW_STATUS="$ALL" run_script "$WORK/idem.out" --allow-from "$CIDR" --apply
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
      - "3001:3000"
    networks:
      n:
        aliases: [graphs, dash.board]
  minio:
    ports:
      - "9001:9001"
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
check "...and takes no other list for aliases" hasnt "$WORK/check-names.out" "EXPOSED  9001/tcp"
sed 's/dash\.board/dashXboard/; s/:8800/:8801/' "$WORK/Caddyfile-names" > "$WORK/Caddyfile-other"
T_COMPOSE="$NAMES" T_CADDY="$WORK/Caddyfile-other" STUB_UID=0 STUB_UFW_STATUS="$GOOD" \
    run_script "$WORK/check-other.out" --check --allow-from "$CIDR"
check "check wants the whole name" hasnt "$WORK/check-other.out" "EXPOSED  3001/tcp"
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
printf '%s\n' "# BEGIN BETA-WORKSTATION UFW-DOCKER (managed by scripts/setup-ufw.sh - do not edit by hand)" "COMMIT" > "$BLOCK_ETC/after.rules"
IPT_OK="$WORK/ipt-ok.txt"; printf '%s\n' "-N DOCKER-USER" "-A DOCKER-USER -j ufw-mgmt-docker" "-A DOCKER-USER -j RETURN" > "$IPT_OK"
IPT_EMPTY="$WORK/ipt-empty.txt"; printf '%s\n' "-N DOCKER-USER" "-A DOCKER-USER -j RETURN" > "$IPT_EMPTY"

T_COMPOSE="$CLEAN" T_ETC="$BLOCK_ETC" STUB_UID=0 STUB_UFW_STATUS="$FULL" STUB_IPT_OUT="$IPT_OK" \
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
T_COMPOSE="$CLEAN" T_ETC="$BLOCK_ETC" STUB_UID=0 STUB_UFW_STATUS="$FULL" STUB_IPT_OUT="$IPT_EMPTY" \
    run_script "$WORK/check-noload.out" --check --allow-from "$CIDR"; rc=$?
check "block in after.rules but chain not loaded exits 1" test $rc -eq 1
check "says the block is not loaded" has "$WORK/check-noload.out" "but NOT loaded"

# after.rules not readable by the user and no sudo: UNKNOWN, exit 3
if [ "$EUID" -ne 0 ]; then
    LOCKED_ETC="$WORK/etc-ufw-locked"; mkdir -p "$LOCKED_ETC"
    cp "$BLOCK_ETC/after.rules" "$LOCKED_ETC/after.rules"; chmod 000 "$LOCKED_ETC/after.rules"
    T_COMPOSE="$CLEAN" T_ETC="$LOCKED_ETC" STUB_UID=1000 STUB_UFW_STATUS="$FULL" STUB_IPT_OUT="$IPT_OK" STUB_SUDO_FAIL=1 \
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
T_COMPOSE="$UNP" T_ETC="$BLOCK_ETC" STUB_UID=0 STUB_UFW_STATUS="$FULL" STUB_IPT_OUT="$IPT_OK" \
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

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" -eq 0 ]
