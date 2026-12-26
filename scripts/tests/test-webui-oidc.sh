#!/usr/bin/env bash
# Open WebUI single sign-on through Authentik (#452) is opt-in: what
# docker/compose.webui.yml renders with and without the WEBUI_OIDC_* keys.
# Runs the real `docker compose config` (read-only, no daemon, no containers) on
# scratch copies with fake values; the real docker/.env is never read.
#
# Off by default is checked against origin/main's compose.webui.yml (equal config
# and config hash, so compose does not even recreate the container) for as long as
# that file has no SSO lines. Once they are on main, a comparison with main would
# fail every later change to the file, so only the checks against the file's own
# default render remain. BASE_REF names another baseline.
#
# COMPOSE_BIN runs the whole suite with another compose binary (a standalone
# docker-compose). Worth doing after a change to the environment list: up to 2.24.1
# compose refuses a list with two equal items, which newer releases accept.
#
# Usage: bash scripts/tests/test-webui-oidc.sh   (exit 0 = all passed)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP="$(mktemp -d)" || exit 1
trap 'rm -rf "$TMP"' EXIT
PASS=0; FAIL=0
check() { if eval "$2"; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "FAIL: $1"; fi; }

if [[ -n "${COMPOSE_BIN:-}" ]]; then COMPOSE=("$COMPOSE_BIN"); else COMPOSE=(docker compose); fi
"${COMPOSE[@]}" version >/dev/null 2>&1 || { echo "needs ${COMPOSE[*]}"; exit 1; }
BASE_REF="${BASE_REF:-origin/main}"

mkdir -p "$TMP/new/docker" "$TMP/base/docker"
cp "$REPO/docker/compose.webui.yml" "$TMP/new/docker/"
if ! git -C "$REPO" show "$BASE_REF:docker/compose.webui.yml" > "$TMP/base/docker/compose.webui.yml"; then
    echo "FAIL: cannot read compose.webui.yml of $BASE_REF (git fetch origin main)"
    exit 1
fi

# compose NAME ARGS...: an empty environment, so nothing exported here leaks in.
compose() {
    local dir="$TMP/$1/docker"; shift
    env -i PATH="$PATH" HOME="$TMP" "${COMPOSE[@]}" -f "$dir/compose.webui.yml" "$@"
}
# rendered NAME: config, warnings and config hash, without the scratch directory's name
rendered() { { compose "$1" config && compose "$1" config --hash open-webui; } 2>&1 | sed "s#$TMP/$1/#REPO/#g"; }
json() { compose new config --format json 2>/dev/null; }

# assert.py DEFAULT.json HOST [NAME=VALUE...]: the render on stdin is the default one
# plus exactly these environment variables, with extra_hosts pointing HOST at the gateway.
cat > "$TMP/assert.py" <<'PY'
import json, sys

def service(doc):
    svc = json.loads(doc)["services"]["open-webui"]
    hosts = svc.get("extra_hosts") or []
    if isinstance(hosts, dict):                      # older compose renders a mapping
        hosts = ["%s=%s" % kv for kv in hosts.items()]
    hosts = sorted(str(h).replace(":", "=", 1) for h in hosts)
    return svc.pop("environment"), hosts, {k: v for k, v in svc.items() if k != "extra_hosts"}

base_env, _, base_rest = service(open(sys.argv[1]).read())
env, hosts, rest = service(sys.stdin.read())
want = dict(base_env, **dict(a.split("=", 1) for a in sys.argv[3:]))
bad = sorted(k for k in set(env) | set(want) if env.get(k) != want.get(k))
if hosts != [sys.argv[2] + "=host-gateway"]:
    bad.append("extra_hosts=%s" % hosts)
if rest != base_rest:
    bad.append("something else in the service changed")
if bad:
    sys.exit("    wrong or unexpected: %s" % bad)    # names only
PY

# ── Off by default ───────────────────────────────────────────────────────────
printf 'WEBUI_SECRET_KEY=fake-webui-key\nMCP_AUTH_TOKEN=fake-mcp\n' > "$TMP/base.env"
# keys that are present but empty
{ cat "$TMP/base.env"; printf 'WEBUI_OIDC_%s=\n' CLIENT_ID CLIENT_SECRET PROVIDER_URL \
    REDIRECT_URI PROVIDER_NAME ENABLE_SIGNUP MERGE_ACCOUNTS_BY_EMAIL CA_BUNDLE HOST; } > "$TMP/empty.env"

# comments aside, a baseline without SSO lines is the file as it was before them
compare_base=1
if grep -q WEBUI_OIDC_ < <(grep -v '^ *#' "$TMP/base/docker/compose.webui.yml"); then
    compare_base=""
    echo "note: $BASE_REF already has the SSO lines; not comparing the default render with it"
fi
for f in "$TMP/base.env" "$REPO/docker/.env.example" "$TMP/empty.env"; do
    n="$(basename "$f")"
    cp "$f" "$TMP/new/docker/.env"; cp "$f" "$TMP/base/docker/.env"
    new="$(rendered new)"; rc=$?
    check "$n: the file loads" '[ "$rc" = 0 ]'
    check "$n: no OAuth setting rendered" '! grep -qE "OAUTH|OPENID|SSL_CERT" <<<"$new"'
    if [[ -n "$compare_base" ]]; then
        base="$(rendered base)"
        check "$n: config and hash equal $BASE_REF" '[ -n "$base" ] && [ "$new" = "$base" ]'
    fi
done

cp "$TMP/base.env" "$TMP/new/docker/.env"
json > "$TMP/default.json"
check "default: community sharing stays off, host entry as before" \
    'python3 -I "$TMP/assert.py" "$TMP/default.json" host.docker.internal ENABLE_COMMUNITY_SHARING=false < "$TMP/default.json"'

# ── Opt-in ───────────────────────────────────────────────────────────────────
# The commented block of .env.example, uncommented, with a fake client. This ties
# the documented key names to the ones compose reads.
sed -n 's/^# \(WEBUI_OIDC_[A-Z_]*=.*\)$/\1/p' "$REPO/docker/.env.example" |
    sed -e 's/^WEBUI_OIDC_CLIENT_ID=.*/WEBUI_OIDC_CLIENT_ID=fake-client-id/' \
        -e 's/^WEBUI_OIDC_CLIENT_SECRET=.*/WEBUI_OIDC_CLIENT_SECRET=fake-client-secret/' > "$TMP/sso.env"
check ".env.example documents all nine keys" '[ "$(grep -c "^WEBUI_OIDC_" "$TMP/sso.env")" = 9 ]'
all=(
    OAUTH_CLIENT_ID=fake-client-id
    OAUTH_CLIENT_SECRET=fake-client-secret
    OPENID_PROVIDER_URL=https://auth.ai.local/application/o/open-webui/.well-known/openid-configuration
    OPENID_REDIRECT_URI=https://webui.ai.local/oauth/oidc/login/callback
    OAUTH_PROVIDER_NAME=Authentik
    OAUTH_MERGE_ACCOUNTS_BY_EMAIL=true
    ENABLE_OAUTH_SIGNUP=false
    SSL_CERT_FILE=/app/backend/data/oidc-ca-bundle.pem
)
cat "$TMP/base.env" "$TMP/sso.env" > "$TMP/optin.env"
cp "$TMP/optin.env" "$TMP/new/docker/.env"
out="$(json)"
check "all keys: the eight settings and the hostname" \
    'python3 -I "$TMP/assert.py" "$TMP/default.json" auth.ai.local "${all[@]}" <<<"$out"'

# The way loadout-manager runs compose: a --project-directory it cannot see and an
# explicit --env-file. A UI-triggered recreate must keep the same settings.
out="$(env -i PATH="$PATH" HOME="$TMP" "${COMPOSE[@]}" --project-directory "$TMP/not-here/docker" \
    --env-file "$TMP/optin.env" -f "$TMP/new/docker/compose.webui.yml" config --format json 2>/dev/null)"
# build contexts and bind mounts move with the project directory; the settings must not
out="$(sed "s#$TMP/not-here/#$TMP/new/#g" <<<"$out")"
check "all keys, as loadout-manager runs it: same settings" \
    'python3 -I "$TMP/assert.py" "$TMP/default.json" auth.ai.local "${all[@]}" <<<"$out"'

# ── Only some keys set ───────────────────────────────────────────────────────
# partial LABEL HOST "KEY=value ..." [NAME=VALUE...]
partial() {
    local label=$1 host=$2 keys=$3; shift 3
    local want=("$@")           # inside check, "$@" is check's own
    # shellcheck disable=SC2086  # one .env line per word of keys
    { cat "$TMP/base.env"; printf '%s\n' $keys; } > "$TMP/new/docker/.env"
    out="$(json)"
    check "$label" 'python3 -I "$TMP/assert.py" "$TMP/default.json" "$host" "${want[@]}" <<<"$out"'
}
# each key of the block on its own, and all of them but that one
while IFS= read -r line; do
    key=${line%%=*}
    { cat "$TMP/base.env"; grep -v "^$key=" "$TMP/sso.env"; } > "$TMP/new/docker/.env"
    check "all keys but $key: the file loads" 'compose new config -q >/dev/null 2>&1'
    { cat "$TMP/base.env"; printf '%s\n' "$line"; } > "$TMP/new/docker/.env"
    check "only $key: the file loads" 'compose new config -q >/dev/null 2>&1'
done < "$TMP/sso.env"
partial "client id alone: nothing else switched" host.docker.internal \
    "WEBUI_OIDC_CLIENT_ID=fake-client-id" OAUTH_CLIENT_ID=fake-client-id
partial "first and last setting only" host.docker.internal \
    "WEBUI_OIDC_CLIENT_ID=fake-client-id WEBUI_OIDC_CA_BUNDLE=/fake/bundle.pem" \
    OAUTH_CLIENT_ID=fake-client-id SSL_CERT_FILE=/fake/bundle.pem
partial "hostname alone: only extra_hosts" auth.ai.local "WEBUI_OIDC_HOST=auth.ai.local"

# A provider name with spaces arrives as one value.
{ cat "$TMP/base.env"; printf 'WEBUI_OIDC_PROVIDER_NAME="Kovati single sign-on"\n'; } > "$TMP/new/docker/.env"
out="$(json)"
check "a quoted name with spaces stays whole" \
    'python3 -I "$TMP/assert.py" "$TMP/default.json" host.docker.internal "OAUTH_PROVIDER_NAME=Kovati single sign-on" <<<"$out"'

echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
