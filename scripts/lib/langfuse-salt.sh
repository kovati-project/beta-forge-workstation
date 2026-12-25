#!/usr/bin/env bash
# Shared helper: make sure docker/.env holds a LANGFUSE_SALT before Langfuse is started (#197).
#
# compose.storage.yml passes it to Langfuse as SALT, which langfuse:2 requires, and has no
# default: the langfuse service refuses to start (exit 1) while it is empty. Only that
# service is affected; the rest of the storage stack and the compose file itself are not.
# init-secrets.sh generates it on a fresh install; --ensure-langfuse-salt adds it to an
# older docker/.env and never replaces an existing value.
#
# ensure_langfuse_salt returns 0 when a salt is present afterwards, 1 (message on stderr)
# when it could not be ensured. It does not exit; the caller decides.
#
# Usage: source "$REPO_ROOT/scripts/lib/langfuse-salt.sh"
#        ensure_langfuse_salt || ...          # needs REPO_ROOT
# shellcheck source=env-file.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-file.sh"  # env_file_unclosed_hint
ensure_langfuse_salt() {
    local root="${REPO_ROOT:?ensure_langfuse_salt needs REPO_ROOT}" rc=0
    bash "$root/scripts/init-secrets.sh" --ensure-langfuse-salt || rc=$?
    (( rc )) || return 0
    if (( rc == 4 )); then
        env_file_unclosed_hint "$root/docker/.env" LANGFUSE_SALT
        return 4
    fi
    # an unfinished write of docker/.env: init-secrets.sh has said what to do
    env_file_complete "$root/docker/.env" 2>/dev/null || return 1
    {
        echo "ERROR: LANGFUSE_SALT is missing from $root/docker/.env and could not be added."
        echo "  Langfuse refuses to start without it (compose.storage.yml has no default)."
        echo "  Fix the cause shown above (docker/.env missing or not writable, openssl not"
        echo "  installed), then run:"
        echo "    bash scripts/init-secrets.sh --ensure-langfuse-salt"
    } >&2
    return 1
}
