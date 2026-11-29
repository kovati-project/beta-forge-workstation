#!/usr/bin/env bash
# Shared helper: make sure docker/.env holds a LANGFUSE_SALT before anything renders or
# applies compose.storage.yml (#197).
#
# compose.storage.yml passes it to Langfuse as SALT, which langfuse:2 requires, and has no
# default: `${LANGFUSE_SALT:?...}` makes every compose command on that file fail (the
# storage stack, not only langfuse) while it is missing. init-secrets.sh generates it on a
# fresh install; --ensure-langfuse-salt adds it to an older docker/.env and never replaces
# an existing value.
#
# ensure_langfuse_salt returns 0 when a salt is present afterwards, 1 (message on stderr)
# when it could not be ensured. It does not exit; the caller decides.
#
# Usage: source "$REPO_ROOT/scripts/lib/langfuse-salt.sh"
#        ensure_langfuse_salt || ...          # needs REPO_ROOT
ensure_langfuse_salt() {
    local root="${REPO_ROOT:?ensure_langfuse_salt needs REPO_ROOT}"
    if bash "$root/scripts/init-secrets.sh" --ensure-langfuse-salt; then
        return 0
    fi
    {
        echo "ERROR: LANGFUSE_SALT is missing from $root/docker/.env and could not be added."
        echo "  compose.storage.yml requires it, so every compose command on that file fails"
        echo "  until it is set. Fix the cause shown above (docker/.env missing or not writable,"
        echo "  openssl not installed), then run:"
        echo "    bash scripts/init-secrets.sh --ensure-langfuse-salt"
    } >&2
    return 1
}
