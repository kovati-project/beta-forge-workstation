#!/usr/bin/env bash
# Shared helper: make sure docker/.env holds a JUPYTER_TOKEN before anything
# renders or applies compose.training.yml.
#
# compose.training.yml has no default for JUPYTER_TOKEN any more (it used to fall
# back to the well-known "changeme"): `${JUPYTER_TOKEN:?...}` makes every
# `docker compose -f docker/compose.training.yml ...` (config, up, down, ps) fail
# for the WHOLE file, label-studio included, when the token is missing or empty.
# scripts/init-secrets.sh generates it on a fresh install; --ensure-jupyter-token
# adds it to an older docker/.env and never rotates an existing value.
#
# ensure_jupyter_token returns 0 when a token is present afterwards, 1 (message on
# stderr) when it could not be ensured. It does not exit; the caller decides.
#
# Usage: source "$REPO_ROOT/scripts/lib/jupyter-token.sh"
#        ensure_jupyter_token || ...          # needs REPO_ROOT
ensure_jupyter_token() {
    local root="${REPO_ROOT:?ensure_jupyter_token needs REPO_ROOT}"
    if bash "$root/scripts/init-secrets.sh" --ensure-jupyter-token; then
        return 0
    fi
    {
        echo "ERROR: JUPYTER_TOKEN is missing from $root/docker/.env and could not be added."
        echo "  compose.training.yml no longer defaults it, so every compose command on that"
        echo "  file fails until it is set. Fix the cause shown above (docker/.env missing or"
        echo "  not writable, openssl not installed), then run:"
        echo "    bash scripts/init-secrets.sh --ensure-jupyter-token"
    } >&2
    return 1
}
