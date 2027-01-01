#!/usr/bin/env bash
# Grafana and Langfuse single sign-on through Authentik (#1150) is opt-in: what
# compose.monitoring.yml and compose.storage.yml render without and with the keys.
# Runs the real `docker compose config` (read-only, no daemon, no containers) on
# scratch copies with fake values; the real docker/.env is never read.
#
# Off is checked against origin/main's files for as long as they have no SSO lines:
# nothing else changes but empty settings (which both apps read as unset), the
# certificate mount and the auth.ai.local name. BASE_REF names another baseline.
# COMPOSE_BIN runs the suite with another compose binary.
#
# Usage: bash scripts/tests/test-sso-compose.sh   (exit 0 = all passed)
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
compare_base=1
for file in monitoring storage; do
    cp "$REPO/docker/compose.$file.yml" "$TMP/new/docker/"
    if ! git -C "$REPO" show "$BASE_REF:docker/compose.$file.yml" > "$TMP/base/docker/compose.$file.yml"; then
        echo "FAIL: cannot read compose.$file.yml of $BASE_REF (git fetch origin main)"
        exit 1
    fi
    if grep -q _OIDC_ < <(grep -v '^ *#' "$TMP/base/docker/compose.$file.yml"); then
        compare_base=""
        echo "note: $BASE_REF already has the SSO lines; not comparing the default render with it"
    fi
done

# render DIR FILE ENVFILE: the config as JSON, with the scratch directory's name removed.
# An empty environment, so that nothing exported here leaks in.
render() {
    cp "$3" "$TMP/$1/docker/.env"
    env -i PATH="$PATH" HOME="$TMP" "${COMPOSE[@]}" -f "$TMP/$1/docker/compose.$2.yml" config --format json \
        2>/dev/null | sed "s#$TMP/$1/#REPO/#g"
}

cat > "$TMP/assert.py" <<'PY'
import json, sys

OWN = ("GF_AUTH_GENERIC_OAUTH_", "GF_AUTH_OAUTH_", "AUTH_CUSTOM_", "NODE_EXTRA_CA_CERTS")

def load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)["services"]

def own(svc):
    return {k: v for k, v in svc["environment"].items() if k.startswith(OWN)}

def hosts(svc):
    found = svc.get("extra_hosts") or []
    if isinstance(found, dict):                      # older compose renders a mapping
        found = ["%s=%s" % kv for kv in found.items()]
    return sorted(str(h).replace(":", "=", 1) for h in found)

def mounts(svc):
    return {(v["source"], v["target"], bool(v.get("read_only"))) for v in svc.get("volumes", [])}

mode, path, name = sys.argv[1:4]
new = load(path)
svc = new[name]
bad = []
if hosts(svc) != ["auth.ai.local=host-gateway"]:
    bad.append("extra_hosts %s" % hosts(svc))
if ("REPO/configs/sso-ca", "/etc/sso-ca", True) not in mounts(svc):
    bad.append("no read-only certificate mount")
if mode == "off":
    bad += ["%s is not empty" % k for k, v in own(svc).items() if v != ""]
    if not own(svc):
        bad.append("no SSO settings at all")
elif mode == "base":
    base = load(sys.argv[4])
    old = base[name]
    added = {k: v for k, v in svc["environment"].items() if k not in old["environment"]}
    if {k: v for k, v in svc["environment"].items() if k in old["environment"]} != old["environment"]:
        bad.append("an existing variable changed")
    bad += ["added %s with a value" % k for k, v in added.items() if v != ""]
    if mounts(svc) - mounts(old) != {("REPO/configs/sso-ca", "/etc/sso-ca", True)}:
        bad.append("volumes")
    skip = ("environment", "volumes", "extra_hosts")
    if {k: v for k, v in svc.items() if k not in skip} != {k: v for k, v in old.items() if k not in skip}:
        bad.append("something else in %s changed" % name)
    bad += ["service %s changed" % s for s in set(base) | set(new) if s != name and base.get(s) != new.get(s)]
else:
    want = dict(a.split("=", 1) for a in sys.argv[4:])
    got = own(svc)
    bad += ["%s=%r" % (k, got.get(k)) for k in sorted(set(want) | set(got)) if got.get(k) != want.get(k)]
if bad:
    sys.exit("    %s" % bad)
PY
expect() { python3 -I "$TMP/assert.py" "$@"; }

ADMIN="me@example.org"
for pair in monitoring:grafana storage:langfuse; do
    file=${pair%:*} svc=${pair#*:}
    : > "$TMP/none.env"
    sed -n 's/^\([A-Z_]*_OIDC_[A-Z_]*\)=.*/\1=/p; s/^# \(GRAFANA_OIDC_[A-Z_]*\|LANGFUSE_OIDC_[A-Z_]*\)=.*/\1=/p' \
        "$REPO/docker/.env.example" > "$TMP/empty.env"
    for env in none "$REPO/docker/.env.example" empty; do
        [[ -f "$env" ]] || env="$TMP/$env.env"
        render new "$file" "$env" > "$TMP/new.json"
        check "$svc, $(basename "$env"): loads, every SSO setting empty" 'expect off "$TMP/new.json" "$svc"'
        if [[ -n "$compare_base" ]]; then
            render base "$file" "$env" > "$TMP/base.json"
            check "$svc, $(basename "$env"): only empty settings, mount and name differ from $BASE_REF" \
                'expect base "$TMP/new.json" "$svc" "$TMP/base.json"'
        fi
    done
done

# ── On ───────────────────────────────────────────────────────────────────────
# The commented block of .env.example, uncommented, with fake values. This ties the
# documented key names to the ones compose reads.
sed -n 's/^# \(GRAFANA_OIDC_[A-Z_]*=.*\|LANGFUSE_OIDC_[A-Z_]*=.*\)$/\1/p' "$REPO/docker/.env.example" |
    sed -e 's/_CLIENT_ID=$/_CLIENT_ID=fake-id/' -e 's/_CLIENT_SECRET=$/_CLIENT_SECRET=fake-secret/' \
        -e "s/^GRAFANA_OIDC_ADMIN_EMAIL=$/GRAFANA_OIDC_ADMIN_EMAIL=$ADMIN/" > "$TMP/on.env"
check ".env.example documents the seven keys" '[ "$(grep -c _OIDC_ "$TMP/on.env")" = 7 ]'
grep -v -e EMAIL -e LINKING "$TMP/on.env" > "$TMP/client.env"

# The address is compared without regard to case, as a JSON literal; a user without an
# address is compared as '' (lower() fails on nothing).
same() { printf "lower(email || '') == lower(\140\"%s\"\140)" "$1"; }
role() { echo "($(same "$1") || contains(groups[*], 'authentik Admins') || contains(groups[*], 'Administrator')) && 'Admin' || 'Viewer'"; }
login() { echo "$(same "$1") && 'admin' || preferred_username"; }
auth=https://auth.ai.local/application/o
grafana() { # ADMIN_EMAIL LOOKUP
    printf '%s\n' GF_AUTH_GENERIC_OAUTH_ENABLED=true GF_AUTH_GENERIC_OAUTH_NAME=Authentik \
        GF_AUTH_GENERIC_OAUTH_CLIENT_ID=fake-id GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET=fake-secret \
        "GF_AUTH_GENERIC_OAUTH_SCOPES=openid profile email" "GF_AUTH_GENERIC_OAUTH_AUTH_URL=$auth/authorize/" \
        "GF_AUTH_GENERIC_OAUTH_TOKEN_URL=$auth/token/" "GF_AUTH_GENERIC_OAUTH_API_URL=$auth/userinfo/" \
        GF_AUTH_GENERIC_OAUTH_TLS_CLIENT_CA=/etc/sso-ca/caddy-root.crt \
        "GF_AUTH_GENERIC_OAUTH_ROLE_ATTRIBUTE_PATH=$(role "$1")" \
        "GF_AUTH_GENERIC_OAUTH_LOGIN_ATTRIBUTE_PATH=$(login "$1")" \
        "GF_AUTH_OAUTH_ALLOW_INSECURE_EMAIL_LOOKUP=$2"
}
langfuse() { # LINKING
    printf '%s\n' AUTH_CUSTOM_CLIENT_ID=fake-id AUTH_CUSTOM_CLIENT_SECRET=fake-secret \
        "AUTH_CUSTOM_ISSUER=$auth/langfuse" AUTH_CUSTOM_NAME=Authentik \
        "AUTH_CUSTOM_ALLOW_ACCOUNT_LINKING=$1" NODE_EXTRA_CA_CERTS=/etc/sso-ca/caddy-root.crt
}
on() { # LABEL ENVFILE FILE SERVICE EXPECTED-FUNCTION ARGS...
    local label=$1 env=$2 file=$3 svc=$4; shift 4
    local want; mapfile -t want < <("$@")
    render new "$file" "$env" > "$TMP/new.json"
    check "$label" 'expect on "$TMP/new.json" "$svc" "${want[@]}"'
}
on "grafana, all keys" "$TMP/on.env" monitoring grafana grafana "$ADMIN" true
# An Authentik user can have no email address. With `email == ''` that user would be
# Admin and be named `admin` on every install that has not set the address.
on "grafana, client only: no email lookup, nobody matches the unset address" "$TMP/client.env" \
    monitoring grafana grafana "no address set" ""
sed "s/^GRAFANA_OIDC_ADMIN_EMAIL=.*/GRAFANA_OIDC_ADMIN_EMAIL=O'Brien@Example.org/" "$TMP/on.env" > "$TMP/apostrophe.env"
on "grafana, an address with an apostrophe" "$TMP/apostrophe.env" monitoring grafana grafana "O'Brien@Example.org" true
on "langfuse, all keys" "$TMP/on.env" storage langfuse langfuse true
on "langfuse, client only: no account linking" "$TMP/client.env" storage langfuse langfuse ""

# The way loadout-manager runs compose: a --project-directory it cannot see and an
# explicit --env-file. A recreate from the UI must keep the same settings.
env -i PATH="$PATH" HOME="$TMP" "${COMPOSE[@]}" --project-directory "$TMP/not-here/docker" \
    --env-file "$TMP/on.env" -f "$TMP/new/docker/compose.monitoring.yml" config --format json 2>/dev/null \
    | sed "s#$TMP/not-here/#REPO/#g" > "$TMP/new.json"
mapfile -t want < <(grafana "$ADMIN" true)
check "grafana, as loadout-manager runs compose" 'expect on "$TMP/new.json" grafana "${want[@]}"'

echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
