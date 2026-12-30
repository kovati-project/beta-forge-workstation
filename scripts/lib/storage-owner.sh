# shellcheck shell=bash
# Owners under /data for the setup-storage*.sh scripts and pull-voice-models.sh
# (source it; it only defines functions). List parents first.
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
#     The command uses -execdir: chown gets each name from inside its folder. GNU
#     find refuses that, and changes nothing, if its PATH has a relative entry.

own_dirs() {
    local owner=$1
    shift
    # -h: should a DIR have become a link since find saw it, the link is not followed
    sudo find "$@" -maxdepth 0 -type d -uid 0 -exec chown -h "$owner" {} +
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
