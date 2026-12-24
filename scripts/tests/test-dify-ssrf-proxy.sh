#!/bin/bash
# Real-image test of Dify's SSRF proxy (#305): starts dify-ssrf-proxy from
# docker/compose.agentic.yml (the service definition as deployed: image, read-only
# root, no capabilities, configs/dify/ssrf-proxy/squid.conf) and checks, through it:
#   - public sites load over http and https (CONNECT);
#   - private, loopback, link-local/metadata and container-name targets get 403,
#     also as IPv6 / IPv4-mapped literals and over CONNECT;
#   - a client on dify-internal (where dify-sandbox sits) has no direct way out;
#   - the cache manager is refused; the healthcheck turns healthy.
# A stand-in victim on ai-workstation shows the refusal is the proxy's doing: the
# same URL answers 200 when fetched directly.
#
# Needs a Docker daemon and internet access (CI: .github/workflows/dify-ssrf-proxy.yml).
# Creates the ai-workstation network if missing, and containers/networks named
# ssrftest-* / dify-ssrf-proxy; removes what it created on exit.
#
# Usage: bash scripts/tests/test-dify-ssrf-proxy.sh

set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
COMPOSE=(docker compose -p ssrftest -f "$REPO_ROOT/docker/compose.agentic.yml")
CURL_IMAGE=curlimages/curl:8.24.0
VICTIM_IMAGE=caddy:2.11.9-alpine
INTERNAL_NET=ssrftest_dify-internal
PROXY=http://dify-ssrf-proxy:3128

PASS=0
FAIL=0
CREATED_NET=0

ok()   { echo "PASS  $*"; PASS=$((PASS + 1)); }
bad()  { echo "FAIL  $*"; FAIL=$((FAIL + 1)); }

cleanup() {
    docker rm -f ssrftest-victim >/dev/null 2>&1
    "${COMPOSE[@]}" down -v --remove-orphans >/dev/null 2>&1
    if [ "$CREATED_NET" = 1 ]; then docker network rm ai-workstation >/dev/null 2>&1; fi
}
trap cleanup EXIT

# curl from a throwaway container on the given network; prints "<http_code> <http_connect>"
curl_on() {
    local net="$1"; shift
    docker run --rm --network "$net" "$CURL_IMAGE" -s -o /dev/null --max-time 20 \
        -w '%{http_code} %{http_connect}' "$@" 2>/dev/null
}

if ! docker network inspect ai-workstation >/dev/null 2>&1; then
    docker network create ai-workstation >/dev/null || { echo "cannot create ai-workstation"; exit 1; }
    CREATED_NET=1
fi

# Only the proxy (it has no dependencies); the unset Dify keys only cause warnings.
if ! "${COMPOSE[@]}" up -d dify-ssrf-proxy; then
    echo "FAIL  docker compose up dify-ssrf-proxy"
    exit 1
fi
docker run -d --name ssrftest-victim --network ai-workstation "$VICTIM_IMAGE" \
    caddy respond --listen :8080 victim >/dev/null || { echo "FAIL  victim did not start"; exit 1; }

# wait until squid listens (the healthcheck is checked at the end)
for _ in $(seq 1 30); do
    [ "$(curl_on ai-workstation -x "$PROXY" http://example.com/ | cut -d' ' -f1)" = 200 ] && break
    sleep 2
done

echo "--- squid -k parse"
parse_out=$(docker exec dify-ssrf-proxy squid-gnutls -k parse -f /etc/squid/squid.conf 2>&1)
echo "$parse_out" | grep -iE 'warning|error|fatal' || true
if grep -qiE 'error|fatal' <<< "$parse_out"; then bad "squid.conf parses without errors"; else ok "squid.conf parses without errors"; fi

echo "--- control: the victim answers directly"
r=$(curl_on ai-workstation http://ssrftest-victim:8080/)
[ "${r%% *}" = 200 ] && ok "direct http://ssrftest-victim:8080/ -> 200" || bad "direct victim: $r"

echo "--- public targets through the proxy (from dify-internal, like the sandbox)"
for url in http://example.com/ https://example.com/; do
    r=$(curl_on "$INTERNAL_NET" -x "$PROXY" "$url")
    [ "${r%% *}" = 200 ] && ok "$url -> 200" || bad "$url: $r (want 200)"
done
r=$(curl_on ai-workstation -x "$PROXY" https://example.com/)
[ "${r%% *}" = 200 ] && ok "https://example.com/ from ai-workstation (plugin daemon's network) -> 200" || bad "from ai-workstation: $r"

echo "--- no direct way out from dify-internal"
r=$(curl_on "$INTERNAL_NET" https://example.com/)
[ "${r%% *}" != 200 ] && ok "https://example.com/ without the proxy fails ($r)" || bad "dify-internal reached the internet directly"

echo "--- private targets through the proxy get 403"
for url in \
    http://ssrftest-victim:8080/ \
    http://dify-ssrf-proxy:8080/ \
    http://127.0.0.1:8080/ \
    http://localhost:8080/ \
    http://169.254.169.254/latest/meta-data/ \
    http://10.0.0.1:8080/ \
    http://172.17.0.1:8080/ \
    http://192.168.1.1:8080/ \
    http://100.100.100.200/ \
    http://0.0.0.0:8080/ \
    'http://[::1]:8080/' \
    'http://[::ffff:127.0.0.1]:8080/' \
    'http://[::ffff:a9fe:a9fe]/' \
    'http://[fd00:ec2::254]/' \
    'http://[fe80::1]/'; do
    r=$(curl_on "$INTERNAL_NET" -x "$PROXY" "$url")
    [ "${r%% *}" = 403 ] && ok "$url -> 403" || bad "$url: $r (want 403)"
done
# other spellings of loopback must not get through (403, or an error from squid)
for url in http://2130706433:8080/ http://0x7f000001:8080/ http://127.1:8080/; do
    r=$(curl_on "$INTERNAL_NET" -x "$PROXY" "$url")
    case "${r%% *}" in 2*|3*) bad "$url: $r (got through)";; *) ok "$url -> ${r%% *}";; esac
done

echo "--- CONNECT to private targets gets 403"
for url in https://ssrftest-victim:8443/ https://127.0.0.1/ https://169.254.169.254/ https://ssrftest-victim/; do
    r=$(curl_on "$INTERNAL_NET" -x "$PROXY" "$url")
    [ "${r##* }" = 403 ] && ok "CONNECT $url -> 403" || bad "CONNECT $url: $r (want CONNECT 403)"
done

echo "--- the cache manager is refused"
r=$(curl_on "$INTERNAL_NET" "$PROXY/squid-internal-mgr/info")
[ "${r%% *}" != 200 ] && ok "cache manager -> ${r%% *}" || bad "cache manager answered 200"

echo "--- refusals are logged"
if grep -q 'TCP_DENIED/403' <<< "$(docker logs dify-ssrf-proxy 2>&1)"; then ok "TCP_DENIED/403 in docker logs"; else bad "no TCP_DENIED/403 in docker logs"; fi

echo "--- healthcheck"
status=""
for _ in $(seq 1 30); do
    status=$(docker inspect -f '{{.State.Health.Status}}' dify-ssrf-proxy 2>/dev/null)
    [ "$status" = healthy ] && break
    sleep 3
done
[ "$status" = healthy ] && ok "healthcheck: healthy" || bad "healthcheck: ${status:-none}"

echo "--- runs as non-root"
uid=$(docker inspect -f '{{.Config.User}}' dify-ssrf-proxy)
case "$uid" in ""|0|root|0:*|root:*) bad "runs as root ($uid)";; *) ok "image user $uid";; esac

echo ""
echo "$PASS passed, $FAIL failed"
if [ "$FAIL" -ne 0 ]; then
    echo "--- dify-ssrf-proxy log"
    docker logs dify-ssrf-proxy 2>&1 | tail -50
    exit 1
fi
