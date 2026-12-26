#!/usr/bin/env bash
# #217: security-hardening-audit.sh reads the port bindings of the OpenHands
# sandbox containers, stopped ones included, and never changes them.
#
# The audit runs in a throwaway repo against stub `docker`, `curl` and `sudo`.
# Nothing touches Docker, the network or the firewall.
#
# Usage: bash scripts/tests/test-audit-openhands-ports.sh   (exit 0 = all passed)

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
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}
says()      { grep -qF -- "$1" <<<"$OUT"; }
lacks()     { ! grep -qF -- "$1" <<<"$OUT"; }
log_has()   { grep -qF -- "$1" "$LOG"; }

REPO="$WORK/repo"
STUB="$WORK/bin"
CTR="$WORK/containers"   # <name>.running or <name>.stopped, holding PortBindings JSON
NET="$WORK/netmode"       # <name>: NetworkMode, "bridge" when there is no file
LOG="$WORK/docker.log"
mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$STUB"
cp "$ROOT/scripts/security-hardening-audit.sh" "$REPO/scripts/"
cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"

# docker: `ps` lists running containers, `ps -a` stopped ones too.
# STUB_DOCKER=down: no daemon. STUB_GONE=<name>: listed, but inspect fails.
cat > "$STUB/docker" <<'STUBEOF'
#!/usr/bin/env bash
echo "docker $*" >> "$LOG"
[[ "${STUB_DOCKER:-}" != down ]] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
case "$1" in
    ps)
        for f in "$CTR"/*.running; do [[ -e "$f" ]] && basename "$f" .running; done
        if [[ " $* " == *" -a "* ]]; then
            for f in "$CTR"/*.stopped; do [[ -e "$f" ]] && basename "$f" .stopped; done
        fi ;;
    inspect)
        name=${!#}
        [[ "$name" != "${STUB_GONE:-}" ]] || exit 1
        if [[ "$*" == *NetworkMode* ]]; then
            cat "$NET/$name" 2>/dev/null || echo bridge
        else
            cat "$CTR/$name".* 2>/dev/null || exit 1
        fi ;;
esac
exit 0
STUBEOF
for c in curl sudo; do printf '#!/usr/bin/env bash\nexit 1\n' > "$STUB/$c"; done
chmod +x "$STUB"/*

reset() { rm -rf "$CTR" "$NET"; mkdir -p "$CTR" "$NET"; : > "$LOG"; rm -f "$REPO/docker/.env"; }
ctr() { # ctr <name> <running|stopped> <HostIp...>
    local name=$1 state=$2 ip port=30000 sep="" json="{"
    shift 2
    for ip in "$@"; do
        port=$((port + 1))
        json+="$sep\"$port/tcp\":[{\"HostIp\":\"$ip\",\"HostPort\":\"$port\"}]"
        sep=","
    done
    echo "$json}" > "$CTR/$name.$state"
}
run() { # run [VAR=value ...]: sets OUT and RC, and BAD = the audit's FAIL lines about sandboxes
    OUT=$(env PATH="$STUB:$PATH" LOG="$LOG" CTR="$CTR" NET="$NET" "$@" \
        timeout 60 bash "$REPO/scripts/security-hardening-audit.sh" 2>&1 </dev/null)
    RC=$?
    BAD=$(grep -c '✗ .*OpenHands sandbox' <<<"$OUT")
}
fails_once() { [[ "$BAD" -eq 1 && "$RC" -ne 0 ]]; }
no_fail()    { [[ "$BAD" -eq 0 ]]; }
read_only()  { ! grep -Ev '^docker (ps|inspect|network ls)( |$)' "$LOG"; }

echo "no sandbox containers"
reset
echo '{"80/tcp":[{"HostIp":"","HostPort":"80"}]}' > "$CTR/openhands.running"
run
check "passes"                                  says '✓ No OpenHands sandbox containers'
check "another container is not inspected for it" \
    bash -c '! grep -Eq "^docker inspect .*HostConfig[.](PortBindings|NetworkMode).* openhands$" "$0"' "$LOG"

echo "all bound to the bridge gateway or loopback"
reset
ctr openhands-runtime-aaa running 172.17.0.1 172.17.0.1
ctr openhands-runtime-bbb stopped 127.0.0.1 ::1
echo 'null' > "$CTR/openhands-runtime-ccc.stopped"
run
check "passes"                                  says '✓ OpenHands sandbox ports bound to 172.17.0.1 or loopback (3 container(s))'
check "no FAIL"                                 no_fail

echo "a running container on 0.0.0.0"
reset
ctr openhands-runtime-good running 172.17.0.1
ctr openhands-runtime-old running 172.17.0.1 0.0.0.0
run
check "fails, exit non-zero"                    fails_once
check "names it"                                says "openhands-runtime-old (HostIp '0.0.0.0')"
check "does not name the good one"              lacks 'openhands-runtime-good'
check "no PASS"                                 lacks '✓ OpenHands sandbox'
check "prints the removal hint"                 says 'docker rm -f <name>'
check "points at the doc"                       says 'docs/security/access-model.md'
check "changes nothing"                         read_only

echo "a stopped container with an empty HostIp"
reset
ctr openhands-runtime-stopped stopped ""
run
check "fails"                                   fails_once
check "names it"                                says "openhands-runtime-stopped (HostIp '')"
check "stopped containers are listed"           log_has 'docker ps -a '
check "changes nothing"                         read_only

echo "the analyzer container on ::"
reset
ctr openhands-invariant-server stopped ::
run
check "fails"                                   fails_once
check "names it"                                says "openhands-invariant-server (HostIp '::')"

echo "another address"
reset
ctr openhands-runtime-lan running 192.168.1.103
run
check "warns"                                   says '⊘ OpenHands sandbox ports: openhands-runtime-lan is bound to 192.168.1.103'
check "no PASS"                                 lacks '✓ OpenHands sandbox'
check "no FAIL"                                 no_fail

for order in "192.168.1.5 0.0.0.0" "0.0.0.0 192.168.1.5"; do
    echo "one container bound to $order"
    reset
    # shellcheck disable=SC2086  # two addresses, one per port
    ctr openhands-runtime-mixed stopped $order
    run
    check "fails"                               fails_once
    check "names the wildcard"                  says "openhands-runtime-mixed (HostIp '0.0.0.0')"
done

echo "a wildcard after another address and an empty HostIp last"
reset
ctr openhands-runtime-mixed stopped 192.168.1.5 172.17.0.1 ""
run
check "fails"                                   fails_once

echo "two other addresses on one container"
reset
ctr openhands-runtime-lan running 192.168.1.5 192.168.1.6
run
check "warns once"                              test "$(grep -c '⊘ OpenHands sandbox' <<<"$OUT")" -eq 1

echo "host networking"
reset
echo 'null' > "$CTR/openhands-runtime-host.stopped"
echo host > "$NET/openhands-runtime-host"
run
check "warns"                                   says '⊘ OpenHands sandbox ports: openhands-runtime-host uses host networking'
check "no PASS"                                 lacks '✓ OpenHands sandbox'
check "changes nothing"                         read_only

echo "OPENHANDS_SANDBOX_BIND_IP from docker/.env"
reset
printf 'export OPENHANDS_SANDBOX_BIND_IP="10.200.0.1" # other bridge\n' > "$REPO/docker/.env"
ctr openhands-runtime-aaa running 10.200.0.1
run
check "passes"                                  says '✓ OpenHands sandbox ports bound to 10.200.0.1 or loopback'

echo "docker cannot be queried"
reset
ctr openhands-runtime-old running 0.0.0.0
run STUB_DOCKER=down
check "warns"                                   says '⊘ OpenHands sandbox ports not checked: cannot query docker'
check "no PASS"                                 lacks 'No OpenHands sandbox containers'
check "the audit still reaches its summary"     says 'Automated checks:'

echo "a container that cannot be inspected"
reset
ctr openhands-runtime-gone stopped 0.0.0.0
run STUB_GONE=openhands-runtime-gone
check "warns"                                   says '⊘ OpenHands sandbox ports: cannot inspect openhands-runtime-gone'
check "no PASS"                                 lacks '✓ OpenHands sandbox'

echo
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
