# shellcheck shell=bash
# Owners under /data for the setup-storage*.sh scripts (source it; it only defines a
# function).
#
# own_dirs UID:GID DIR...
#     Gives each DIR that still belongs to root to UID:GID: one this run has just
#     made, or one that an interrupted run, docker (a bind mount source) or an earlier
#     sudo command left behind. Never recursive: a DIR with another owner stays (a
#     container's, such as Piper's), and so does all that is inside any of them.
#     Then, if root owns something directly inside a DIR, prints the command that
#     takes it over. A DIR that is a link is not followed. List parents first.

own_dirs() {
    local owner=$1 dir found=()
    shift
    sudo find "$@" -maxdepth 0 -type d -uid 0 -exec chown "$owner" {} +
    for dir in "$@"; do
        # the command for a folder covers the folders in it
        [[ ${#found[@]} -gt 0 && $dir == "${found[-1]}"/* ]] && continue
        [ -z "$(sudo find "$dir" -mindepth 1 -maxdepth 1 -uid 0 -print -quit)" ] || found+=("$dir")
    done
    [ ${#found[@]} -gt 0 ] || return 0
    echo ""
    echo "NOTE: root owns files or folders in ${found[*]}"
    echo "(made by a container or a sudo command). Their owner is left as it is. To change or"
    echo "delete them as yourself, this gives you what root owns there, and nothing else:"
    echo "  sudo find ${found[*]} -user root -exec chown -h $owner {} +"
    echo ""
}
