#!/usr/bin/env bash
# Open WebUI single sign-on through Authentik (#452) is opt-in: what
# docker/compose.webui.yml renders with and without the WEBUI_OIDC_* keys.
# Runs the real `docker compose config` (read-only, no daemon, no containers) on
# scratch copies with fake values; the real docker/.env is never read.
#
# "Unchanged" is checked against the same file with the OIDC additions taken out:
# equal rendered config and equal config hash, so compose does not even recreate
# the container.
#
# Usage: bash scripts/tests/test-webui-oidc.sh   (exit 0 = all passed)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
PASS=0; FAIL=0
check() { if eval "$2"; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "FAIL: $1"; fi; }

docker compose version >/dev/null 2>&1 || { echo "needs docker compose"; exit 1; }

mkdir -p "$TMP/with/docker" "$TMP/without/docker"
cp "$REPO/docker/compose.webui.yml" "$TMP/with/docker/"
# The file as it was before SSO: no conditional entry, the plain extra_hosts line.
# shellcheck disable=SC2016  # ${...} is compose syntax, matched literally
sed -e '/^ *- "\${WEBUI_OIDC_[A-Z_]*:+/d' \
    -e 's/\${WEBUI_OIDC_HOST:-host\.docker\.internal}/host.docker.internal/' \
    "$REPO/docker/compose.webui.yml" > "$TMP/without/docker/compose.webui.yml"
check "the stripped copy has no OIDC reference left" \
    '! grep -v "^ *#" "$TMP/without/docker/compose.webui.yml" | grep -q WEBUI_OIDC_'

# compose NAME ARGS...: an empty environment, so nothing exported here leaks in.
compose() {
    local dir="$TMP/$1/docker"; shift
    env -i PATH="$PATH" HOME="$TMP" docker compose -f "$dir/compose.webui.yml" "$@"
}
both_env() { cp "$1" "$TMP/with/docker/.env"; cp "$1" "$TMP/without/docker/.env"; }
# rendered NAME: the config with the scratch directory's own name taken out
rendered() { compose "$1" config 2>&1 | sed "s#$TMP/$1/#REPO/#g"; }
same_as_before() {
    local a b
    a="$(rendered with)"; b="$(rendered without)"
    check "$1: rendered config is unchanged" '[ -n "$a" ] && [ "$a" = "$b" ]'
    a="$(compose with config --hash open-webui)"; b="$(compose without config --hash open-webui)"
    check "$1: config hash of open-webui is unchanged" '[ -n "$a" ] && [ "$a" = "$b" ]'
}

# ── Off by default ───────────────────────────────────────────────────────────
printf 'WEBUI_SECRET_KEY=fake-webui-key\nMCP_AUTH_TOKEN=fake-mcp\n' > "$TMP/base.env"
both_env "$TMP/base.env"
same_as_before "no SSO key"
check "no SSO key: no OAuth setting rendered" \
    '! rendered with | grep -qE "OAUTH|OPENID|SSL_CERT"'

# docker/.env.example as shipped, with the secrets left empty
both_env "$REPO/docker/.env.example"
same_as_before ".env.example as shipped"

# keys that are present but empty
{ cat "$TMP/base.env"; printf 'WEBUI_OIDC_%s=\n' CLIENT_ID CLIENT_SECRET PROVIDER_URL \
    REDIRECT_URI PROVIDER_NAME ENABLE_SIGNUP MERGE_ACCOUNTS_BY_EMAIL CA_BUNDLE HOST; } > "$TMP/empty.env"
both_env "$TMP/empty.env"
same_as_before "empty SSO keys"

# ── Opt-in ───────────────────────────────────────────────────────────────────
# The commented block of .env.example, uncommented, with a fake client. This ties
# the documented key names to the ones compose reads.
{
    cat "$TMP/base.env"
    sed -n 's/^# \(WEBUI_OIDC_[A-Z_]*=.*\)$/\1/p' "$REPO/docker/.env.example" |
        sed -e 's/^WEBUI_OIDC_CLIENT_ID=.*/WEBUI_OIDC_CLIENT_ID=fake-client-id/' \
            -e 's/^WEBUI_OIDC_CLIENT_SECRET=.*/WEBUI_OIDC_CLIENT_SECRET=fake-client-secret/'
} > "$TMP/optin.env"
check ".env.example documents all nine keys" \
    '[ "$(grep -c "^WEBUI_OIDC_" "$TMP/optin.env")" = 9 ]'
cp "$TMP/optin.env" "$TMP/with/docker/.env"

# assert.py: the open-webui environment and extra_hosts of an opt-in render (JSON on stdin)
cat > "$TMP/assert.py" <<'PY'
import json, sys
svc = json.load(sys.stdin)["services"]["open-webui"]
env = svc["environment"]
want = {
    "OAUTH_CLIENT_ID": "fake-client-id",
    "OAUTH_CLIENT_SECRET": "fake-client-secret",
    "OPENID_PROVIDER_URL": "https://auth.ai.local/application/o/open-webui/.well-known/openid-configuration",
    "OPENID_REDIRECT_URI": "https://webui.ai.local/oauth/oidc/login/callback",
    "OAUTH_PROVIDER_NAME": "Authentik",
    "OAUTH_MERGE_ACCOUNTS_BY_EMAIL": "true",
    "ENABLE_OAUTH_SIGNUP": "false",
    "SSL_CERT_FILE": "/app/backend/data/oidc-ca-bundle.pem",
    # the password login and its settings are as before
    "ENABLE_SIGNUP": "false",
    "DEFAULT_USER_ROLE": "user",
    "ENABLE_COMMUNITY_SHARING": "false",
}
bad = [k for k, v in want.items() if env.get(k) != v]
bad += [k for k in env if k in ("ENABLE_LOGIN_FORM", "WEBUI_AUTH") or k.startswith(("WEBUI_AUTH_TRUSTED", "WEBUI_OIDC"))]
hosts = sorted(str(h).replace(":", "=") for h in svc["extra_hosts"])
if hosts != ["auth.ai.local=host-gateway"]:
    bad.append("extra_hosts=%s" % hosts)
if bad:
    sys.exit("wrong or unexpected: %s" % bad)   # names only
PY
json="$(compose with config --format json 2>/dev/null)"
check "opt-in: OAuth environment and extra_hosts" 'python3 -I "$TMP/assert.py" <<<"$json"'

# The way loadout-manager runs compose: a --project-directory it cannot see and an
# explicit --env-file. A UI-triggered recreate must keep the same settings.
json="$(env -i PATH="$PATH" HOME="$TMP" docker compose --project-directory "$TMP/not-here/docker" \
    --env-file "$TMP/optin.env" -f "$TMP/with/docker/compose.webui.yml" config --format json 2>/dev/null)"
check "opt-in, as loadout-manager runs it: same settings" 'python3 -I "$TMP/assert.py" <<<"$json"'

# Only the client set: the other settings stay at Open WebUI's own defaults (no
# sign-up, no merge), and the hostname and trust store are not touched.
{ cat "$TMP/base.env"; printf 'WEBUI_OIDC_CLIENT_ID=fake-client-id\n'; } > "$TMP/with/docker/.env"
out="$(rendered with)"
check "client id alone: passed"                 'grep -q "OAUTH_CLIENT_ID: fake-client-id" <<<"$out"'
check "client id alone: nothing else switched"  '! grep -qE "OPENID_|ENABLE_OAUTH_SIGNUP|OAUTH_MERGE|SSL_CERT" <<<"$out"'
check "client id alone: host entry unchanged"   'grep -q "host.docker.internal=host-gateway" <<<"$out"'

# A provider name with spaces arrives as one value.
{ cat "$TMP/base.env"; printf 'WEBUI_OIDC_PROVIDER_NAME="Kovati single sign-on"\n'; } > "$TMP/with/docker/.env"
check "a quoted name with spaces stays whole" \
    'rendered with | grep -q "OAUTH_PROVIDER_NAME: Kovati single sign-on\$"'

echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
