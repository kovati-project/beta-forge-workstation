# shellcheck shell=bash
# Is ComfyUI-Manager complete in the running comfyui container? For
# deploy-phase04.sh and validate-phase04.sh.
#
# custom_nodes is a volume, but pip installs into the container, which a loadout
# switch or Stop removes: neither the folder nor a marker in it says that the
# Manager works, so the container is asked.
#
# Usage: source "$REPO_ROOT/scripts/lib/comfyui-manager.sh"

# A test run in custom_nodes, in the container: true when the folder is not a
# whole clone. git writes .git/index after the checkout, so a clone without it was
# interrupted. A .git that is a file (a worktree or submodule) keeps its index
# elsewhere, so it says nothing here.
# shellcheck disable=SC2016  # $d is expanded in the container
MANAGER_UNFINISHED='d=ComfyUI-Manager; [ ! -f $d/__init__.py ] || [ ! -f $d/requirements.txt ] || { [ -d $d/.git ] && [ ! -f $d/.git/index ]; }'

# manager_complete: 0 when the files are there and requirements.txt is met.
# Changes nothing and needs no network: --no-index leaves pip nothing to install
# from. --no-deps: only what requirements.txt names is checked, so a conflict
# further down (another custom node's doing) does not count as a missing Manager.
manager_complete() {
    docker exec comfyui bash -c "
        cd /opt/ComfyUI/custom_nodes || exit 1
        unfinished() { $MANAGER_UNFINISHED; }
        ! unfinished && pip install -q --no-index --no-deps -r ComfyUI-Manager/requirements.txt
    " > /dev/null 2>&1
}
