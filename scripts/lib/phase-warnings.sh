#!/usr/bin/env bash
# Shared helper for phase scripts that carry on, and exit 0, after a step failed.
# phase_warning prints the line. deploy-all.sh also names a file in
# DEPLOY_WARNINGS_FILE and lists the lines written there in its summary; run on
# its own, a phase script just prints. sudo drops the variable (phase 14).
#
# Usage: source "$REPO_ROOT/scripts/lib/phase-warnings.sh"
#        phase_warning "  ⚠ Caddy failed to start — check: docker logs caddy"
phase_warning() {
    echo "$1"
    [[ -z "${DEPLOY_WARNINGS_FILE:-}" ]] || echo "$1" >> "$DEPLOY_WARNINGS_FILE" || true
}
