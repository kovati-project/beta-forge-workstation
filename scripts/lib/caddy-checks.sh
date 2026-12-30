#!/usr/bin/env bash
# Shared helper for validate-phase13.sh and security-hardening-audit.sh: do Authentik
# and Caddy run, and does Caddy ask for a sign-in? Read-only.
#
# Results go to the caller's check_pass, check_fail and check_warn. The caller sets
# DOCKER_ANSWERS (0: docker does not answer), sources loadout-state.sh and
# boot-services.sh, and runs in the root of the checkout.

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

# check_authentik_ready: ready, which it is after its database migrations
# (deploy-phase13.sh waits for the same). Sets AUTHENTIK_READY for check_sign_in.
AUTHENTIK_READY=0
check_authentik_ready() {
    AUTHENTIK_READY=0
    if ! command -v curl > /dev/null; then
        check_fail "Authentik API not checked: curl is not installed"
    elif curl -sf --max-time 10 http://localhost:9080/-/health/ready/ > /dev/null 2>&1; then
        AUTHENTIK_READY=1
        check_pass "Authentik API responding on :9080"
    else
        check_fail "Authentik API not responding on :9080"
    fi
}

CADDY_SRC=configs/caddy/Caddyfile.security
CADDYFILE="${CADDYFILE:-/data/caddy/Caddyfile}"   # what Caddy reads, as in start-all.sh

# config_lines <regex> <text>: how many lines of a Caddyfile match, comments aside.
config_lines() { grep -cE "^[[:space:]]*$1" <<< "$2" || true; }

# site_lines <regex> <text>: "<matching lines><tab><addresses>" of each site block.
site_lines() {
    awk -v re="^[[:space:]]*$1" '
        # a list of addresses goes on after a comma at the end of a line
        list != "" {
            if ($0 ~ /^[[:space:]]*(#.*)?$/) next
            sub(/^[[:space:]]+/, ""); $0 = list " " $0; list = ""
        }
        site == "" && /^[^[:space:]#({}]/ {
            list = $0; sub(/[[:space:]]*(#.*)?$/, "", list)     # without its comment
            if (list ~ /,$/) next
            list = ""
        }
        /^[^[:space:]#({}].*[{][[:space:]]*(#.*)?$/ {
            site = $0; sub(/[[:space:]]*[{][[:space:]]*(#.*)?$/, "", site); n[site] = 0; next
        }
        /^[}]/ { site = "" }
        site != "" && $0 ~ re { n[site]++ }
        END { for (s in n) print n[s] "\t" s }' <<< "$2"
}

# same_site <addresses> <addresses>: have two site blocks an address in common?
# Addresses are compared in their normal form: small letters, without the https://
# and the :443 that are the default.
same_site() {
    local a b one two
    IFS=$', \t' read -ra one <<< "${1,,}"
    IFS=$', \t' read -ra two <<< "${2,,}"
    one=("${one[@]#https://}") two=("${two[@]#https://}")
    for a in "${one[@]}"; do
        for b in "${two[@]}"; do
            [[ "$a" != ?*:443 ]] || a=${a%:443}
            [[ "$b" != ?*:443 ]] || b=${b%:443}
            if [ "$a" = "$b" ]; then return 0; fi
        done
    done
    return 1
}

# expect_lines <what> <regex>: has each deployed site what the checkout's has? A site
# that was removed from the deployed file needs nothing; of one that was split into
# several, each part needs it all.
expect_lines() {
    local want have site line live found=0 short=""
    live=$(site_lines "$2" "$LIVE_TEXT")
    while IFS=$'\t' read -r want site; do
        [ "${want:-0}" -gt 0 ] || continue
        have=""
        while IFS= read -r line; do
            same_site "${line#*$'\t'}" "$site" || continue
            line=${line%%$'\t'*}
            if [ -z "$have" ] || [ "$line" -lt "$have" ]; then have=$line; fi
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
    if ! command -v curl > /dev/null; then
        check_fail "$url not checked: curl is not installed"
        return
    fi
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
        *) check_warn "$url: sign-in not confirmed (HTTP $code). Expected until forward auth is set up in Authentik (steps below); after that, Caddy may run with another configuration (docker logs --tail 50 caddy)" ;;
    esac
}

# check_caddy: its container, the Caddyfile it uses, and what it answers. Needs
# check_authentik_ready to have run.
check_caddy() {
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
}
