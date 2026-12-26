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
# docker/.env) before it deletes a copy. A copy that a container (running or stopped) or
# a Docker volume uses is kept, and the exit status is then 1. If that can't be checked,
# nothing is removed. --switch-main refuses if tracked files are modified; untracked
# files are listed and left alone.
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
        -h|--help)     sed -n '2,22p' "$0"; exit 0 ;;
        *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
done

if [[ $EUID -eq 0 ]]; then
    echo "Do not run this with sudo: run it as the owner of $CANONICAL." >&2
    exit 1
fi

# The real path of each entry, except that an entry which is a link stays that link. With
# a slash at the end it would pass for a folder, and `rm -rf` would empty its target.
for i in "${!STALE[@]}"; do
    d=$(sed 's:/*$::' <<<"${STALE[i]}")
    case "${d##*/}" in
        ""|.|..) STALE[i]=$(realpath -m -- "${d:-/}") ;;
        *) near=$(realpath -m -- "$(dirname -- "$d")"); STALE[i]="${near%/}/${d##*/}" ;;
    esac
done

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

# What containers use, one "name (state)<TAB>path" per line: the compose folder, compose
# and env files, mounts, and the folders that volumes point at. Stopped containers too:
# they need these when they start again. Each path is walked one step at a time, and every
# folder, file and link on the way is listed by its real path.
USED_PATHS=""
CONTAINERS_READ=false
declare -A SEEN=()

add_used() { # add_used <who> <path>; 1 when the path can't be followed
    local who=$1 rest=$2 at="" name target links=0
    [[ "$rest" == /* ]] || return 0
    while [[ -n "$rest" ]]; do
        name=${rest%%/*}
        if [[ "$rest" == */* ]]; then rest=${rest#*/}; else rest=""; fi
        case "$name" in
            ""|.) continue ;;
            ..) at=${at%/*}; continue ;;
        esac
        if [[ -d "$at/" && ! -x "$at/" ]]; then
            echo "   $who: cannot look into $at, on the way to $2" >&2
            return 1
        fi
        if [[ -z "${SEEN["$who|$at/$name"]:-}" ]]; then
            SEEN["$who|$at/$name"]=1
            USED_PATHS+="$who"$'\t'"$at/$name"$'\n'
        fi
        if [[ -L "$at/$name" ]]; then
            links=$((links + 1))
            if (( links > 40 )) || ! target=$(readlink -- "$at/$name"); then
                echo "   $who: cannot follow the link $at/$name" >&2
                return 1
            fi
            if [[ "$target" == /* ]]; then at=""; fi
            rest="$target/$rest"
        else
            at="$at/$name"
        fi
    done
}

read_used_paths() {
    # shellcheck disable=SC2016  # Go templates
    local ids volumes out name state path part parts who \
        label='{{with index .Config.Labels "com.docker.compose.project.%s"}}{{$c.Name}} {{$c.State.Status}} {{.}}{{println}}{{end}}' \
        mounts='{{range .Mounts}}{{if or (ne .Type "volume") (ne .Driver "local")}}{{$c.Name}} {{$c.State.Status}} {{.Source}}{{println}}{{end}}{{end}}' \
        format='{{$c := .}}' key
    for key in working_dir config_files environment_file; do format+=${label/\%s/$key}; done
    format+=$mounts
    ids=$(docker ps -aq) || return 1
    if [[ -n "$ids" ]]; then
        # shellcheck disable=SC2086  # one argument per ID
        out=$(docker inspect --type container --format "$format" $ids) || return 1
        while read -r name state path; do
            [[ -n "$path" ]] || continue
            who="${name#/} ($state)"
            add_used "$who" "$path" || return 1
            [[ "$path" == *,* ]] || continue
            IFS=, read -r -a parts <<<"$path"      # several compose files
            for part in "${parts[@]}"; do add_used "$who" "$part" || return 1; done
        done <<<"$out"
    fi
    volumes=$(docker volume ls -q) || return 1
    if [[ -n "$volumes" ]]; then
        # shellcheck disable=SC2086,SC2016
        out=$(docker volume inspect --format '{{.Name}} {{with index .Options "device"}}{{.}}{{end}}' $volumes) || return 1
        while read -r name path; do
            [[ -n "$path" ]] || continue
            add_used "volume $name" "$path" || return 1
        done <<<"$out"
    fi
    CONTAINERS_READ=true
}

# users_of <copy>: what uses it or something in it. For a link, only what goes through
# the link: removing it leaves the target alone. -ef finds a copy that is mounted elsewhere.
users_of() {
    local who path
    while IFS=$'\t' read -r who path; do
        if [[ "$path" == "$1" || ( ! -L "$1" && "$path" -ef "$1" ) ]]; then echo "$who"; fi
    done <<<"$USED_PATHS" | sort -u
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
    if (( ${#found[@]} )); then
        read_used_paths || echo "   the folders that containers use could not be read (see above)"
    fi
fi

# Decided for all copies before anything is removed. A copy inside one that is kept is
# kept with it.
kept=()
if $CONTAINERS_READ; then
    echo
    echo "== Stale copies in use by a container or volume (--apply keeps them)"
    canonical_real=$(realpath -m -- "$CANONICAL")
    for d in "${found[@]}"; do
        # skipped below, whoever uses it
        if [[ ! -L "$d" && "$canonical_real/" == "$(realpath -m -- "$d")"/* ]]; then continue; fi
        users=$(users_of "$d")
        [[ -n "$users" ]] || continue
        kept+=("$d")
        echo "   $d:"; indent <<<"$users"
    done
    if (( ${#kept[@]} == 0 )); then echo "   none"; fi
fi
is_kept() {
    local k
    for k in ${kept[@]+"${kept[@]}"}; do
        if [[ "$1/" == "$k"/* ]]; then return 0; fi
    done
    return 1
}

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
if (( ${#found[@]} )) && ! $CONTAINERS_READ; then
    echo
    echo "Cannot tell which copies containers use (see above)." >&2
    echo "Nothing was archived or removed, and no branch was switched." >&2
    exit 1
fi

echo
for d in ${found[@]+"${found[@]}"}; do
    [[ -e "$d" || -L "$d" ]] || continue  # it was inside a copy that is removed now
    if is_kept "$d"; then
        echo "   keeping $d: in use (see above)" >&2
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
    echo "Not finished: ${#kept[@]} stale copy(s) kept, because they are in use (see above). Start those" >&2
    echo "services from $CANONICAL, or remove the containers and volumes that are no longer" >&2
    echo "needed, then run this again." >&2
    exit 1
fi
echo "Done."
