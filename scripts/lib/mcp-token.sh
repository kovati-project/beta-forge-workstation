#!/usr/bin/env bash
# Shared helper: make sure docker/.env holds an MCP_AUTH_TOKEN before anything
# (re)creates a container that needs it (#174).
#
# All four MCP servers (compose.agentic.yml) refuse to start without
# MCP_AUTH_TOKEN, and open-webui (compose.webui.yml) sends it as the bearer
# token. A docker/.env written before #138 has none, so a plain `up` of those
# stacks puts the servers into a restart loop. scripts/init-secrets.sh
# --ensure-mcp-token adds the token when it is missing or empty; it is
# idempotent and never rotates an existing token. It also adds the per-server
# tokens (#215); those are optional (the servers fall back to MCP_AUTH_TOKEN), so
# failing to add them only warns.
#
# ensure_mcp_token returns 0 when compose gets a token afterwards. Else a message on
# stderr says what to do and it returns
#   3  docker/.env has a line to fix by hand before the token can be added; compose can
#      still read the file, so everything but the MCP servers can start
#   4  docker/.env has a quote that is never closed: compose cannot read it at all
#   1  otherwise: no docker/.env, an unwritable file, no openssl
# It does not exit, so the caller decides: start-all.sh leaves the MCP servers out on 3
# and stops on the others, update.sh skips the stacks that need the token.
#
# Usage: source "$REPO_ROOT/scripts/lib/mcp-token.sh"
#        ensure_mcp_token || exit 1          # needs REPO_ROOT
# shellcheck source=env-file.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-file.sh"  # env_file_can_edit
ensure_mcp_token() {
    local root="${REPO_ROOT:?ensure_mcp_token needs REPO_ROOT}" rc=0
    bash "$root/scripts/init-secrets.sh" --ensure-mcp-token || rc=$?
    (( rc )) || return 0
    if (( rc == 3 || rc == 4 )); then
        env_file_can_edit "$root/docker/.env" MCP_AUTH_TOKEN 2>/dev/null || true
        {
            echo "ERROR: compose gets no MCP_AUTH_TOKEN from $root/docker/.env, and it was not added."
            if (( rc == 4 )); then
                echo "  Edit line ${ENV_FILE_BAD_LINE:-named above} by hand: its quote is never closed."
            else
                echo "  Edit line ${ENV_FILE_BAD_LINE:-named above} by hand (see the reason above): MCP_AUTH_TOKEN must be a single"
                echo "  MCP_AUTH_TOKEN=... assignment on a line of its own, and so must any other key there."
            fi
        } >&2
        return "$rc"
    fi
    {
        echo "ERROR: MCP_AUTH_TOKEN is missing from $root/docker/.env and could not be added."
        echo "  The MCP servers (mcp-filesystem, mcp-fetch, mcp-browser, mcp-code-exec) refuse"
        echo "  to start without it and would restart-loop. Fix the cause shown above"
        echo "  (docker/.env missing or not writable, openssl not installed), then run:"
        echo "    bash scripts/init-secrets.sh --ensure-mcp-token"
        echo "  (that only adds the token; it never rotates secrets). A host with no docker/.env"
        echo "  at all needs the full  bash scripts/init-secrets.sh  first."
    } >&2
    return 1
}
