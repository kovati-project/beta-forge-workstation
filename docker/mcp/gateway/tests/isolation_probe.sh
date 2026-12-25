#!/usr/bin/env bash
# The network around mcp-browser and mcp-fetch, against the running containers
# (#68; run by .github/workflows/mcp-code-exec.yml on a throwaway runner). Needs
# mcp-browser, mcp-fetch, mcp-relay, mcp-egress and mcp-filesystem up.
#
# The probe runs in the network namespace of each server but not in its image, so
# neither egress_guard.py nor the browser's filter is in the way: this is what code
# that took the container over could reach. As a control, the same targets are
# reached from an ordinary container on ai-workstation.
#
# Usage: bash docker/mcp/gateway/tests/isolation_probe.sh   (exit 0 = isolated)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGE=$(docker inspect -f '{{.Config.Image}}' mcp-relay)
HOST_PORT=18099

fail() { echo "FAIL  $*" >&2; exit 1; }
# address_on <container> <network name ending>
address_on() {
    docker inspect -f '{{range $n, $c := .NetworkSettings.Networks}}{{$n}} {{$c.IPAddress}}{{"\n"}}{{end}}' "$1" \
        | awk -v end="$2" 'substr($1, length($1) - length(end) + 1) == end {print $2}'
}
gateway_of() { docker network inspect -f '{{(index .IPAM.Config 0).Gateway}}' "$1"; }

docker version --format 'Docker {{.Server.Version}}'
isolated=$(docker inspect -f '{{range $n, $_ := .NetworkSettings.Networks}}{{$n}}{{"\n"}}{{end}}' mcp-browser | grep .)
[[ "$isolated" == *mcp-isolated && "$isolated" != *$'\n'* ]] || fail "mcp-browser is on: $isolated"
[[ "$(docker inspect -f '{{range $n, $_ := .NetworkSettings.Networks}}{{$n}}{{"\n"}}{{end}}' mcp-fetch | grep .)" == "$isolated" ]] \
    || fail "mcp-fetch is not on $isolated only"
[[ -z "$(address_on mcp-egress ai-workstation)" ]] || fail "mcp-egress is on ai-workstation"
# The isolated gateway mode: the host has no address on their bridge, so nothing
# there to connect to. (Its .1 is not worth dialling: Docker may give it to a
# container.) An `internal` network without that mode does have one.
bridge="br-$(docker network inspect -f '{{.Id}}' "$isolated" | cut -c1-12)"
ip link show dev "$bridge" >/dev/null || fail "no such bridge: $bridge"
[[ -z "$(ip -4 -o addr show dev "$bridge")" ]] || fail "the host has an address on $bridge: $(ip -4 -o addr show dev "$bridge")"
[[ -n "$(ip -4 -o addr show dev "br-$(docker network inspect -f '{{.Id}}' ai-workstation | cut -c1-12)")" ]] \
    || fail "control: the host has no address on ai-workstation either"
echo "the host has no address on $isolated"

# A service on the host, on every address of it.
python3 -m http.server "$HOST_PORT" --bind 0.0.0.0 >/dev/null 2>&1 &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
for _ in $(seq 20); do curl -s -o /dev/null "http://127.0.0.1:$HOST_PORT/" && break; sleep 0.5; done

fs="$(address_on mcp-filesystem ai-workstation):3100"
gw="$(gateway_of ai-workstation):$HOST_PORT"
lan="$(ip -4 route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p'):$HOST_PORT"
[[ "$fs" != :* && "$gw" != :* && "$lan" != :* ]] || fail "an address is missing: $fs $gw $lan"

for target in "$fs" "$gw" "$lan"; do
    docker run --rm --network ai-workstation --entrypoint node "$IMAGE" -e "
        const [h, p] = '$target'.split(':');
        require('net').connect(p, h).on('connect', () => process.exit(0)).on('error', () => process.exit(1));
        setTimeout(() => process.exit(1), 5000)" || fail "control: $target is not reachable from ai-workstation either"
done
echo "control: all targets answer a container on ai-workstation"

TARGETS=$(printf '{"mcp-filesystem": "%s", "the host on ai-workstation": "%s", "the host on its LAN": "%s", "mcp-relay on ai-workstation": "%s", "the internet": "1.1.1.1:443", "cloud metadata": "169.254.169.254:80"}' \
    "$fs" "$gw" "$lan" "$(address_on mcp-relay ai-workstation):3101")
PROXIED=$(printf '["%s", "%s", "%s", "mcp-filesystem:3100", "mcp-relay:3101", "mcp-egress:3128", "localhost:3128", "169.254.169.254:80"]' "$fs" "$gw" "$lan")
for c in mcp-browser mcp-fetch; do
    echo "== from $c"
    docker run --rm -i --network "container:$c" -e TARGETS="$TARGETS" -e PROXIED="$PROXIED" \
        --entrypoint node "$IMAGE" - < "$HERE/isolation_probe.js" || fail "$c is not isolated"
done
echo "PASS"
