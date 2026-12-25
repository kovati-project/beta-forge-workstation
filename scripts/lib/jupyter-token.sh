#!/usr/bin/env bash
# Shared helper: make sure docker/.env holds a JUPYTER_TOKEN before JupyterLab is started.
#
# compose.training.yml has no default for JUPYTER_TOKEN any more (it used to fall back to
# the well-known "changeme"): the jupyterlab service refuses to start (exit 1) when the
# token is empty or "changeme". Only that service is affected; the compose file itself
# renders without it. scripts/init-secrets.sh generates it on a fresh install;
# --ensure-jupyter-token adds it to an older docker/.env and never rotates an existing value.
#
# ensure_jupyter_token returns 0 when a token is present afterwards, 1 (message on
# stderr) when it could not be ensured. It does not exit; the caller decides.
#
# Usage: source "$REPO_ROOT/scripts/lib/jupyter-token.sh"
#        ensure_jupyter_token || ...          # needs REPO_ROOT
# shellcheck source=env-file.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-file.sh"  # env_file_value
ensure_jupyter_token() {
    local root="${REPO_ROOT:?ensure_jupyter_token needs REPO_ROOT}" rc=0
    bash "$root/scripts/init-secrets.sh" --ensure-jupyter-token || rc=$?
    (( rc )) || return 0
    if (( rc == 4 )); then
        env_file_unclosed_hint "$root/docker/.env" JUPYTER_TOKEN
        return 4
    fi
    # an unfinished write of docker/.env: init-secrets.sh has said what to do
    env_file_complete "$root/docker/.env" 2>/dev/null || return 1
    {
        echo "ERROR: JUPYTER_TOKEN is missing from $root/docker/.env and could not be added."
        echo "  JupyterLab refuses to start without it (compose.training.yml has no default)."
        echo "  Fix the cause shown above (docker/.env missing or not writable, openssl not"
        echo "  installed), then run:"
        echo "    bash scripts/init-secrets.sh --ensure-jupyter-token"
    } >&2
    return 1
}

# jupyter_token_usable: would the jupyterlab service accept the token compose hands it?
# It refuses an empty one and the old default "changeme". An exported JUPYTER_TOKEN
# wins over docker/.env, as it does in compose. Needs REPO_ROOT.
jupyter_token_usable() {
    local token
    if [[ -n "${JUPYTER_TOKEN+set}" ]]; then
        token=$JUPYTER_TOKEN
    else
        token=$(env_file_value "${REPO_ROOT:?}/docker/.env" JUPYTER_TOKEN)
        token=${token// /}
    fi
    [[ -n "$token" && "$token" != changeme ]]
}
