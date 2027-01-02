# shellcheck shell=bash
# Owners under /data for the setup-storage*.sh scripts, setup-phase08.sh and
# pull-voice-models.sh (source it; it only defines functions). List parents first.
# checkout_root_note is for update.sh and deploy-ui.sh, which refuse to run as root.
#
# run_owner
#     Prints the UID:GID that folders are made for: the user of this run; for root,
#     the one who called sudo, else root. SUDO_UID and SUDO_GID count only for root:
#     without root they name whoever ran `sudo -u`.
#
# own_dirs UID:GID DIR...
#     Gives each DIR that still belongs to root to UID:GID: one this run has just
#     made, or one that an interrupted run, docker (a bind mount source) or an earlier
#     sudo command left behind. Never recursive: a DIR with another owner stays (a
#     container's, such as Piper's), and so does all that is inside any of them.
#     Then root_note for the DIRs.
#
# root_note UID:GID WHY DIR...
#     Names the DIRs that hold a file or folder of root, at any depth, and prints the
#     command that gives it to UID:GID. It only reads, and follows no link. A DIR
#     listed below another one is searched and named on its own, not as part of it.
#
# checkout_root_note DIR
#     Says to run as the owner of the checkout DIR, and prints the command that gives
#     that user what root owns in it (left by an earlier sudo run). It only reads.
#
# own_dirs and the printed command use -execdir: chown gets each name from inside
# its folder. GNU find refuses that, and changes nothing, if its PATH has a
# relative entry.

run_owner() {
    local uid gid
    uid=$(id -u)
    gid=$(id -g)
    if [ "$uid" = 0 ] && [[ ${SUDO_UID-} =~ ^[1-9][0-9]*$ && ${SUDO_GID-} =~ ^[0-9]+$ ]]; then
        uid=$SUDO_UID
        gid=$SUDO_GID
    fi
    echo "$uid:$gid"
}

own_dirs() {
    local owner=$1
    shift
    # setup-storage-phase04.sh and -phase07.sh pass on SUDO_UID:SUDO_GID whoever
    # runs them
    [ "$(id -u)" = 0 ] || [ "$owner" != "${SUDO_UID-}:${SUDO_GID-}" ] || owner=$(run_owner)
    # -h: should a DIR have become a link since find saw it, the link is not followed
    sudo find "$@" -maxdepth 0 -type d -uid 0 -execdir chown -h "$owner" {} +
    root_note "$owner" "To change or delete them as yourself, this gives you what root owns there:" "$@"
}

root_note() {
    local owner=$1 why=$2 dir other hit failed skip found=() unchecked=()
    shift 2
    for dir in "$@"; do
        skip=()
        for other in "$@"; do
            [[ $other != "$dir"/* ]] || skip+=(-o -path "$other")
        done
        # a folder listed below this one has its own turn
        [ ${#skip[@]} -eq 0 ] || skip=('(' "${skip[@]:1}" ')' -prune -o)
        failed=""
        hit=$(sudo find "$dir" -mindepth 1 "${skip[@]}" -uid 0 -print -quit) || failed=1
        if [ -n "$hit" ]; then
            found+=("$dir")
        elif [ -n "$failed" ]; then
            unchecked+=("$dir")
        fi
    done
    if [ ${#unchecked[@]} -gt 0 ]; then
        echo "NOTE: could not check ${unchecked[*]} for files of root."
        echo ""
    fi
    if [ ${#found[@]} -gt 0 ]; then
        echo "NOTE: root owns files or folders in ${found[*]}"
        echo "(made by a container or a sudo command). Their owner is left as it is."
        echo "$why"
        echo "  sudo find ${found[*]} -user root -execdir chown -h $owner {} +"
        echo ""
    fi
}

checkout_root_note() {
    local dir owner
    dir=$(cd "$1" && pwd -P)   # find does not enter a starting point that is a link
    # The owner of the folder, not who called sudo: that may be another administrator.
    owner=$(stat -c %U "$dir" 2>/dev/null) || owner=""
    [[ "$owner" != UNKNOWN ]] || owner=$(stat -c %u "$dir")   # an account without a name
    [[ -n "$owner" && "$owner" != root ]] || owner=${SUDO_USER-}
    [[ -n "$owner" && "$owner" != root ]] || owner=kasemo
    echo "Run this as your own user ($owner), not as root and not with sudo."
    echo "After an earlier run with sudo, files in the checkout can belong to root (git then"
    echo "fails with \"Permission denied\"). This gives them back, and touches nothing else:"
    printf '  sudo find %q -user root -execdir chown -h %q: {} +\n' "$dir" "$owner"
}
