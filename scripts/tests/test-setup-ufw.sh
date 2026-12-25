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

# ss stub: no listeners, no established SSH sessions (host-independent).
cat > "$STUB/ss" <<'EOF'
#!/usr/bin/env bash
exit 0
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
  vllm-huihui:
    image: x
    ports:
      - "8004:8000"   # trailing comment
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
run_script() {
    local out=$1
    shift
    : > "$STUB_UFW_LOG"; : > "$STUB_SUDO_LOG"
    env -u SSH_CONNECTION -u SSH_CLIENT \
        PATH="$STUB:$PATH" \
        STUB_UFW_LOG="$STUB_UFW_LOG" STUB_SUDO_LOG="$STUB_SUDO_LOG" \
        STUB_UID="${STUB_UID:-1000}" STUB_UFW_STATUS="${STUB_UFW_STATUS:-}" \
        STUB_SUDO_FAIL="${STUB_SUDO_FAIL:-}" STUB_IPT_OUT="${STUB_IPT_OUT:-}" \
        UFW_ETC_DIR="${T_ETC:-$WORK/etc-ufw}" SSHD_CONFIG="$WORK/no-sshd-config" \
        UFW_COMPOSE_DIR="${T_COMPOSE:-$FX}" UFW_CADDYFILE="$WORK/Caddyfile" \
        bash "$SCRIPT" "$@" > "$out" 2>&1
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
check "dry run would allow 8004 (Huihui)" has "$WORK/dry.out" "port 8004 proto tcp"
check "dry run would allow 8005 (Huihui Coder)" has "$WORK/dry.out" "port 8005 proto tcp"
check "dry run would allow 8014 (Huihui bf16)" has "$WORK/dry.out" "port 8014 proto tcp"
check "dry run would allow 8015 (Huihui Coder bf16)" has "$WORK/dry.out" "port 8015 proto tcp"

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
check "apply allows 8004 from the CIDR" has "$STUB_UFW_LOG" "allow from 192.168.1.0/24 to any port 8004 proto tcp"
check "apply allows 8014 from the CIDR" has "$STUB_UFW_LOG" "allow from 192.168.1.0/24 to any port 8014 proto tcp"
check "apply allows 8015 from the CIDR" has "$STUB_UFW_LOG" "allow from 192.168.1.0/24 to any port 8015 proto tcp"
check "apply sets default deny incoming" has "$STUB_UFW_LOG" "default deny incoming"
check "apply sets default allow outgoing" has "$STUB_UFW_LOG" "default allow outgoing"
check "apply enables ufw" has "$STUB_UFW_LOG" "--force enable"
check "apply never opens a rule to anywhere" hasnt "$STUB_UFW_LOG" "allow from any"
check "apply does not open the internal-only Postgres port" hasnt "$STUB_UFW_LOG" "port 5432"
for p in 3003 7860 8188 8501 8889 9090 5000 8190 6333 6334 9091 5001 3010 3004; do
  check "apply does not open loopback-only port $p (#257, #304, #329, #369, #291)" hasnt "$STUB_UFW_LOG" "port $p proto"
done
# lockout protection: SSH allow is issued before default policy and enable
ssh_line=$(grep -n "port 22 proto tcp" "$STUB_UFW_LOG" | head -1 | cut -d: -f1)
def_line=$(grep -n "default deny incoming" "$STUB_UFW_LOG" | head -1 | cut -d: -f1)
en_line=$(grep -n -- "--force enable" "$STUB_UFW_LOG" | head -1 | cut -d: -f1)
check "ssh rule precedes default-deny" test "${ssh_line:-999}" -lt "${def_line:-0}"
check "default-deny precedes enable" test "${def_line:-999}" -lt "${en_line:-0}"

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
check "check does not call 8004 'ok' when ufw is inactive (rule missing)" hasnt "$WORK/check-inactive.out" "ok       8004/tcp"
check "check says the live rule for 8004 is missing" has "$WORK/check-inactive.out" "note     8004/tcp"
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

run_script "$WORK/check-apply.out" --check --apply; rc=$?
check "--check combined with --apply is a usage error" test $rc -eq 2

# -- 6b. --check must not pass when it cannot verify, and must verify live state ------------
echo "check (verification)"
CLEAN="$WORK/docker-clean"; mkdir -p "$CLEAN"
cat > "$CLEAN/compose.clean.yml" <<'EOF'
services:
  vllm-huihui-fp8:
    image: x
    ports:
      - "8004:8000"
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
check "clean host: 8004 is 'ok' with the live rule verified" has "$WORK/check-clean.out" "ok       8004/tcp"
check "clean host: live DOCKER-USER chain verified" has "$WORK/check-clean.out" "live DOCKER-USER chain jumps to ufw-mgmt-docker"
check "clean host: no unverified checks" has "$WORK/check-clean.out" "0 unverified check(s)"

# unprivileged: ufw status and iptables unreadable -> UNKNOWN, exit 3, not 0
T_COMPOSE="$CLEAN" T_ETC="$BLOCK_ETC" STUB_UID=1000 STUB_SUDO_FAIL=1 \
    run_script "$WORK/check-unpriv.out" --check --allow-from "$CIDR"; rc=$?
check "unreadable ufw/iptables state exits 3, not 0" test $rc -eq 3
check "unreadable state is reported as UNKNOWN" has "$WORK/check-unpriv.out" "UNKNOWN: cannot read 'ufw status'"
check "unreadable live chain is reported as UNKNOWN" has "$WORK/check-unpriv.out" "live DOCKER-USER chain not readable"
check "result line says unverified is not a pass" has "$WORK/check-unpriv.out" "this is not a pass"
check "unverified: 8004 is not called ok" hasnt "$WORK/check-unpriv.out" "ok       8004/tcp"
check "unverified: 8004 is tagged unverified" has "$WORK/check-unpriv.out" "unverified 8004/tcp"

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
      - "8004:8000"
EOF
T_COMPOSE="$UNP" T_ETC="$BLOCK_ETC" STUB_UID=0 STUB_UFW_STATUS="$FULL" STUB_IPT_OUT="$IPT_OK" \
    run_script "$WORK/check-unparsed.out" --check --allow-from "$CIDR"; rc=$?
check "unparseable port entries make --check exit 1" test $rc -eq 1
check "unparseable entries are reported as UNPARSED" has "$WORK/check-unparsed.out" 'UNPARSED'
check "IPv6 bind entry is named" has "$WORK/check-unparsed.out" '[::1]:8080:80'
check "range entry is named" has "$WORK/check-unparsed.out" '8000-8010:8000-8010'
check "long-form entry is reported" has "$WORK/check-unparsed.out" 'target: 80'
check "parseable entries are still classified" has "$WORK/check-unparsed.out" "ok       8004/tcp"

# -- 7. real compose files are all classified (drift guard) -----------------------------
echo "repo compose drift"
REAL_DOCKER="$(cd "$HERE/../.." && pwd)/docker"
: > "$STUB_UFW_LOG"; : > "$STUB_SUDO_LOG"
env -u SSH_CONNECTION PATH="$STUB:$PATH" STUB_UFW_LOG="$STUB_UFW_LOG" STUB_SUDO_LOG="$STUB_SUDO_LOG" \
    STUB_UID=0 STUB_UFW_STATUS="$GOOD" UFW_ETC_DIR="$WORK/etc-ufw" SSHD_CONFIG="$WORK/none" \
    UFW_COMPOSE_DIR="$REAL_DOCKER" bash "$SCRIPT" --check > "$WORK/real.out" 2>&1
check "every port published in docker/compose.*.yml is in PORT_TABLE or internal-only" hasnt "$WORK/real.out" "NOT in PORT_TABLE"
check "real compose: vLLM Huihui 8004/8005 (FP8) and 8014/8015 (bf16) are covered" bash -c "grep -q ' 8004/tcp' '$WORK/real.out' && grep -q ' 8005/tcp' '$WORK/real.out' && grep -q ' 8014/tcp' '$WORK/real.out' && grep -q ' 8015/tcp' '$WORK/real.out'"
check "real compose: every published port parses (no UNPARSED)" hasnt "$WORK/real.out" "UNPARSED"
check "real compose: dify-api 5001 is loopback only (#329)" grep -Eq "ok +5001/tcp +dify-api .*loopback only" "$WORK/real.out"
check "real compose: dify-web 3010 is loopback only (#369)" grep -Eq "ok +3010/tcp +dify-web .*loopback only" "$WORK/real.out"
check "real compose: openhands-overseer 3004 is loopback only (#291)" grep -Eq "ok +3004/tcp +openhands-overseer .*loopback only" "$WORK/real.out"

echo
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" -eq 0 ]
