#!/usr/bin/env bash
# Shared helper for validate-phase13.sh and security-hardening-audit.sh: is the
# local CA certificate of the Caddy container there? Read-only.

# The container's /data is /data/caddy/certs on the host (docker/compose.caddy.yml),
# and Caddy keeps its CA in caddy/pki/ under it.
# shellcheck disable=SC2034  # read by the scripts that source this file
CADDY_CA_CERT=/data/caddy/certs/caddy/pki/authorities/local/root.crt

# caddy_ca_state <file>: present, missing or unknown. Caddy makes its folders for
# its own user only, so a normal user who does not find the file knows nothing.
caddy_ca_state() {
    local file=$1 dir
    if [ -f "$file" ]; then echo present; return 0; fi
    dir=$(dirname "$file")
    while [ ! -d "$dir" ]; do dir=$(dirname "$dir"); done
    if [ -x "$dir" ]; then
        echo missing               # the deepest folder there is can be looked into
    elif ! sudo -n true 2>/dev/null; then
        echo unknown
    elif sudo -n test -f "$file" 2>/dev/null; then
        echo present
    else
        echo missing
    fi
}
