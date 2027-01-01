#!/usr/bin/env bash
# scripts/setup-sso.sh against a real Authentik from docker/compose.auth.yml (#1150).
# For CI (.github/workflows/authentik-sso.yml): it starts containers and writes
# docker/.env and /data/authentik, so it refuses a machine that has any of them.
# Caddy and Open WebUI are stand-ins that hold the files the script reads and writes.
# Not covered: a sign-in in a browser, and the apps themselves.
#
# Usage: SSO_LIVE_TEST=1 bash scripts/tests/authentik-sso-live.sh   (exit 0 = all passed)
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

die() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok - $*"; }

[[ "${SSO_LIVE_TEST:-}" == 1 ]] \
    || die "this starts containers and writes docker/.env: for a throwaway CI machine only (SSO_LIVE_TEST=1)"
containers="$(docker ps -a --format '{{.Names}}')" || die "docker does not answer"
if [[ -e docker/.env || -e /data/authentik ]] \
        || grep -Eqx 'caddy|open-webui|authentik(-.*)?' <<<"$containers"; then
    die "this machine has docker/.env, /data/authentik or one of the containers: nothing touched"
fi

APPS=(grafana langfuse open-webui)
declare -A PREFIX=([grafana]=GRAFANA_OIDC [langfuse]=LANGFUSE_OIDC [open-webui]=WEBUI_OIDC)
declare -A REDIRECT=(
    [grafana]=https://ai.local/grafana/login/generic_oauth
    [langfuse]=https://langfuse.ai.local/api/auth/callback/custom
    [open-webui]=https://webui.ai.local/oauth/oidc/login/callback)
# What Caddy sends Authentik for https://auth.ai.local.
AS_CADDY=(-H 'Host: auth.ai.local' -H 'X-Forwarded-Proto: https')
URL=http://localhost:9080/application/o

env_value() { sed -n "s/^$1=//p" docker/.env | tail -n 1; }

# ak_python: run the Python on stdin in the worker; only its "check:" lines come out.
ak_python() {
    local out
    out="$(docker exec -i authentik-worker \
        ak shell -c 'import sys; exec(sys.stdin.read(), {"__name__": "__main__"})' 2>&1)" \
        || { tail -n 30 <<<"$out" >&2; return 1; }
    sed -n 's/^check: //p' <<<"$out"
}

# ── Authentik ────────────────────────────────────────────────────────────────
printf 'AUTHENTIK_PG_PASSWORD=%s\nAUTHENTIK_REDIS_PASSWORD=%s\nAUTHENTIK_SECRET_KEY=%s\n' \
    "$(openssl rand -hex 24)" "$(openssl rand -hex 24)" "$(openssl rand -hex 32)" > docker/.env
sudo mkdir -p /data/authentik/{postgres,redis,media,custom-templates}
sudo chown 1000:1000 /data/authentik/media /data/authentik/custom-templates
docker compose -f docker/compose.auth.yml up -d

stand_in=docker.io/library/redis:7.4.12-alpine
docker run -d --name caddy "$stand_in" sleep 3600 >/dev/null
docker run -d --name open-webui "$stand_in" sleep 3600 >/dev/null
tmp="$(mktemp -d)"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=SSO test root" \
    -keyout "$tmp/root.key" -out "$tmp/root.crt" 2>/dev/null
docker exec caddy mkdir -p /data/caddy/pki/authorities/local
docker cp "$tmp/root.crt" caddy:/data/caddy/pki/authorities/local/root.crt
docker exec open-webui mkdir -p /app/backend/data

# The worker applies Authentik's default flows, scopes and certificate after the start.
echo "waiting for Authentik and its defaults..."
ready=""
for (( i = 0; i < 90; i++ )); do
    if [[ "$(docker inspect -f '{{.State.Health.Status}}' authentik)" == healthy ]]; then
        ready="$(ak_python 2>/dev/null <<'PY' || true
from authentik.crypto.models import CertificateKeyPair
from authentik.flows.models import Flow
from authentik.providers.oauth2.models import ScopeMapping
flows = ["default-provider-authorization-implicit-consent", "default-provider-invalidation-flow"]
scopes = [f"goauthentik.io/providers/oauth2/scope-{s}" for s in ("openid", "email", "profile")]
if (Flow.objects.filter(slug__in=flows).count() == 2
        and CertificateKeyPair.objects.filter(name="authentik Self-signed Certificate").exists()
        and ScopeMapping.objects.filter(managed__in=scopes).count() == 3):
    print("check: ready")
PY
)"
        [[ "$ready" != ready ]] || break
    fi
    sleep 10
done
[[ "$ready" == ready ]] || die "Authentik or its defaults did not come up"
ok "Authentik is up"

# An application that is there before, without a provider (the dashboard tiles, #1149).
application() {
    ak_python <<'PY'
from authentik.core.models import Application
app, _ = Application.objects.get_or_create(
    slug="grafana", defaults={"name": "Dashboards", "meta_launch_url": "https://ai.local/grafana/"})
print("check:", app.name, app.meta_launch_url, sep="|")
PY
}
before="$(application)"
[[ -n "$before" ]] || die "could not make the application"

# ── The first run ────────────────────────────────────────────────────────────
run() {
    local key secret
    out="$(bash scripts/setup-sso.sh "$@" 2>&1)" || { echo "$out"; die "setup-sso.sh $* failed"; }
    echo "$out"
    for key in "${PREFIX[@]}"; do
        secret="$(env_value "${key}_CLIENT_SECRET")"
        [[ -z "$secret" ]] || ! grep -qF "$secret" <<<"$out" || die "a client secret is in the output"
    done
}
run "${APPS[@]}"
for app in "${APPS[@]}"; do
    grep -q "^sso: $app: provider created" <<<"$out" || die "no provider made for $app"
done

providers() {
    ak_python <<'PY'
from authentik.providers.oauth2.models import OAuth2Provider
for slug in ("grafana", "langfuse", "open-webui"):
    p = OAuth2Provider.objects.get(application__slug=slug)
    uris = ",".join(f"{u.matching_mode.value}={u.url}" for u in p.redirect_uris)
    print("check:", slug, p.client_type, p.client_id, uris)
PY
}
expected=""
for app in "${APPS[@]}"; do
    expected+="$app confidential $(env_value "${PREFIX[$app]}_CLIENT_ID") strict=${REDIRECT[$app]}"$'\n'
done
got="$(providers)"
[[ "$got" == "${expected%$'\n'}" ]] || die "providers: got '$got'"
ok "each application has its provider: client ID as in docker/.env, one strict redirect URI"
[[ "$(application)" == "$before" ]] || die "the application that was there was changed"
ok "the application that was there keeps its name and launch URL"

for app in "${APPS[@]}"; do
    curl -fsS "${AS_CADDY[@]}" "$URL/$app/.well-known/openid-configuration" | python3 -c '
import json, sys
doc, root = json.load(sys.stdin), "https://auth.ai.local/application/o/"
want = {"issuer": root + sys.argv[1] + "/", "authorization_endpoint": root + "authorize/",
        "token_endpoint": root + "token/", "userinfo_endpoint": root + "userinfo/"}
wrong = {k: doc.get(k) for k, v in want.items() if doc.get(k) != v}
if not {"openid", "email", "profile"} <= set(doc.get("scopes_supported", [])):
    wrong["scopes_supported"] = doc.get("scopes_supported")
if "RS256" not in doc.get("id_token_signing_alg_values_supported", []):
    wrong["signing"] = doc.get("id_token_signing_alg_values_supported")
sys.exit(f"discovery: {wrong}" if wrong else 0)
' "$app" || die "the discovery document of $app"
    ok "discovery of $app: the addresses the app is given"
done

# ── The client secrets ───────────────────────────────────────────────────────
# token_status ID SECRET: the HTTP status of a token request (on stdin, not in argv).
token_status() {
    printf 'grant_type=client_credentials&scope=openid&client_id=%s&client_secret=%s' "$1" "$2" \
        | curl -sS -o /dev/null -w '%{http_code}' "${AS_CADDY[@]}" --data @- "$URL/token/"
}
works() { token_status "$(env_value "${PREFIX[$1]}_CLIENT_ID")" "$2"; }

for app in "${APPS[@]}"; do
    [[ "$(works "$app" "$(env_value "${PREFIX[$app]}_CLIENT_SECRET")")" == 200 ]] \
        || die "Authentik refuses the client secret of $app"
done
ok "Authentik accepts the client secrets in docker/.env"

run "${APPS[@]}"
for app in "${APPS[@]}"; do
    grep -qx "sso: $app: unchanged" <<<"$out" || die "the second run changed $app"
done
[[ "$(providers)" == "$got" ]] || die "the second run changed a provider"
ok "a second run changes nothing"

old="$(env_value GRAFANA_OIDC_CLIENT_SECRET)"
run --rotate grafana
new="$(env_value GRAFANA_OIDC_CLIENT_SECRET)"
[[ -n "$new" && "$new" != "$old" ]] || die "docker/.env has the old secret"
grep -qx "sso: grafana: provider updated (client_secret)" <<<"$out" || die "Authentik was not given the new secret"
[[ "$(works grafana "$new")" == 200 ]] || die "the new secret is refused"
[[ "$(works grafana "$old")" != 200 ]] || die "the old secret still works"
ok "rotating replaces the secret in docker/.env and in Authentik"
