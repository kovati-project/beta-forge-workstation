#!/usr/bin/env bash
# Consolidate the workstation onto ONE repo checkout (#281).
#
# The host runs from the git checkout
#   /srv/src/src/beta-workstation   (= /home/kasemo/share/src/beta-workstation)
# which the systemd units, the loadout-manager (HOST_COMPOSE_DIR) and
# sync-and-deploy.ps1 use, and which is updated with `git pull`. Older copies that
# nothing should use any more:
#   /home/kasemo/ai-workstation-project  a June 2026 copy, not a git repo
#   /home/kasemo/ai-workstation          the old sync-and-deploy.ps1 target
#
# Default: report only, change nothing.
#   bash scripts/host-consolidate-checkouts.sh                 # report
#   bash scripts/host-consolidate-checkouts.sh --apply         # archive + remove stale copies
#   bash scripts/host-consolidate-checkouts.sh --switch-main   # also put the checkout on main
#
# Run as kasemo (the owner of the checkout and of the stale copies), NOT with sudo.
# --apply writes ~/stale-checkouts/<name>-<time>.tar.gz (mode 600: the copies hold a
# docker/.env) before it deletes a copy. A copy that a container uses, running or
# stopped, is kept, and the exit status is then 1. --switch-main refuses if tracked
# files are modified; untracked files are listed and left alone.
set -euo pipefail

CANONICAL="${WORKSTATION_REPO_DIR:-/srv/src/src/beta-workstation}"
read -r -a STALE <<<"${STALE_CHECKOUTS:-/home/kasemo/ai-workstation-project /home/kasemo/ai-workstation}"
ARCHIVE_DIR="$HOME/stale-checkouts"
APPLY=false
SWITCH_MAIN=false

indent() { sed 's/^/     /'; }

for arg in "$@"; do
    case "$arg" in
        --apply)       APPLY=true ;;
        --switch-main) SWITCH_MAIN=true; APPLY=true ;;
        -h|--help)     sed -n '2,21p' "$0"; exit 0 ;;
        *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
done

if [[ $EUID -eq 0 ]]; then
    echo "Do not run this with sudo: run it as the owner of $CANONICAL." >&2
    exit 1
fi

echo "== Canonical checkout: $CANONICAL"
if [[ ! -d "$CANONICAL/.git" ]]; then
    echo "   not a git checkout; stopping." >&2
    exit 1
fi
cd "$CANONICAL"
branch=$(git rev-parse --abbrev-ref HEAD)
echo "   branch:   $branch"
echo "   HEAD:     $(git log -1 --format='%h %ci %s')"
echo "   upstream: $(git rev-parse --abbrev-ref '@{u}' 2>/dev/null || echo '(none: git pull will fail)')"
tracked=$(git status --porcelain --untracked-files=no)
untracked=$(git status --porcelain | grep '^??' || true)
if [[ -n "$tracked" ]]; then
    echo "   modified tracked files:"; indent <<<"$tracked"
fi
if [[ -n "$untracked" ]]; then
    echo "   untracked (not ignored) files, left alone:"; indent <<<"$untracked"
fi

echo
echo "== Stale copies"
found=()
for d in "${STALE[@]}"; do
    if [[ -e "$d" ]]; then
        found+=("$d")
        echo "   $d  ($(du -sh "$d" 2>/dev/null | cut -f1), $(find "$d" -maxdepth 0 -printf '%TY-%Tm-%Td'))"
    else
        echo "   $d  (absent)"
    fi
done

# "name state directory" for every directory a container was started from or mounts,
# stopped containers too: they need it when they start again.
CONTAINER_DIRS=""
CONTAINERS_READ=false
# shellcheck disable=SC2016  # a Go template
DIRS_FORMAT='{{$c := .}}{{with index .Config.Labels "com.docker.compose.project.working_dir"}}{{$c.Name}} {{$c.State.Status}} {{.}}{{println}}{{end}}{{range .Mounts}}{{$c.Name}} {{$c.State.Status}} {{.Source}}{{println}}{{end}}'
read_container_dirs() {
    local ids
    ids=$(docker ps -aq) || return 1
    # shellcheck disable=SC2086  # one argument per ID
    [[ -z "$ids" ]] || CONTAINER_DIRS=$(docker inspect --type container --format "$DIRS_FORMAT" $ids) || return 1
    CONTAINERS_READ=true
}

# users_of <directory>: the containers that use it or something below it. For a link,
# only those that name the link: removing it leaves the target alone.
users_of() {
    local name state dir used given="${1%/}" real
    real=$given
    [[ -L "$given" ]] || real=$(readlink -f -- "$given")
    while read -r name state dir; do
        [[ -n "$dir" ]] || continue
        used=$(readlink -f -- "$dir" || true)
        if [[ "$dir/" == "$given"/* || "$dir/" == "$real"/* ]] || { [[ ! -L "$given" ]] && [[ "$used/" == "$real"/* ]]; }; then
            echo "${name#/} ($state)"
        fi
    done <<<"$CONTAINER_DIRS" | sort -u
}

echo
echo "== Containers started from another directory"
if ! command -v docker >/dev/null 2>&1; then
    echo "   docker not available"
elif ! ps_out=$(docker ps --format '{{.Names}} {{.Label "com.docker.compose.project.working_dir"}}' 2>&1); then
    echo "   docker ps failed: $ps_out"
else
    others=$(awk -v c="$CANONICAL" -v s="/home/kasemo/share/src/beta-workstation" \
        '$2 != "" && index($2, c) != 1 && index($2, s) != 1' <<<"$ps_out")
    if [[ -n "$others" ]]; then indent <<<"$others"; else echo "   none"; fi
    read_container_dirs || echo "   the containers' folders could not be read (see above)"
fi

if $CONTAINERS_READ; then
    echo
    echo "== Stale copies that a container uses (--apply keeps them)"
    none=true
    for d in ${found[@]+"${found[@]}"}; do
        users=$(users_of "$d")
        [[ -n "$users" ]] || continue
        none=false
        echo "   $d:"; indent <<<"$users"
    done
    if $none; then echo "   none"; fi
fi

if ! $APPLY; then
    echo
    echo "Report only. Re-run with --apply to archive and remove the stale copies,"
    echo "or --switch-main to do that and put $CANONICAL on main."
    exit 0
fi

# Refuse --switch-main before anything is archived or removed, not after.
if $SWITCH_MAIN && [[ "$branch" != "main" && -n "$tracked" ]]; then
    echo
    echo "Tracked files are modified in $CANONICAL; commit or discard them, then re-run." >&2
    echo "Nothing was archived or removed." >&2
    exit 1
fi

# Without the list, a copy that a container still mounts would be deleted.
if ! $CONTAINERS_READ; then
    echo
    echo "Cannot tell which copies containers use, because docker gave no answer (see above)." >&2
    echo "Nothing was archived or removed." >&2
    exit 1
fi

echo
kept=()
for d in ${found[@]+"${found[@]}"}; do
    users=$(users_of "$d")
    if [[ -n "$users" ]] && [[ -L "$d" || "$(readlink -f "$d")" != "$(readlink -f "$CANONICAL")" ]]; then
        echo "   keeping $d: used by ${users//$'\n'/, }" >&2
        kept+=("$d")
        continue
    fi
    if [[ -L "$d" ]]; then
        echo "   $d is a symlink; removing the link only"
        rm -- "$d"
        continue
    fi
    if [[ "$(readlink -f "$d")" == "$(readlink -f "$CANONICAL")" ]]; then
        echo "   $d is the canonical checkout; skipping" >&2
        continue
    fi
    if [[ "$(readlink -f "$CANONICAL")" == "$(readlink -f "$d")"/* ]]; then
        echo "   $d contains the canonical checkout; skipping" >&2
        continue
    fi
    mkdir -p "$ARCHIVE_DIR"
    chmod 700 "$ARCHIVE_DIR"
    out="$ARCHIVE_DIR/$(basename "$d")-$(date +%Y%m%d-%H%M%S).tar.gz"
    echo "   archiving $d -> $out"
    (umask 077; tar -czf "$out" -C "$(dirname "$d")" "$(basename "$d")")
    tar -tzf "$out" >/dev/null
    echo "   removing $d"
    rm -rf -- "$d"
done

if $SWITCH_MAIN && [[ "$branch" != "main" ]]; then
    echo
    echo "== Switching $CANONICAL from $branch to main"
    git fetch origin
    git switch main
    git pull --ff-only
    echo "   now at $(git log -1 --format='%h %s')"
    echo "   The running containers are unchanged; apply main with: bash scripts/update.sh"
fi

echo
if (( ${#kept[@]} )); then
    echo "Not finished: ${#kept[@]} stale copy(s) kept, because a container uses them. Start those services from" >&2
    echo "$CANONICAL, or remove the containers if they are no longer needed, then run this again." >&2
    exit 1
fi
echo "Done."
