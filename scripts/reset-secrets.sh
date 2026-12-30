#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Undo init-secrets.sh — restore all placeholder values so init can re-run cleanly.
#
# Use this when:
#   - init-secrets.sh failed partway through and left files in a mixed state
#   - You want to re-run init-secrets.sh from scratch
#   - Services are unstable due to a botched secret injection
#
# What it does:
#   1. Checks that Docker answers; if not, nothing is changed.
#   2. Stops all compose stacks, including the profiled GPU services (vLLM,
#      Kohya, ComfyUI ...) and Caddy. The GPU loadout goes down with them.
#   3. Copies docker/.env to docker/.env.bak-<timestamp>, then deletes it and
#      configs/authentik/.env. Copies left by an unfinished write of docker/.env
#      (.env.bak-write-*, in docker/ or docker/env-pending/) are renamed to
#      docker/.env.bak-<timestamp>-write-*
#   4. Deletes the rendered configs/postgres/init.sql and configs/searxng/settings.yml
#      (exit status 1, with their names, when one of them could not be deleted)
#   5. Leaves /data/ volumes untouched (PostgreSQL data, MinIO objects, etc.)
# A run that ends before the first deletion (Ctrl-C, a failed copy, Docker gone) deletes
# nothing and says what it had stopped.

set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/reset-secrets.sh [-h|--help]

Undoes init-secrets.sh so that it can run again. DESTRUCTIVE. Needs a Docker
that answers. Asks "Continue?" and goes on only on y; then:
  - stops and removes the containers of every compose stack, the GPU loadout and
    Caddy included; their logs go with them
  - deletes docker/.env, after copying it to docker/.env.bak-<timestamp>
  - renames copies left by an unfinished write of docker/.env to
    docker/.env.bak-<timestamp>-write-*
  - deletes configs/authentik/.env (no copy), configs/postgres/init.sql and
    configs/searxng/settings.yml, with unfinished copies of those two
/data/ and the docker volumes are kept; it prints the commands that remove them.
Nothing is deleted when Docker can't be reached, no stack could be stopped, a
stack is not down after RESET_STOP_TIMEOUT seconds (600), docker/.env can't be
copied, or the run is interrupted before the deletion (Ctrl-C).
Exit status: 0 when done or answered no, also when some stacks did not stop (they
are named); 130, 143 or 129 when interrupted (Ctrl-C, SIGTERM, SIGHUP); 1 in the
cases above, when there is no input to read the answer from, a rendered file
could not be deleted or another step failed.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

log()  { echo -e "${GREEN}[✓]${NC} $*"; }
warn() { echo -e "${YELLOW}[!]${NC} $*"; }
err()  { echo -e "${RED}[✗]${NC} $*" >&2; }

# A time limit on every docker call, and Ctrl-C ends the script also when docker
# catches it and exits by itself (Compose does: without the trap the run went on).
# shellcheck source=lib/docker-limit.sh
source "$REPO_ROOT/scripts/lib/docker-limit.sh"
docker_gave_up() { err "Docker did not answer within $DOCKER_LIMIT s (docker $1)."; }
# `down` waits for the containers: up to their stop_grace_period (60 s at most), one
# after the other where they depend on each other. So far more than the other calls.
STOP_LIMIT=$(wait_seconds "${RESET_STOP_TIMEOUT:-600}" 600 RESET_STOP_TIMEOUT)
(( STOP_LIMIT > 0 )) || STOP_LIMIT=600

# How far the run came: ask (nothing changed), stop (nothing deleted), delete, finished.
PHASE=ask
PENDING=()
STOPPED=()
STOP_FAILED=()
STOPPING=""        # the stack whose `down` is running
STAMP=""
ENV_BACKUP=""      # the copy of docker/.env made by this run
SECRETS=()         # the files that were there when the deletion began

# On every exit, also by SIGTERM or SIGHUP (bash runs the EXIT trap for those too):
# say what is where. Writes to stderr only: stdout may be redirected at that moment.
ended_early() {
    set +e
    trap '' INT TERM HUP PIPE      # a second Ctrl-C must not cut this short
    local f renamed=() gone=() left=()
    case $PHASE in
        ask)
            err "Nothing was changed." ;;
        stop)
            # whole or not: docker/.env is still there, so this run's copy adds nothing
            [[ -z "$ENV_BACKUP" || ! -f docker/.env ]] || rm -f -- "$ENV_BACKUP"
            echo "" >&2
            err "The reset stopped before anything was deleted: docker/.env and the other secrets are unchanged."
            for f in ${PENDING[@]+"${PENDING[@]}"}; do
                [[ -e "$f" ]] || renamed+=("docker/.env.bak-$STAMP-write-${f##*.bak-write-}")
            done
            (( ${#renamed[@]} == 0 )) || err "Unfinished copies already renamed (not deleted): ${renamed[*]}"
            if (( ${#STOPPED[@]} + ${#STOP_FAILED[@]} == 0 )) && [[ -z "$STOPPING" ]]; then
                err "No service was stopped."
            else
                (( ${#STOPPED[@]} == 0 )) || err "Stopped: ${STOPPED[*]}"
                (( ${#STOP_FAILED[@]} == 0 )) || err "Could not be stopped: ${STOP_FAILED[*]}"
                [[ -z "$STOPPING" ]] || err "Being stopped at that moment (check with docker ps): $STOPPING"
                err "Start the services again with: bash scripts/start-all.sh (it starts what a boot starts)"
            fi
            err "To reset, run this again: bash scripts/reset-secrets.sh" ;;
        delete)
            for f in ${SECRETS[@]+"${SECRETS[@]}"}; do
                if [[ -e "$f" || -L "$f" ]]; then left+=("$f"); else gone+=("$f"); fi
            done
            echo "" >&2
            err "The reset stopped while deleting the secrets."
            (( ${#gone[@]} == 0 )) || err "Already deleted: ${gone[*]}"
            (( ${#left[@]} == 0 )) || err "Still there: ${left[*]}"
            [[ -z "$ENV_BACKUP" ]] || err "The copy of the old docker/.env: $ENV_BACKUP"
            err "Run this again to finish: bash scripts/reset-secrets.sh" ;;
    esac
}
trap ended_early EXIT

# Without Docker the stacks stay up with the old secrets: ask it before anything else.
if ! type -P docker >/dev/null; then
    err "docker was not found on PATH, so the services can't be stopped."
    exit 1
fi
if ! docker ps -q >/dev/null; then
    err "Docker can't be reached (see above), so the services can't be stopped."
    err "Check that it runs and that this user may use it, then run this again."
    exit 1
fi

echo ""
warn "This will stop ALL services (including the GPU loadout) and delete docker/.env."
warn "Run init-secrets.sh again afterwards to generate fresh secrets."
# Copies kept by a write of docker/.env that did not finish (env_file_write; loadout-manager
# keeps its own in docker/env-pending/). Left under that name, the next init-secrets.sh would
# offer to restore the old secrets from them.
for f in docker/.env.bak-write-* docker/env-pending/.env.bak-write-*; do
    [[ -f "$f" ]] && PENDING+=("$f")
done
if (( ${#PENDING[@]} > 0 )); then
    warn "A write of docker/.env did not finish. These copies of it will be renamed, not deleted:"
    printf '      %s\n' "${PENDING[@]}"
fi
echo ""
read -rp "Continue? [y/N] " CONFIRM
[[ "${CONFIRM,,}" != "y" ]] && { PHASE=finished; echo "Aborted."; exit 0; }
echo ""

# ── 1. Stop all compose stacks ───────────────────────────────────────────────
# Every stack is its own compose project (the `name:` in each file), so each one
# gets its own `down`. `--profile '*'` also covers the services behind profiles:
# without it a plain `down` leaves vllm-4gpu, kohya, comfyui ... running (#134).
# Errors are shown, not hidden; the remaining stacks are still stopped.
PHASE=stop
echo "Stopping services (a stack that is not down after $STOP_LIMIT s ends the reset, with nothing deleted)..."
for f in docker/compose.webui.yml \
          docker/compose.agentic.yml \
          docker/compose.codegen.yml \
          docker/compose.voice.yml \
          docker/compose.training.yml \
          docker/compose.studio.yml \
          docker/compose.inference.yml \
          docker/compose.loadout.yml \
          docker/compose.caddy.yml \
          docker/compose.auth.yml \
          docker/compose.monitoring.yml \
          docker/compose.storage.yml; do
    if [[ -f "$f" ]]; then
        STOPPING=$f
        rc=0
        DOCKER_LIMIT=$STOP_LIMIT docker compose -f "$f" --profile '*' down || rc=$?
        case $rc in
            0) log "stopped $f"; STOPPED+=("$f") ;;
            129|130|143) exit "$rc" ;;      # docker was interrupted: so is the reset
            *) err "could not stop $f"; STOP_FAILED+=("$f") ;;
        esac
        STOPPING=""
    fi
done
# One stack that fails is reported and the reset goes on. A Docker that stopped
# nothing, or no longer answers, must not lead to the deletion.
if (( ${#STOP_FAILED[@]} > 0 )); then
    if (( ${#STOPPED[@]} == 0 )); then
        err "No stack could be stopped (see the errors above)."
        exit 1
    fi
    if ! docker ps -q >/dev/null; then
        err "Docker can no longer be reached (see above)."
        exit 1
    fi
fi
echo ""

# ── 2. Delete secret files ────────────────────────────────────────────────────
# Compose files use ${VAR} references and never need restoring.
# Only docker/.env, configs/authentik/.env, and the two rendered config files
# need to be removed.

# First the copy of docker/.env: until it is complete, nothing else is touched. It
# holds keys no script can regenerate (AUTHENTIK_TOKEN, HUGGINGFACE_TOKEN,
# GHCR_TOKEN, VLLM_TAG ...).
STAMP=$(date +%Y%m%d-%H%M%S)
if [[ -f docker/.env ]]; then
    # a name no earlier run used: an early end removes this copy and no other
    ENV_BACKUP="docker/.env.bak-$STAMP"
    [[ ! -e "$ENV_BACKUP" ]] || ENV_BACKUP="$ENV_BACKUP-$$"
    if ! ( umask 077; cp -p docker/.env "$ENV_BACKUP" && chmod 600 "$ENV_BACKUP" \
            && cmp -s docker/.env "$ENV_BACKUP" ); then
        err "Could not make a complete copy of docker/.env. If the disk is full, free space, then run this again."
        exit 1
    fi
fi
# Renamed before docker/.env is removed: a copy may be the only complete version of it.
for f in ${PENDING[@]+"${PENDING[@]}"}; do
    kept="docker/.env.bak-$STAMP-write-${f##*.bak-write-}"
    mv "$f" "$kept"
    log "$f renamed to $kept (holds secrets - delete it once nothing needs it)"
done

for f in docker/.env configs/authentik/.env configs/postgres/init.sql configs/postgres/.init.sql.* \
         configs/searxng/settings.yml configs/searxng/settings.yml.tmp.*; do
    [[ -e "$f" || -L "$f" ]] && SECRETS+=("$f")
done
PHASE=delete

echo "Removing docker/.env..."
if [[ -n "$ENV_BACKUP" ]]; then
    rm docker/.env
    log "docker/.env removed (copy kept at $ENV_BACKUP - delete it once nothing needs it)"
else
    warn "docker/.env not found — nothing to remove"
fi

echo "Removing configs/authentik/.env..."
if [[ -f configs/authentik/.env ]]; then
    rm configs/authentik/.env
    log "configs/authentik/.env removed"
else
    warn "configs/authentik/.env not found — nothing to remove"
fi

# remove_rendered <how to render it again> <file> [more files]: names what is left over.
NOT_REMOVED=()
remove_rendered() {
    local again=$1 f left=()
    shift
    # One at a time, going by what rm says: in a folder this user can't look into, a file
    # that is still there doesn't seem to exist.
    for f in "$@"; do
        [[ "$f" != *'.*' ]] || continue     # a pattern that matched nothing
        rm -f -- "$f" || left+=("$f")
    done
    if (( ${#left[@]} == 0 )); then
        log "$1 removed (re-render: $again)"
        return
    fi
    err "could not remove ${left[*]} (see above; it may belong to another user)"
    NOT_REMOVED+=("${left[@]}")
}

echo "Removing rendered configs/postgres/init.sql..."
# init-secrets.sh renders it from configs/postgres/init.sql.template on the next run.
remove_rendered "bash scripts/init-secrets.sh" configs/postgres/init.sql configs/postgres/.init.sql.*

echo "Removing generated configs/searxng/settings.yml..."
remove_rendered "bash scripts/init-secrets.sh --render-searxng" configs/searxng/settings.yml configs/searxng/settings.yml.tmp.*

# ── 3. Done ───────────────────────────────────────────────────────────────────
PHASE=finished
echo ""
if (( ${#NOT_REMOVED[@]} > 0 )); then
    err "Reset NOT complete. These are still there and may hold old secrets:"
    printf '      %s\n' "${NOT_REMOVED[@]}" >&2
    err "Delete them before you run init-secrets.sh:"
    for f in "${NOT_REMOVED[@]}"; do
        # Docker makes an empty folder when it mounts a file that isn't there.
        if [[ -d "$f" && ! -L "$f" ]]; then how="sudo rmdir"; else how="sudo rm -f"; fi
        err "  $how $(printf '%q' "$REPO_ROOT/$f")"
    done
else
    echo "Reset complete."
fi
echo ""
if (( ${#STOP_FAILED[@]} > 0 )); then
    warn "Some stacks did not stop cleanly: ${STOP_FAILED[*]}"
    warn "Check them with: docker ps"
    echo ""
fi
echo "Note: /data/ volumes are untouched."
echo "If Postgres or MinIO already initialised with the old secrets,"
echo "you may need to wipe their volumes before re-deploying."
echo "Docker prefixes each volume with its compose project name:"
echo ""
# <compose file>:<volume> pairs that hold data initialised with a secret
# (Postgres roles, Dify DB, Grafana admin) plus the vector and metrics stores
# the original note listed. The prefix is the file's own `name:`.
VOLUME_SPECS="compose.storage.yml:postgres-data compose.storage.yml:qdrant-data compose.agentic.yml:dify-db-data compose.monitoring.yml:grafana-data compose.monitoring.yml:prometheus-data"
# `timeout` itself, not the wrapper above: with the secrets already deleted, a hung
# Docker only means the usual names are listed instead.
if existing_volumes=$(timeout --foreground -k 5 "$DOCKER_LIMIT" docker volume ls --format '{{.Name}}' 2>/dev/null); then
    vols=""
    for spec in $VOLUME_SPECS; do
        file="docker/${spec%%:*}"
        project=$(sed -n 's/^name:[[:space:]]*//p' "$file" 2>/dev/null | head -n1)
        [[ -n "$project" ]] || continue
        name="${project}_${spec#*:}"
        grep -qx -- "$name" <<< "$existing_volumes" && vols="$vols $name"
    done
    if [[ -n "$vols" ]]; then
        echo "  docker volume rm$vols"
    else
        echo "  (none of the data volumes exist - nothing to remove)"
    fi
else
    warn "docker volume ls failed; listing the usual suspects"
    vols=""
    for spec in $VOLUME_SPECS; do
        project=$(sed -n 's/^name:[[:space:]]*//p' "docker/${spec%%:*}" 2>/dev/null | head -n1)
        [[ -n "$project" ]] && vols="$vols ${project}_${spec#*:}"
    done
    echo "  docker volume rm$vols"
fi
echo "  sudo rm -rf /data/minio /data/authentik"
echo ""
echo "Next steps:"
echo "  bash scripts/init-secrets.sh"
echo "  bash scripts/deploy-all.sh"
echo ""
if [[ -n "$ENV_BACKUP" ]] && (( ${#NOT_REMOVED[@]} == 0 )); then
    echo "The old docker/.env is kept as $ENV_BACKUP. init-secrets.sh does not read it:"
    echo "once it has run, copy over the keys it can't make (HUGGINGFACE_TOKEN, AUTHENTIK_TOKEN ...),"
    echo "then you can delete the copy."
    echo ""
fi
(( ${#NOT_REMOVED[@]} == 0 )) || exit 1
