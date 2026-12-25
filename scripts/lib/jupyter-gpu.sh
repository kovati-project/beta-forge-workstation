#!/usr/bin/env bash
# Shared helper: may JupyterLab be started on GPU0 now? deploy-phase07.sh asks
# before starting it, validate-phase07.sh before requiring it (#455).
#
# jupyter_gpu0_free returns 0 when the active loadout leaves GPU0 free; 1 with
# the reason in JUPYTER_GPU0_REASON otherwise, also when it cannot tell.
# Source lib/loadout-state.sh first, and set REPO_ROOT.
jupyter_gpu0_free() {
    local rc=0
    JUPYTER_GPU0_REASON=""
    if ! loadout_read_state; then
        JUPYTER_GPU0_REASON="cannot tell which loadout holds GPU0 (no /status, no state file)"
    elif [[ "$LOADOUT_SWITCHING" == "true" ]]; then
        JUPYTER_GPU0_REASON="a loadout switch is in progress"
    elif [[ -n "$LOADOUT_ACTIVE_PROFILE" && "$LOADOUT_ACTIVE_PROFILE" != "idle" ]]; then
        loadout_profile_uses_gpu "$LOADOUT_ACTIVE_PROFILE" 0 || rc=$?
        if [[ $rc -ne 1 ]]; then   # 0 = holds GPU0, 2 = unknown profile: both refuse
            JUPYTER_GPU0_REASON="loadout '$LOADOUT_ACTIVE_PROFILE' holds GPU0"
        fi
    fi
    [[ -z "$JUPYTER_GPU0_REASON" ]]
}
