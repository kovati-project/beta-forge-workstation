#!/usr/bin/env bash
# scripts/setup-sso.sh (#1150) and the init-secrets.sh modes it uses, on a copy in a
# temp directory with a fake docker/.env and a docker stub. Nothing real is touched.
# What Authentik does with the values is not tested here: scripts/tests/authentik-sso-live.sh.
#
# Usage: bash scripts/tests/test-setup-sso.sh   (exit 0 = all passed)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP="$(mktemp -d)" || exit 1
trap 'rm -rf "$TMP"' EXIT
PASS=0; FAIL=0
check() { if eval "$2"; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "FAIL: $1"; fi; }

TREE="$TMP/tree" BIN="$TMP/bin" ST="$TMP/stub"
ENV_FILE="$TREE/docker/.env"
mkdir -p "$TREE/scripts/lib" "$TREE/docker" "$TREE/configs/sso-ca" "$BIN" "$ST"
for f in "$REPO"/scripts/setup-sso.sh "$REPO"/scripts/init-secrets.sh "$REPO"/scripts/lib/*.sh \
        "$REPO"/scripts/lib/authentik_sso.py; do
    # host paths under /data only, not /app/backend/data/ inside Open WebUI
    sed -E "s#(^|[^A-Za-z0-9_./}-])/data/#\1$TMP/data/#g" "$f" > "$TREE/${f#"$REPO"/}"
done

cat > "$BIN/docker" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$ST/calls"
cert() { printf -- '-----BEGIN CERTIFICATE-----\n%s\n-----END CERTIFICATE-----\n' "$1"; }
case "$1" in
    inspect) [[ " ${DOWN:-} " == *" ${*: -1} "* ]] && echo false || echo true ;;
    cp) cp "$2" "$ST/webui-bundle" ;;
    exec)
        case "$*" in
            "exec caddy cat "*) [[ -z "${NO_CERT:-}" ]] || exit 1; cert fake-caddy-root ;;
            "exec open-webui cat "*) cert fake-public-ca ;;
            *" ak shell "*)
                : > "$ST/ak-env"
                shift
                while (( $# )); do
                    [[ "$1" != -e ]] || { printf '%s=%s\n' "$2" "${!2}" >> "$ST/ak-env"; shift; }
                    shift
                done
                cat > "$ST/ak-stdin"
                case "${AK:-ok}" in
                    ok) echo '{"event": "noise", "level": "info"}'; echo "sso: fake: provider created" ;;
                    fail) grep _SECRET= "$ST/ak-env"; echo "Traceback: boom"; exit 1 ;;
                    silent) echo '{"event": "noise"}' ;;
                esac ;;
            *) exit 97 ;;
        esac ;;
    *) exit 97 ;;
esac
STUB
chmod +x "$BIN/docker"

fresh() { # [EXTRA LINE...]
    rm -f "$ENV_FILE" "$TREE/configs/sso-ca/caddy-root.crt" "${ST:?}"/*
    ( umask 077; printf '%s\n' '# a comment' 'WEBUI_SECRET_KEY=fake-webui' "$@" > "$ENV_FILE" )
    cp "$ENV_FILE" "$TMP/env.before"
}
# run ARGS...: sets RC and OUT (stdout and stderr)
run() {
    OUT="$(env -i PATH="$BIN:/usr/bin:/bin" HOME="$TMP" ST="$ST" AK="${AK:-}" DOWN="${DOWN:-}" \
        NO_CERT="${NO_CERT:-}" bash "$TREE/scripts/setup-sso.sh" "$@" 2>&1 </dev/null)"
    RC=$?
}
value() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1; }
given() { sed -n "s/^$1=//p" "$ST/ak-env"; }
unchanged() { cmp -s "$ENV_FILE" "$TMP/env.before"; }
# no value of a *_SECRET key of docker/.env in TEXT or on a docker command line
no_secret() {
    local secret
    while IFS= read -r secret; do
        [[ -z "$secret" ]] || { [[ "$1" != *"$secret"* ]] && ! grep -qF -- "$secret" "$ST/calls"; } || return 1
    done < <(sed -n 's/^[A-Z_]*_CLIENT_SECRET=//p' "$ENV_FILE" | tr -d "'")
}
# what the apps themselves use
grafana_root="$(sed -n 's/^ *- GF_SERVER_ROOT_URL=//p' "$REPO/docker/compose.monitoring.yml")"
langfuse_url="$(sed -n 's/^ *- NEXTAUTH_URL=${LANGFUSE_URL:-\(.*\)}$/\1/p' "$REPO/docker/compose.storage.yml")"

# ── Grafana and Langfuse on a docker/.env that has nothing of theirs ─────────
fresh
inode="$(stat -c %i "$ENV_FILE")"
run grafana langfuse
check "first run succeeds" '[ "$RC" = 0 ]'
check "reports what Authentik did, without its log lines" \
    'grep -q "^sso: fake: provider created$" <<<"$OUT" && ! grep -q noise <<<"$OUT"'
check "client IDs and secrets are random hex" '
    [[ "$(value GRAFANA_OIDC_CLIENT_ID)" =~ ^[0-9a-f]{40}$ && "$(value GRAFANA_OIDC_CLIENT_SECRET)" =~ ^[0-9a-f]{64}$ &&
       "$(value LANGFUSE_OIDC_CLIENT_ID)" =~ ^[0-9a-f]{40}$ && "$(value LANGFUSE_OIDC_CLIENT_SECRET)" =~ ^[0-9a-f]{64}$ &&
       "$(value GRAFANA_OIDC_CLIENT_SECRET)" != "$(value LANGFUSE_OIDC_CLIENT_SECRET)" ]]'
check "no account setting is added, and nothing of Open WebUI" \
    '! grep -qE "EMAIL|LINKING|WEBUI_OIDC" "$ENV_FILE"'
check "the earlier lines, the file and its mode stay" \
    'cmp -s <(head -n 2 "$ENV_FILE") "$TMP/env.before" && [ "$(stat -c "%i %a" "$ENV_FILE")" = "$inode 600" ]'
check "no secret is printed or on a command line" 'no_secret "$OUT"'
check "Authentik gets the apps and the values of docker/.env" '
    [ "$(given SSO_APPS)" = "grafana langfuse" ] &&
    [ "$(given SSO_GRAFANA_CLIENT_ID)" = "$(value GRAFANA_OIDC_CLIENT_ID)" ] &&
    [ "$(given SSO_GRAFANA_CLIENT_SECRET)" = "$(value GRAFANA_OIDC_CLIENT_SECRET)" ] &&
    [ "$(given SSO_LANGFUSE_CLIENT_SECRET)" = "$(value LANGFUSE_OIDC_CLIENT_SECRET)" ]'
check "redirect URIs are the ones the apps send" '
    [ -n "$grafana_root" ] && [ -n "$langfuse_url" ] &&
    [ "$(given SSO_GRAFANA_REDIRECT_URI)" = "${grafana_root}login/generic_oauth" ] &&
    [ "$(given SSO_LANGFUSE_REDIRECT_URI)" = "$langfuse_url/api/auth/callback/custom" ]'
check "the provider code is what Authentik runs" 'cmp -s "$ST/ak-stdin" "$TREE/scripts/lib/authentik_sso.py"'
check "the certificate is there, readable by the app users" \
    'grep -q fake-caddy-root "$TREE/configs/sso-ca/caddy-root.crt" && [ "$(stat -c %a "$TREE/configs/sso-ca/caddy-root.crt")" = 644 ]'
check "prints how to apply both" \
    'grep -q "compose.monitoring.yml up -d --no-deps grafana" <<<"$OUT" && grep -q "compose.storage.yml up -d --no-deps langfuse" <<<"$OUT"'
check "warns that the Grafana admin address is not set" 'grep -q "GRAFANA_OIDC_ADMIN_EMAIL is not set" <<<"$OUT"'

# ── Again, then a new secret ─────────────────────────────────────────────────
cp "$ENV_FILE" "$TMP/env.before"
run grafana langfuse
check "a second run leaves docker/.env as it is" '[ "$RC" = 0 ] && unchanged'
old="$(value GRAFANA_OIDC_CLIENT_SECRET)"
run --rotate grafana
check "--rotate replaces that app's secret and hands it to Authentik" \
    '[ "$RC" = 0 ] && [ "$(value GRAFANA_OIDC_CLIENT_SECRET)" != "$old" ] &&
     [ "$(given SSO_GRAFANA_CLIENT_SECRET)" = "$(value GRAFANA_OIDC_CLIENT_SECRET)" ]'
check "--rotate changes no other line" \
    '[ "$(diff "$TMP/env.before" "$ENV_FILE" | grep -c "^[<>]")" = 2 ]'
check "--rotate prints neither secret" 'no_secret "$OUT" && [[ "$OUT" != *"$old"* ]]'

# ── Open WebUI ───────────────────────────────────────────────────────────────
fresh
run open-webui
check "open-webui succeeds" '[ "$RC" = 0 ]'
check "adds all its settings, account merging not among them" \
    '[ "$(grep -c ^WEBUI_OIDC_ "$ENV_FILE")" = 8 ] && ! grep -q MERGE "$ENV_FILE" &&
     [ "$(value WEBUI_OIDC_ENABLE_SIGNUP)" = false ] && [ "$(value WEBUI_OIDC_HOST)" = auth.ai.local ]'
documented() { sed -n "s/^# WEBUI_OIDC_$1=//p" "$REPO/docker/.env.example"; }
for key in PROVIDER_URL REDIRECT_URI PROVIDER_NAME ENABLE_SIGNUP HOST CA_BUNDLE; do
    check "WEBUI_OIDC_$key is the documented value" '[ "$(value WEBUI_OIDC_$key)" = "$(documented $key)" ]'
done
check "the bundle holds the public CAs and Caddy's root, at the path set" \
    'grep -q fake-public-ca "$ST/webui-bundle" && grep -q fake-caddy-root "$ST/webui-bundle" &&
     grep -q "^cp .* open-webui:$(value WEBUI_OIDC_CA_BUNDLE)$" "$ST/calls"'
check "Authentik gets the redirect URI Open WebUI is set to" \
    '[ "$(given SSO_OPEN_WEBUI_REDIRECT_URI)" = "$(value WEBUI_OIDC_REDIRECT_URI)" ]'
check "nothing of the other apps" '! grep -qE "GRAFANA|LANGFUSE" "$ENV_FILE" && [ ! -e "$TREE/configs/sso-ca/caddy-root.crt" ]'
check "says what WEBUI_OIDC_HOST takes away" 'grep -q host.docker.internal <<<"$OUT"'

# ── Values that are there are kept ───────────────────────────────────────────
fresh 'WEBUI_OIDC_CLIENT_ID=made-by-hand' "WEBUI_OIDC_CLIENT_SECRET='hand\$made'" \
    'WEBUI_OIDC_REDIRECT_URI=https://chat.example.org/oauth/oidc/login/callback'
run open-webui
check "a client made by hand is kept and handed over as compose reads it" \
    '[ "$RC" = 0 ] && cmp -s <(head -n 5 "$ENV_FILE") "$TMP/env.before" &&
     [ "$(given SSO_OPEN_WEBUI_CLIENT_ID)" = made-by-hand ] &&
     [ "$(given SSO_OPEN_WEBUI_CLIENT_SECRET)" = "hand\$made" ] &&
     [ "$(given SSO_OPEN_WEBUI_REDIRECT_URI)" = https://chat.example.org/oauth/oidc/login/callback ]'
check "a hand-made secret is not printed either" '[[ "$OUT" != *"hand\$made"* ]]'
fresh 'LANGFUSE_URL=http://localhost:3002/'
run langfuse
check "LANGFUSE_URL moves the redirect URI with it" \
    '[ "$(given SSO_LANGFUSE_REDIRECT_URI)" = http://localhost:3002/api/auth/callback/custom ]'

fresh 'DISABLED_SERVICES=langfuse'
run grafana langfuse
check "no up command for an app in DISABLED_SERVICES" \
    '[ "$RC" = 0 ] && grep -q "up -d --no-deps grafana" <<<"$OUT" && ! grep -q "up -d --no-deps langfuse" <<<"$OUT" &&
     grep -q "langfuse is in DISABLED_SERVICES" <<<"$OUT"'

# ── Refusals: nothing changed ────────────────────────────────────────────────
for down in caddy authentik-worker open-webui; do
    fresh
    DOWN=$down run grafana open-webui
    check "$down not running: nothing changed" \
        '[ "$RC" = 1 ] && unchanged && [ ! -e "$ST/ak-env" ] && [ ! -e "$ST/webui-bundle" ]'
done
fresh
NO_CERT=1 run grafana
check "no root certificate: nothing changed" \
    '[ "$RC" = 1 ] && unchanged && [ ! -e "$ST/ak-env" ] && [ ! -e "$TREE/configs/sso-ca/caddy-root.crt" ]'
fresh
echo 'WEBUI_SECRET_KEY=the-whole-file' > "$ENV_FILE.bak-write-1"
run grafana
check "docker/.env from an unfinished write: nothing changed" \
    '[ "$RC" = 1 ] && unchanged && [ ! -e "$ST/ak-env" ] && [ ! -e "$TREE/configs/sso-ca/caddy-root.crt" ]'
rm -f "$ENV_FILE.bak-write-1"
for args in "" "--rotate" "n8n" "grafana minio"; do
    fresh
    # shellcheck disable=SC2086  # a word per argument
    run $args
    check "'$args' is refused before anything" '[ "$RC" = 2 ] && unchanged && [ ! -e "$ST/calls" ]'
done

# ── Authentik fails ──────────────────────────────────────────────────────────
fresh
AK=fail run grafana
check "a failed apply fails, shows why and blanks the secret" \
    '[ "$RC" = 1 ] && grep -q "Traceback: boom" <<<"$OUT" && grep -qF "_CLIENT_SECRET=***" <<<"$OUT" && no_secret "$OUT"'
fresh
AK=silent run grafana
check "no report from Authentik is a failure" '[ "$RC" = 1 ] && grep -q "was not set up" <<<"$OUT"'

# ── init-secrets.sh ──────────────────────────────────────────────────────────
fresh
init() { env -i PATH="/usr/bin:/bin" HOME="$TMP" bash "$TREE/scripts/init-secrets.sh" "$@" >/dev/null 2>&1; }
init --ensure-sso-keys=n8n; rc=$?
check "an unknown app is refused" '[ "$rc" = 2 ] && unchanged'
OUT="$(ENSURE_VALUE=from-the-environment bash "$TREE/scripts/init-secrets.sh" --ensure-sso-keys=grafana 2>&1 </dev/null)"
check "ENSURE_VALUE of the environment does not become a secret" '! grep -q from-the-environment "$ENV_FILE"'

echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
