#!/usr/bin/env bash
# Shared helper: make sure docker/.env holds a WEBUI_ADMIN_PASSWORD before Open WebUI is
# (re)created (#245).
#
# Open WebUI makes whoever signs up first its admin, and ENABLE_SIGNUP=false does not stop
# that first sign-up. With WEBUI_ADMIN_EMAIL and WEBUI_ADMIN_PASSWORD set, the container
# creates the admin itself at start, only while it has no users (an install with users is
# not changed). compose.webui.yml defaults the password to empty, so a docker/.env without
# it still starts; it just leaves the page claimable. init-secrets.sh generates it on a
# fresh install; --ensure-webui-admin adds it to an older docker/.env and never replaces an
# existing value.
#
# ensure_webui_admin returns 0 when a password is present afterwards, 1 (message on stderr)
# when it could not be ensured. It does not exit; the caller decides.
#
# Usage: source "$REPO_ROOT/scripts/lib/webui-admin.sh"
#        ensure_webui_admin || ...          # needs REPO_ROOT
# shellcheck source=env-file.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-file.sh"  # env_file_unclosed_hint
ensure_webui_admin() {
    local root="${REPO_ROOT:?ensure_webui_admin needs REPO_ROOT}" rc=0
    bash "$root/scripts/init-secrets.sh" --ensure-webui-admin || rc=$?
    (( rc )) || return 0
    if (( rc == 4 )); then
        env_file_unclosed_hint "$root/docker/.env" WEBUI_ADMIN_PASSWORD
        return 4
    fi
    # an unfinished write of docker/.env: init-secrets.sh has said what to do
    env_file_complete "$root/docker/.env" 2>/dev/null || return 1
    {
        echo "ERROR: WEBUI_ADMIN_PASSWORD is missing from $root/docker/.env and could not be added."
        echo "  Until it is set, the first person to open Open WebUI (:3000) becomes its admin."
        echo "  Fix the cause shown above (docker/.env missing or not writable, openssl not"
        echo "  installed), then run:"
        echo "    bash scripts/init-secrets.sh --ensure-webui-admin"
    } >&2
    return 1
}
