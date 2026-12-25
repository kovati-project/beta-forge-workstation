#!/usr/bin/env bash
# Shared helper: keep the NVIDIA kernel module flavour (open or proprietary) when
# a driver package is installed (#490). Installing the unsuffixed
# nvidia-driver-<n> over an -open driver replaces it, and Blackwell and newer
# GPUs do not work with the proprietary modules.
#
# Used by scripts/update-system.sh, scripts/deploy-phase02.sh and
# configs/drivers/install-nvidia.sh. Only reads the host; installs nothing. Safe
# under `set -euo pipefail`. The caller defines log_warn and log_error.
#
# Usage: source "$REPO_ROOT/scripts/lib/nvidia-driver.sh"
#   install scripts:   nvidia_resolve_install <branch>
#   update-system.sh:  nvidia_detect_installed; nvidia_scan_gpus;
#                      nvidia_choose_package <branch> <want> <listed>

# How the messages spell the flavour override; a caller with options sets its own.
NV_HINT_OPEN="DRIVER_FLAVOUR=open"
NV_HINT_PROPRIETARY="DRIVER_FLAVOUR=proprietary"

# NVIDIA kernel module flavour: open or proprietary. Paths overridable for tests.
NVIDIA_PROC_VERSION="${NVIDIA_PROC_VERSION:-/proc/driver/nvidia/version}"
NVIDIA_PCI_DIR="${NVIDIA_PCI_DIR:-/sys/bus/pci/devices}"

# Which flavour is installed. Sets:
#   NV_FLAVOUR  open | proprietary | mixed | "" (nothing found)
#   NV_SOURCE   what said so, for messages
#   NV_LOADED   flavour of the loaded module, or ""
#   NV_BRANCH   highest installed branch of that flavour, or ""
#   NV_SERVER   "-server" if that package is a server build, else ""
#   NV_INSTALLED_BRANCH  highest installed branch of either flavour, from the
#               package names or versions, else the loaded module's, or ""
# Returns 1, having said why, when dpkg-query fails: "cannot tell" is not
# "nothing installed".
# The nvidia-driver-* (or nvidia-open) metapackages decide; a headless install
# has only dkms/headless packages; then the loaded module, which also breaks a
# tie. linux-modules-nvidia-* counts only when there is nothing else and one of
# them is -open: old kernels' modules of the other flavour stay installed after
# a change, so with both it is "mixed".
nvidia_detect_installed() {
    local listing installed names="" tier name line version rc=0
    local open_re='-open(-dkms)?$|^nvidia-open(-[0-9]+)?$'
    NV_FLAVOUR="" NV_SOURCE="" NV_LOADED="" NV_BRANCH="" NV_SERVER=""
    NV_INSTALLED_BRANCH=""
    local loaded_branch=""

    if line=$(grep -m1 '^NVRM version:' "$NVIDIA_PROC_VERSION" 2>/dev/null); then
        case "$line" in
            *"Open Kernel Module"*) NV_LOADED=open ;;
            *"Kernel Module"*) NV_LOADED=proprietary ;;
        esac
        [[ "$line" =~ [[:space:]]([0-9]{3,})\.[0-9] ]] && loaded_branch=${BASH_REMATCH[1]}
    fi

    # Second status letter: every state with files on disk, so a half-done install
    # (a failed DKMS build leaves iF / iU) still counts. Not "n" (not installed)
    # or "c" (only config files left).
    # Exit 1 means a pattern matched nothing. Its messages are kept for the error
    # below. A two-line warning's continuation (" missing 'Description' field")
    # passes for a status line, so awk also requires a package name it asked for.
    listing=$(dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' 'nvidia-*' 'linux-modules-nvidia-*' 2>&1) || rc=$?
    if [ "$rc" -gt 1 ]; then
        log_error "dpkg-query failed (exit $rc): cannot tell which NVIDIA driver is installed. Nothing was changed."
        tail -n 5 <<< "$listing" | sed 's/^/    /' >&2
        return 1
    fi
    listing=$(awk '$1 ~ /^.[iUFHWt]/ && $2 ~ /^(nvidia|linux-modules-nvidia)-/ {print $2, $3}' <<< "$listing")
    installed=$(awk '{print $1}' <<< "$listing")
    for tier in \
        '^nvidia-(driver-[0-9]+(-server)?(-open)?|open(-[0-9]+)?)$' \
        '^nvidia-((headless(-no-dkms)?|dkms)-[0-9]+(-server)?(-open)?|kernel(-open)?-dkms)$'; do
        names=$(grep -E -- "$tier" <<< "$installed") || true
        [ -z "$names" ] || break
    done
    if [ -z "$names" ] && [ -z "$NV_LOADED" ]; then
        names=$(grep -E '^linux-modules-nvidia-' <<< "$installed") || true
        if grep -Eq -- '-open-' <<< "$names"; then
            # Drop the kernel suffix, so these read like the other packages.
            names=$(sed -E 's/-open-.*/-open/' <<< "$names" | LC_ALL=C sort -u)
        else
            names=""
        fi
    fi

    # nvidia-open and nvidia-kernel-*dkms carry the branch only in their version.
    for name in $names; do
        if [[ "$name" =~ -([0-9]+)(-server)?(-open)?$ ]] \
            && (( BASH_REMATCH[1] > ${NV_INSTALLED_BRANCH:-0} )); then
            NV_INSTALLED_BRANCH=${BASH_REMATCH[1]}
        fi
        version=$(awk -v n="$name" '$1 == n {print $2; exit}' <<< "$listing")
        if [[ "$version" =~ ^([0-9]+:)?([0-9]{3,})\. ]] \
            && (( BASH_REMATCH[2] > ${NV_INSTALLED_BRANCH:-0} )); then
            NV_INSTALLED_BRANCH=${BASH_REMATCH[2]}
        fi
    done
    NV_INSTALLED_BRANCH=${NV_INSTALLED_BRANCH:-$loaded_branch}

    if [ -z "$names" ]; then
        NV_FLAVOUR=$NV_LOADED
        [ -z "$NV_LOADED" ] || NV_SOURCE="loaded kernel module"
        return 0
    fi
    NV_SOURCE="installed: $(echo $names)"
    if ! grep -Eq -- "$open_re" <<< "$names"; then
        NV_FLAVOUR=proprietary
    elif ! grep -Evq -- "$open_re" <<< "$names"; then
        NV_FLAVOUR=open
    else
        NV_FLAVOUR=${NV_LOADED:-mixed}
        case "$NV_FLAVOUR" in
            open) names=$(grep -E -- "$open_re" <<< "$names") ;;
            proprietary) names=$(grep -Ev -- "$open_re" <<< "$names") ;;
        esac
    fi
    for name in $names; do
        [[ "$name" =~ -([0-9]+)(-server)?(-open)?$ ]] || continue
        if (( BASH_REMATCH[1] > ${NV_BRANCH:-0} )); then
            NV_BRANCH=${BASH_REMATCH[1]}
            NV_SERVER=${BASH_REMATCH[2]}
        fi
    done
}

# NVIDIA GPUs in the machine: NV_GPU_COUNT, in NV_OPEN_ONLY_GPUS those that
# only the open modules drive, and in NV_PRE_TURING_GPUS those they do not
# support (IDs below 0x1E00). Read from PCI IDs in sysfs, so it works when the
# driver does not (the proprietary one does not even bring a Blackwell card up
# for nvidia-smi). Blackwell and newer device IDs are 0x2900 and up; older GPUs
# end below that. (Grace Hopper also needs open, but is ARM-only: not covered.)
nvidia_scan_gpus() {
    local dev vendor class id
    NV_GPU_COUNT=0
    NV_OPEN_ONLY_GPUS=()
    NV_PRE_TURING_GPUS=()
    for dev in "$NVIDIA_PCI_DIR"/*; do
        read -r vendor 2>/dev/null < "$dev/vendor" || continue
        [ "$vendor" = 0x10de ] || continue
        read -r class 2>/dev/null < "$dev/class" || continue
        [[ "$class" == 0x03* ]] || continue   # display / 3D, not the audio function
        read -r id 2>/dev/null < "$dev/device" || continue
        [[ "$id" =~ ^0x[0-9a-fA-F]+$ ]] || continue
        NV_GPU_COUNT=$((NV_GPU_COUNT + 1))
        (( id < 0x2900 )) || NV_OPEN_ONLY_GPUS+=("${dev##*/} [10de:${id#0x}]")
        (( id >= 0x1E00 )) || NV_PRE_TURING_GPUS+=("${dev##*/} [10de:${id#0x}]")
    done
}

# The driver package for <branch>. <want> is open, proprietary or "" (keep the
# installed flavour); <listed> is the package `apt list --upgradable` offered, if
# any. Run nvidia_detect_installed and nvidia_scan_gpus first. Sets NV_PACKAGE
# and NV_TARGET_SERVER ("-server" or ""). Returns 1, having said why, when the
# flavour is ambiguous or a GPU does not work with it.
nvidia_choose_package() {
    local version=$1 want=${2:-} listed=${3:-}
    local flavour="$want"
    if [ -z "$flavour" ]; then
        case "$NV_FLAVOUR" in
            open|proprietary) flavour=$NV_FLAVOUR ;;
            mixed)
                log_error "Both open and proprietary driver packages are installed and no module is loaded"
                log_error "to tell which is in use: pass $NV_HINT_OPEN or $NV_HINT_PROPRIETARY"
                return 1 ;;
            *)
                flavour=proprietary
                if [ ${#NV_OPEN_ONLY_GPUS[@]} -gt 0 ] || [[ "$listed" == *-open ]]; then
                    flavour=open
                fi
                log_warn "No installed NVIDIA driver found: choosing the $flavour flavour ($NV_HINT_OPEN / $NV_HINT_PROPRIETARY override)" ;;
        esac
    fi
    # A -server driver stays a -server driver, whatever the flavour.
    local server=$NV_SERVER
    if [ -z "$NV_BRANCH" ] && [[ "$listed" == *-server* ]]; then server=-server; fi
    local package="nvidia-driver-$version$server"
    [ "$flavour" != open ] || package="$package-open"

    if [ "$flavour" = proprietary ]; then
        if [ ${#NV_OPEN_ONLY_GPUS[@]} -gt 0 ]; then
            log_error "Refusing to install $package: these GPUs are Blackwell or newer and work only with the open kernel modules:"
            printf '  - %s\n' "${NV_OPEN_ONLY_GPUS[@]}" >&2
            log_error "Nothing was changed. Re-run with $NV_HINT_OPEN."
            return 1
        fi
        if [ "$NV_GPU_COUNT" = 0 ]; then
            log_warn "NO NVIDIA GPU FOUND in $NVIDIA_PCI_DIR: cannot check that the proprietary modules support your GPUs."
            log_warn "Blackwell (RTX 50xx, RTX PRO Blackwell, B-series) and newer need $NV_HINT_OPEN."
        fi
    fi
    if [ "$flavour" = open ] && [ ${#NV_PRE_TURING_GPUS[@]} -gt 0 ]; then
        log_warn "The open kernel modules support Turing and newer only; these GPUs will not work with them:"
        log_warn "  ${NV_PRE_TURING_GPUS[*]}"
    fi
    if [ -n "$NV_LOADED" ] && [ -n "$NV_FLAVOUR" ] && [ "$NV_LOADED" != "$NV_FLAVOUR" ]; then
        log_warn "The loaded module is $NV_LOADED but the installed packages are $NV_FLAVOUR (no reboot since a change?)"
    fi
    if [ -n "$NV_FLAVOUR" ] && [ "$NV_FLAVOUR" != mixed ] && [ "$flavour" != "$NV_FLAVOUR" ]; then
        log_warn "SWITCHING kernel modules from $NV_FLAVOUR to $flavour: apt replaces the $NV_FLAVOUR driver"
    fi

    NV_PACKAGE=$package
    NV_TARGET_SERVER=$server
}

# For the install scripts: which packages to install for <branch>, keeping what
# is there. <explicit> is non-empty when the user asked for <branch>; otherwise
# it is the script's default, and a newer installed branch is kept instead.
# DRIVER_FLAVOUR=open|proprietary overrides the flavour. Sets NV_PACKAGE and
# NV_UTILS_PACKAGE; returns 1 when nothing must be installed.
nvidia_resolve_install() {
    local version=$1 explicit=${2:-} want=${DRIVER_FLAVOUR:-}
    case "$want" in
        ""|open|proprietary) ;;
        *)
            log_error "DRIVER_FLAVOUR must be open or proprietary (got '$want')"
            return 1 ;;
    esac
    nvidia_detect_installed || return 1
    nvidia_scan_gpus
    echo "Installed driver flavour: ${NV_FLAVOUR:-none found}${NV_SOURCE:+ ($NV_SOURCE)}"
    if [ -z "$explicit" ] && (( ${NV_INSTALLED_BRANCH:-0} > version )); then
        log_warn "Keeping the installed driver branch $NV_INSTALLED_BRANCH, newer than the default $version (DRIVER_VERSION=$version would downgrade)"
        version=$NV_INSTALLED_BRANCH
    fi
    nvidia_choose_package "$version" "$want" || return 1
    # The utils package has no -open variant, only a -server one.
    NV_UTILS_PACKAGE="nvidia-utils-$version$NV_TARGET_SERVER"
}
