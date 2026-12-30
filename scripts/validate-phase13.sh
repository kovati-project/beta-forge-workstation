#!/bin/bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Phase 13 validation: Security hardening verification

set -eu

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase13.sh [-h|--help]

Checks Phase 13: the Authentik containers and API, the Docker networks, the
Authentik secrets in docker/.env, Caddy (its container, the Caddyfile it reads,
and that it asks for a sign-in), UFW and SSH, logging, the Caddy CA, the compose
files and the Authentik directories. Changes nothing and never
asks for a password (sudo -n); run `sudo -v` first for what needs root.

Environment:
  WORKSTATION_HOST  address in the printed setup link (default: the value in
                    docker/.env, else a built-in one)
  CADDYFILE         the deployed Caddyfile (default /data/caddy/Caddyfile)
  SSHD_CONFIG       sshd configuration to read (default /etc/ssh/sshd_config)

Exit status: 0 no check failed (warnings do not fail), 1 a check failed, 2 a bad
argument.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/env-file.sh
source "$REPO_ROOT/scripts/lib/env-file.sh"          # env_file_value
source "$REPO_ROOT/scripts/lib/loadout-state.sh"     # container_running (exact name)
# shellcheck source=lib/boot-services.sh
source "$REPO_ROOT/scripts/lib/boot-services.sh"     # caddy_disabled
source "$REPO_ROOT/scripts/lib/docker-logs.sh"       # log size limits
source "$REPO_ROOT/scripts/lib/ssh-access.sh"        # sshd_ports, ufw_ssh_rule, sshd_password_login
# shellcheck source=lib/caddy-ca.sh
source "$REPO_ROOT/scripts/lib/caddy-ca.sh"          # caddy_ca_state
# shellcheck source=lib/phase13-networks.sh
source "$REPO_ROOT/scripts/lib/phase13-networks.sh"  # the networks compose defines
# The checks below read docker/, configs/ and .gitignore relative to the repo.
cd "$REPO_ROOT"

echo "=== Phase 13 Validation ==="
echo ""

FAILED=0
PASSED=0

check_pass() {
    echo "✓ $1"
    PASSED=$(( PASSED + 1 ))
}

check_fail() {
    echo "✗ $1"
    FAILED=$(( FAILED + 1 ))
}

check_warn() {
    echo "⊘ $1"
}

# ========== AUTHENTIK SERVICE CHECKS ==========
echo "Authentik Services:"
echo ""

# A tool that does not answer says nothing about what it was asked: still a failed
# check, but not one that reports a container down or a file broken.
DOCKER_ANSWERS=1
docker ps -q >/dev/null 2>&1 || DOCKER_ANSWERS=0
COMPOSE_ANSWERS=1
docker compose version >/dev/null 2>&1 || COMPOSE_ANSWERS=0

# check_container <container> <name>: running, and healthy if it has a healthcheck.
check_container() {
    local state
    if [ "$DOCKER_ANSWERS" -eq 0 ]; then
        check_fail "$2 not checked: cannot query docker"
        return
    elif ! container_running "$1"; then     # also lists one that keeps restarting
        check_fail "$2 not running"
        return
    fi
    state=$(docker inspect --type container \
        -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$1" 2>/dev/null) || state=""
    case "$state" in
        "running "|"running healthy") check_pass "$2 running" ;;
        "running starting") check_warn "$2 is starting: its healthcheck has not passed yet" ;;
        "running unhealthy") check_fail "$2 is running but unhealthy (see: docker logs --tail 50 $1)" ;;
        "restarting "*) check_fail "$2 keeps restarting (see: docker logs --tail 50 $1)" ;;
        *) check_fail "$2 not checked: docker did not give its state" ;;
    esac
}

# 1-3. Authentik server, worker, PostgreSQL and Redis
check_container authentik "Authentik server"
check_container authentik-worker "Authentik worker"
check_container authentik-postgres "Authentik PostgreSQL"
check_container authentik-redis "Authentik Redis"

# 4. Authentik API: ready, which it is after its database migrations (deploy-phase13.sh
# waits for the same)
AUTHENTIK_READY=0
if curl -sf --max-time 10 http://localhost:9080/-/health/ready/ > /dev/null 2>&1; then
    AUTHENTIK_READY=1
    check_pass "Authentik API responding on :9080"
else
    check_fail "Authentik API not responding on :9080"
fi

# 5. Compose file valid
if [ "$COMPOSE_ANSWERS" -eq 0 ]; then
    check_fail "docker/compose.auth.yml not checked: docker compose does not answer"
elif docker compose -f docker/compose.auth.yml config > /dev/null 2>&1; then
    check_pass "docker/compose.auth.yml valid"
else
    check_fail "docker/compose.auth.yml has syntax errors"
fi

echo ""

# ========== NETWORK SEGMENTATION CHECKS ==========
echo "Network Segmentation:"
echo ""

if ! NET_NAMES=$(docker network ls --format '{{.Name}}' 2>/dev/null); then
    check_fail "Docker networks not checked: cannot query docker"
else
    MISSING=()
    for net in "${PHASE13_NETWORKS[@]}"; do
        network_listed "$net" "$NET_NAMES" || MISSING+=("$net")
    done
    if [ "${#MISSING[@]}" -eq 0 ]; then
        check_pass "All required networks exist (${#PHASE13_NETWORKS[@]}/${#PHASE13_NETWORKS[@]})"
    else
        check_fail "Missing networks: ${MISSING[*]}"
    fi

    # Isolation: these networks must have no route outside.
    ISOLATED=()
    for net in "${PHASE13_INTERNAL_NETWORKS[@]}"; do
        # A missing one is already reported above.
        if network_listed "$net" "$NET_NAMES"; then ISOLATED+=("$net"); fi
    done
    find_dify_networks
    for key in "${DIFY_UNKNOWN[@]}"; do
        check_fail "Network '$key' not checked: cannot query docker"
    done
    for key in "${DIFY_MISSING[@]}"; do
        if [ "${#DIFY_FOUND[@]}" -eq 0 ]; then
            echo "Network '$key' not present (Dify not deployed): not checked"
        else
            check_fail "Network '$key' missing: Dify is partly deployed (${DIFY_FOUND[*]} exists)"
        fi
    done
    ISOLATED+=("${DIFY_FOUND[@]}")
    find_mcp_network || check_fail "Network '$PHASE13_MCP_NETWORK' not checked: cannot query docker"
    ISOLATED+=("${MCP_FOUND[@]}")
    if [ "${#MCP_FOUND[@]}" -gt 0 ]; then
        if docker_isolates_gateway; then
            check_pass "Docker can keep the host off '$PHASE13_MCP_NETWORK' (28 or newer)"
        else
            check_fail "Docker is older than 28 or did not give its version: the host may be reachable from '$PHASE13_MCP_NETWORK'"
        fi
    fi
    for net in "${ISOLATED[@]}"; do
        if [ "$(network_internal "$net")" = "true" ]; then
            check_pass "Network '$net' is internal"
        else
            check_fail "Network '$net' is not confirmed internal (compose defines it with internal: true)"
        fi
    done
fi

echo ""

# ========== SECRETS MANAGEMENT ==========
echo "Secrets Management:"
echo ""

# Secrets live in docker/.env (scripts/init-secrets.sh), which compose reads (#291).
# 1. docker/.env exists
if [ -f "docker/.env" ]; then
    check_pass "docker/.env file exists"
else
    check_fail "docker/.env missing (run: bash scripts/init-secrets.sh)"
fi

# 2. docker/.env is gitignored
if git check-ignore -q docker/.env 2>/dev/null \
   || { [ -f ".gitignore" ] && grep -qxF "docker/.env" .gitignore; }; then
    check_pass "docker/.env is gitignored"
else
    check_fail "docker/.env is not gitignored"
fi

# 3. docker/.env has the Authentik secrets docker/compose.auth.yml reads
VARS_FOUND=0
for var in AUTHENTIK_PG_PASSWORD AUTHENTIK_REDIS_PASSWORD AUTHENTIK_SECRET_KEY; do
    if [ -n "$(env_file_value docker/.env "$var")" ]; then
        VARS_FOUND=$(( VARS_FOUND + 1 ))
    fi
done

# env_file_value reads nothing from a file it cannot open, which is not "missing".
if [ -f "docker/.env" ] && [ ! -r "docker/.env" ]; then
    check_fail "Authentik secrets not checked: docker/.env is not readable by $(id -un)"
elif [ "$VARS_FOUND" -eq 3 ]; then
    check_pass "All Authentik secrets in docker/.env (3/3)"
else
    check_fail "Missing secrets in docker/.env: $((3 - VARS_FOUND))"
fi

# 4. docker/.env permissions (should be 600)
if [ -f "docker/.env" ]; then
    PERMS=$(stat -c %a docker/.env 2>/dev/null || stat -f %Lp docker/.env 2>/dev/null || echo "?")
    if [ "$PERMS" = "600" ]; then
        check_pass "docker/.env permissions secure (600)"
    else
        check_warn "docker/.env is mode $PERMS (fix: chmod 600 docker/.env)"
    fi
fi

echo ""

# ========== CADDY ==========
echo "Caddy:"
echo ""

CADDY_SRC=configs/caddy/Caddyfile.security
CADDYFILE="${CADDYFILE:-/data/caddy/Caddyfile}"   # what Caddy reads, as in start-all.sh

# config_lines <regex> <text>: how many lines of a Caddyfile match, comments aside.
config_lines() { grep -cE "^[[:space:]]*$1" <<< "$2" || true; }

# site_lines <regex> <text>: "<matching lines><tab><address>" of each site block.
site_lines() {
    awk -v re="^[[:space:]]*$1" '
        /^[^[:space:]#({}].*[{][[:space:]]*$/ { site = $0; sub(/[[:space:]]*[{][[:space:]]*$/, "", site); n[site] = 0; next }
        /^[}]/ { site = "" }
        site != "" && $0 ~ re { n[site]++ }
        END { for (s in n) print n[s] "\t" s }' <<< "$2"
}

# expect_lines <what> <regex>: has each deployed site what the checkout's has? A site
# that was removed from the deployed file needs nothing.
expect_lines() {
    local want have site line live found=0 short=""
    live=$(site_lines "$2" "$LIVE_TEXT")
    while IFS=$'\t' read -r want site; do
        [ "${want:-0}" -gt 0 ] || continue
        have=""
        while IFS= read -r line; do
            if [ "${line#*$'\t'}" = "$site" ]; then have=${line%%$'\t'*}; fi
        done <<< "$live"
        [ -n "$have" ] || continue
        found=$(( found + 1 ))
        if [ "$have" -lt "$want" ]; then short="$short${short:+; }$site ($have of $want)"; fi
    done <<< "$(site_lines "$2" "$SRC_TEXT")"
    if [ "$found" -eq 0 ]; then
        check_fail "$1 not configured in $CADDYFILE"
    elif [ -n "$short" ]; then
        check_fail "$1 incomplete in $CADDYFILE: $short"
    else
        check_pass "$1 configured ($found sites)"
    fi
}

# check_sign_in <host> <path>: what the running Caddy answers a request without a session.
check_sign_in() {
    local url="https://$1$2" answer code to
    answer=$(curl -sk --noproxy '*' --max-time 10 -o /dev/null -w '%{http_code} %{redirect_url}' \
        --resolve "$1:443:127.0.0.1" "$url" 2>/dev/null) || true
    code=${answer%% *} to=${answer#* }
    case "$code" in
        ""|000) check_fail "$url does not answer" ;;
        401) check_pass "$url asks for a sign-in" ;;
        30?) case "$to" in
                 */outpost.goauthentik.io/*|*/application/o/authorize*|*/if/flow/*)
                     check_pass "$url asks for a sign-in" ;;
                 *) check_fail "$url redirects, but not to the Authentik sign-in" ;;
             esac ;;
        2??) check_fail "$url answers without asking for a sign-in" ;;
        502|504) if [ "$AUTHENTIK_READY" -eq 1 ]; then
                     check_fail "$url: Caddy gets no answer from Authentik (HTTP $code, see: docker logs --tail 50 caddy)"
                 else
                     check_warn "$url: sign-in not confirmed (HTTP $code: Authentik is not ready, see above)"
                 fi ;;
        *) check_warn "$url: sign-in not confirmed (HTTP $code). Expected before step 2 below; after it, Caddy may run with another configuration (docker logs --tail 50 caddy)" ;;
    esac
}

# CADDY_ENABLED=false keeps the boot from starting it; one that runs is checked.
if caddy_disabled && [ "$DOCKER_ANSWERS" -eq 1 ] && ! container_running caddy; then
    check_warn "Caddy is switched off in docker/.env: not checked"
else
    check_container caddy "Caddy"

    # cat: a file only root can read is read with sudo -n, as the CA is.
    SRC_TEXT="" LIVE_TEXT=""
    if ! SRC_TEXT=$(cat "$CADDY_SRC" 2>/dev/null); then
        check_fail "Caddy configuration not checked: cannot read $CADDY_SRC"
    elif ! LIVE_TEXT=$(cat "$CADDYFILE" 2>/dev/null || sudo -n cat -- "$CADDYFILE" 2>/dev/null); then
        check_fail "Caddy configuration not checked: cannot read $CADDYFILE (run 'sudo -v' first; if it does not exist: sudo bash scripts/deploy-phase13.sh)"
    else
        if [ "$LIVE_TEXT" = "$SRC_TEXT" ]; then
            check_pass "$CADDYFILE is the same as $CADDY_SRC"
        else
            check_warn "$CADDYFILE differs from $CADDY_SRC (compare: sudo diff $CADDYFILE $CADDY_SRC)"
        fi
        expect_lines "Caddy Authentik forward auth" 'import[[:space:]]+authentik_forward_auth([[:space:]]|$)'
        expect_lines "TLS" 'tls[[:space:]]'          # internal, or a certificate of your own
        SERVICE_ROUTES=$(config_lines 'handle[[:space:]]+/' "$LIVE_TEXT")
        if [ "$SERVICE_ROUTES" -gt 5 ]; then
            check_pass "Caddy routes configured ($SERVICE_ROUTES routes)"
        else
            check_warn "Only $SERVICE_ROUTES Caddy routes found"
        fi
    fi

    # The file says what Caddy should do; these ask Caddy itself.
    check_sign_in webui.ai.local /
    check_sign_in ai.local /prometheus/
fi

echo ""

# ========== HOST SECURITY ==========
echo "Host Security:"
echo ""

# 1. UFW firewall status
# sudo -n: never stop at a password prompt; "cannot read" is not "not there" (#469).
# Never suggest a bare `ufw enable`: with no SSH allow rule it locks a remote operator out.
UFW_ADVICE="do not enable it by hand, that can cut off SSH; preview the safe setup: bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user"
if ! UFW_STATUS=$(sudo -n ufw status 2>/dev/null); then
    check_warn "UFW status could not be read (sudo refused, or ufw missing; run 'sudo -v' first). If it is not enabled, $UFW_ADVICE"
elif [[ $UFW_STATUS == *"Status: active"* ]]; then
    check_pass "UFW firewall enabled"
else
    check_warn "UFW firewall not enabled ($UFW_ADVICE)"
fi

# 2. SSH key-only auth, as sshd reads its whole configuration
read -r SSH_LOGIN SSH_SETTING <<<"$(sshd_password_login)"
case $SSH_LOGIN in
    off)   check_pass "SSH key-only authentication enabled" ;;
    on)    check_warn "SSH password login is allowed by $SSH_SETTING (consider disabling)" ;;
    match) check_warn "SSH password login is allowed for some connections: a Match block turns $SSH_SETTING on" ;;
    *)     check_warn "SSH password login not checked: cannot tell for certain from sshd's settings (run 'sudo -v' first, or read sshd_config and its Include files)" ;;
esac

# 3. SSH port restricted: a rule for the port sshd uses (#455)
if UFW_ADDED=$(sudo -n ufw show added 2>/dev/null); then
    for port in $(sshd_ports); do
        case $(ufw_ssh_rule "$port" <<<"$UFW_ADDED") in
            allowed) check_pass "SSH firewall rule configured (port $port)" ;;
            denied)  check_warn "SSH port $port is denied by a ufw rule that comes before any allow rule" ;;
            *)       check_warn "SSH firewall rule not found for port $port" ;;
        esac
    done
else
    check_warn "SSH firewall rule not checked: the ufw rules could not be read (run 'sudo -v' first)"
fi

echo ""

# ========== AUDIT LOGGING ==========
echo "Audit Logging:"
echo ""

# 1. auditd installed
if command -v auditctl &> /dev/null; then
    check_pass "auditd installed"
else
    check_warn "auditd not installed (optional: sudo apt install auditd)"
fi

# 2. Docker daemon logging
case "$(docker_log_limit_state /etc/docker/daemon.json)" in
    limited) check_pass "New containers get a log size limit" ;;
    unlimited) check_warn "Container logs have no size limit: no max-size in /etc/docker/daemon.json (deploy-phase02.sh sets it)" ;;
    *) check_warn "Log size limit not checked: /etc/docker/daemon.json could not be read" ;;
esac
if ! NO_LOG_LIMIT=$(containers_without_log_limit); then
    check_warn "Log size limit of the containers not checked: docker did not answer"
elif [ -n "$NO_LOG_LIMIT" ]; then
    check_warn "$(wc -l <<< "$NO_LOG_LIMIT") container(s) have no log size limit: $(paste -sd' ' <<< "$NO_LOG_LIMIT")"
else
    check_pass "Every container has a log size limit"
fi

echo ""

# ========== TLS CERTIFICATES ==========
echo "TLS Certificates:"
echo ""

# 1. Caddy CA exists (the Caddy container makes it on its first start)
case $(caddy_ca_state "$CADDY_CA_CERT") in
    present) check_pass "Local Caddy CA certificate exists" ;;
    missing) check_warn "Caddy CA not found at $CADDY_CA_CERT (is Caddy running? bash scripts/deploy-phase13.sh)" ;;
    *) check_warn "Caddy CA not checked: cannot tell, only root can look into its folder (run 'sudo -v' first)" ;;
esac

echo ""

# ========== DOCKER COMPOSE VALIDATION ==========
echo "Docker Compose Files:"
echo ""

# Validate all compose files. Nothing compose prints is shown: the rendered config,
# and some error messages, hold values from docker/.env.
VALID_FILES=0
INVALID_FILES=0

if [ "$COMPOSE_ANSWERS" -eq 0 ]; then
    check_fail "Docker compose files not checked: docker compose does not answer"
else
    for file in docker/compose.*.yml; do
        if docker compose -f "$file" config > /dev/null 2>&1; then
            VALID_FILES=$(( VALID_FILES + 1 ))
        else
            check_fail "Invalid: $(basename "$file") does not render (see: docker compose -f $file config -q)"
            INVALID_FILES=$(( INVALID_FILES + 1 ))
        fi
    done

    if [ "$INVALID_FILES" -eq 0 ]; then
        check_pass "Docker compose files valid ($VALID_FILES files)"
    fi
fi

echo ""

# ========== STORAGE DIRECTORIES ==========
echo "Storage Directories:"
echo ""

STORAGE_OK=0
for dir in /data/authentik/{postgres,redis,media,custom-templates}; do
    if [ -d "$dir" ]; then
        STORAGE_OK=$(( STORAGE_OK + 1 ))
    fi
done

if [ "$STORAGE_OK" -eq 4 ]; then
    check_pass "Authentik storage directories ready (4/4)"
else
    check_fail "Missing Authentik directories: $((4 - STORAGE_OK))"
fi

echo ""

# ========== RESULT ==========
echo "================================"
echo "Automated checks: $PASSED passed, $FAILED failed"
echo ""

if [ $FAILED -eq 0 ]; then
    echo "✓ Phase 13 Validation PASSED"
else
    echo "⚠ Phase 13 has $FAILED issue(s)"
fi

echo ""
echo "================================"
echo "Next Steps:"
echo "================================"
echo ""
echo "1. Initial Authentik Setup (FIRST TIME):"
echo "   Visit: http://${WORKSTATION_HOST}:9080/if/flow/initial-setup/"
echo "   Create admin account"
echo ""
echo "2. Set up forward auth in Authentik (one provider for every app, none per app):"
echo "   [ ] Proxy provider, 'Forward auth (domain level)': https://ai.local, cookie domain ai.local"
echo "   [ ] An application with that provider"
echo "   [ ] The application selected in the authentik Embedded Outpost"
echo "   [ ] The login address moved to HTTPS: docs/runbooks/authentik-https.md"
echo ""
echo "3. Role Groups (created by configs/authentik/blueprints/kovati-rbac-groups.yaml):"
echo "   [ ] Administrator (with MFA)"
echo "   [ ] Developer"
echo "   [ ] User"
echo ""
echo "4. Verify Forward Auth (deploy-phase13.sh installs Caddyfile.security and starts Caddy):"
echo "   [ ] curl -k https://localhost/.health (should print OK)"
echo "   [ ] curl -k https://webui.ai.local/ (should redirect to Authentik; hosts entry:"
echo "       docs/runbooks/caddy-subpaths.md)"
echo ""
echo "5. Harden Host Firewall (docs/runbooks/ufw-setup.md; keep a second SSH session open):"
echo "   [ ] bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user   # dry run"
echo "   [ ] sudo bash scripts/setup-ufw.sh --allow-from <your management CIDR> --docker-user --apply"
echo "   [ ] sudo bash scripts/setup-ufw.sh --check --allow-from <your management CIDR>"
echo ""
echo "6. Document security exceptions (Docker socket, GPU access, etc)"
echo ""
echo "7. Audit Security:"
echo "   bash scripts/security-hardening-audit.sh"
echo ""
echo "8. Test Security:"
echo "   [ ] Open https://webui.ai.local/ without a session (should redirect to Authentik login)"
echo "   [ ] Verify MFA works for admin"
echo "   [ ] Check audit logs for authentication"
echo ""

# Non-zero when any automated check failed, so deploy-all --validate and CI see it (#278).
exit $(( FAILED > 0 ? 1 : 0 ))
