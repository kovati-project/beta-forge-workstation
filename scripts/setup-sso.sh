#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Single sign-on through Authentik for Grafana, Langfuse and Open WebUI (#1150, #452).
# docs/runbooks/authentik-https.md, "Single sign-on for the apps"; usage() below.

set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/setup-sso.sh [--rotate] APP...
       APP: grafana, langfuse, open-webui

Sets up "Sign in with Authentik" for the apps named. Needs the containers caddy and
authentik-worker running (and open-webui for that app). For each app:
  - adds its client ID and secret (open-webui: all its WEBUI_OIDC_* keys) to
    docker/.env where missing; a value that is there is kept
  - gives the app Caddy's root certificate, to trust https://auth.ai.local
    (grafana, langfuse: configs/sso-ca/; open-webui: into its volume)
  - makes the Authentik provider with that ID and secret and the exact redirect URI,
    and the application of the app's name if there is none
It does not recreate the apps: it prints the commands. Run again at any time; only what
differs is changed. No secret is printed.
Read docs/runbooks/authentik-https.md first: match the accounts' email addresses before
anyone signs in this way.

  --rotate   also replace the client secret of the apps named (then recreate them)
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
help_arg "$@"

ROTATE=0
APPS=()
for arg in "$@"; do
    case "$arg" in
        -h|--help) usage; exit 0 ;;
        --rotate) ROTATE=1 ;;
        grafana|langfuse|open-webui) [[ " ${APPS[*]-} " == *" $arg "* ]] || APPS+=("$arg") ;;
        *) usage_error "unknown argument: $arg" ;;
    esac
done
(( ${#APPS[@]} )) || usage_error "name at least one app"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="docker/.env"
CADDY_ROOT=/data/caddy/pki/authorities/local/root.crt   # inside the caddy container
WEBUI_BUNDLE=/app/backend/data/oidc-ca-bundle.pem
# The authentik-worker starts a whole Django for one `ak shell`.
APPLY_TIMEOUT=300

err() { echo "ERROR: $*" >&2; }

# shellcheck source=lib/env-file.sh
source "$REPO_ROOT/scripts/lib/env-file.sh"
# shellcheck source=lib/optional-services.sh
source "$REPO_ROOT/scripts/lib/optional-services.sh"   # service_disabled
cd "$REPO_ROOT"
# shellcheck source=lib/docker-limit.sh
source "$REPO_ROOT/scripts/lib/docker-limit.sh"
docker_gave_up() { err "Docker did not answer in time (docker $1)."; }

wanted() { [[ " ${APPS[*]} " == *" $1 "* ]]; }

running() { [[ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" == true ]]; }

# env_value KEY: what compose reads for KEY, or nothing.
env_value() {
    if env_file_compose "$ENV_FILE" "$1"; then printf '%s' "$ENV_FILE_VALUE"; fi
}

# ── Checks, before anything is changed ───────────────────────────────────────
if [[ ! -f "$ENV_FILE" ]]; then
    err "$ENV_FILE not found - run: bash scripts/init-secrets.sh"
    exit 1
fi
env_file_complete "$ENV_FILE" || exit 1

need=(caddy authentik-worker)
! wanted open-webui || need+=(open-webui)
for container in "${need[@]}"; do
    running "$container" || { err "the container $container is not running - nothing changed"; exit 1; }
done

root_cert="$(docker exec caddy cat "$CADDY_ROOT")" || root_cert=""
if [[ "$root_cert" != *"BEGIN CERTIFICATE"* ]]; then
    err "could not read Caddy's root certificate from the caddy container - nothing changed"
    exit 1
fi

# ── The certificate ──────────────────────────────────────────────────────────
if wanted grafana || wanted langfuse; then
    # read by the apps' own users in their containers; a certificate is not a secret
    printf '%s\n' "$root_cert" > configs/sso-ca/caddy-root.crt
    chmod 755 configs/sso-ca
    chmod 644 configs/sso-ca/caddy-root.crt
fi
if wanted open-webui; then
    # SSL_CERT_FILE replaces Python's trust store, so the public CAs go in too
    bundle="$(mktemp)"
    trap 'rm -f "$bundle"' EXIT
    public="$(docker exec open-webui cat /etc/ssl/certs/ca-certificates.crt)" || public=""
    if [[ "$public" != *"BEGIN CERTIFICATE"* ]]; then
        err "could not read the CA bundle of the open-webui image - docker/.env and Authentik not changed"
        exit 1
    fi
    printf '%s\n%s\n' "$public" "$root_cert" > "$bundle"
    chmod 644 "$bundle"
    docker cp "$bundle" "open-webui:$WEBUI_BUNDLE" >/dev/null \
        || { err "could not copy the CA bundle into open-webui - docker/.env and Authentik not changed"; exit 1; }
fi

# ── docker/.env ──────────────────────────────────────────────────────────────
for app in "${APPS[@]}"; do
    bash scripts/init-secrets.sh "--ensure-sso-keys=$app"
    (( ! ROTATE )) || bash scripts/init-secrets.sh "--rotate-sso-secret=$app"
done

# ── Authentik ────────────────────────────────────────────────────────────────
# The values go to the container through the environment, never a command line.
SSO_APPS="${APPS[*]}"
export SSO_APPS
pass=(-e SSO_APPS)
secrets=()
for app in "${APPS[@]}"; do
    case "$app" in
        grafana)
            prefix=GRAFANA_OIDC
            # compose.monitoring.yml: GF_SERVER_ROOT_URL
            redirect=https://ai.local/grafana/login/generic_oauth ;;
        langfuse)
            prefix=LANGFUSE_OIDC
            url="$(env_value LANGFUSE_URL)"   # NEXTAUTH_URL (compose.storage.yml)
            url="${url:-https://langfuse.ai.local}"
            redirect="${url%/}/api/auth/callback/custom" ;;
        open-webui)
            prefix=WEBUI_OIDC
            redirect="$(env_value WEBUI_OIDC_REDIRECT_URI)" ;;
    esac
    id="$(env_value "${prefix}_CLIENT_ID")"
    secret="$(env_value "${prefix}_CLIENT_SECRET")"
    if [[ -z "$id" || -z "$secret" || -z "$redirect" ]]; then
        err "$ENV_FILE has no value for ${prefix}_CLIENT_ID, ${prefix}_CLIENT_SECRET or the redirect URI - Authentik not changed"
        exit 1
    fi
    name=SSO_${app^^}
    name=${name//-/_}
    export "${name}_CLIENT_ID=$id" "${name}_CLIENT_SECRET=$secret" "${name}_REDIRECT_URI=$redirect"
    pass+=(-e "${name}_CLIENT_ID" -e "${name}_CLIENT_SECRET" -e "${name}_REDIRECT_URI")
    secrets+=("$secret")
done

apply() {
    local DOCKER_LIMIT=$APPLY_TIMEOUT
    docker exec -i "${pass[@]}" authentik-worker \
        ak shell -c 'import sys; exec(sys.stdin.read(), {"__name__": "__main__"})' \
        < scripts/lib/authentik_sso.py
}

echo "Authentik: applying (this takes about a minute)..."
rc=0
out="$(apply 2>&1)" || rc=$?
for secret in "${secrets[@]}"; do out=${out//"$secret"/***}; done
if (( rc )) || ! grep -q '^sso: ' <<<"$out"; then
    tail -n 30 <<<"$out" >&2
    err "Authentik was not set up (above). docker/.env keeps the keys: fix the cause and run this again, without --rotate."
    exit 1
fi
grep '^sso: ' <<<"$out"

# ── What is left ─────────────────────────────────────────────────────────────
echo
echo "Now, after the account steps in docs/runbooks/authentik-https.md, apply to the apps:"
declare -A STACK=([grafana]=monitoring [langfuse]=storage [open-webui]=webui)
for app in "${APPS[@]}"; do
    if service_disabled "$app"; then
        echo "  ($app is in DISABLED_SERVICES: no command for it, up -d would start it)"
    else
        echo "  docker compose -f docker/compose.${STACK[$app]}.yml up -d --no-deps $app"
    fi
done
(( ! ROTATE )) || echo "Until then the app holds the old client secret and SSO sign-in to it fails."
if wanted open-webui; then
    echo "NOTE: open-webui: WEBUI_OIDC_HOST removes the name host.docker.internal from Open WebUI."
    echo "      Connections and Tools saved in its admin UI that use it stop working (the runbook)."
fi
if wanted grafana && [[ -z "$(env_value GRAFANA_OIDC_ADMIN_EMAIL)" ]]; then
    echo "NOTE: GRAFANA_OIDC_ADMIN_EMAIL is not set: signing in would make a second account beside your"
    echo "      Grafana admin. Set it first (the runbook, step 1)."
fi
