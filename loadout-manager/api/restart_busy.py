"""What a restart of loadout-manager would cut off, for GET /status.

A switch or stop is reported by `switching`; here is the other work that lives in
this process. deploy-ui.sh, deploy-phase06.sh and start-all.sh wait while ``busy``
is set (loadout_wait_idle in scripts/lib/loadout-state.sh). A model download is
not waited for, as it can take hours and what it has fetched is kept: it is named
in ``restart_stops``, and the scripts say that it has to be started again. A
backup is in neither: backup.sh runs in a container of its own and goes on
(api/backup.py).

/status can be read without credentials, so only the texts below go out, never a
claim's label, which can name a setting or a service.
"""

from typing import Dict, List, Optional

from . import models, service_locks, setup, switch_recovery

# A maintenance label (main._claim_maintenance), by how it starts.
_MAINTENANCE = (
    ("a stack update", "an image update"),
    ("a stack rollback", "a rollback"),
    ("a config update", "a config update"),
    ("restarting ", "a service restart"),
    ("a whisper restart", "a service restart"),
    ("starting ", "a service start"),
    ("stopping ", "a service stop"),
)
_OTHER = "a change to a service"
# The claims (api/service_locks.py) that can be held with no maintenance label: a
# start or stop of a service that uses no GPU, and a restart's wait for a database.
_CLAIMS = {"a start": "a service start", "a stop": "a service stop",
           "a restart": "a service restart"}


def fields(rotating: bool, maintenance: List[str]) -> Dict[str, Optional[str]]:
    """``busy`` and ``restart_stops`` of GET /status, each a short text or None."""
    work = [switch_recovery.BUSY] if switch_recovery.checking() else []
    work += ["a secret rotation"] if rotating else []
    work += [next((text for start, text in _MAINTENANCE if label.startswith(start)), _OTHER)
             for label in list(maintenance)]     # a copy: /status runs in a worker thread
    work += [_CLAIMS[action] for action in service_locks.actions() if action in _CLAIMS]
    pull = setup._provision_job
    if pull is not None and pull.running:
        work.append("an image pull of the setup wizard")
    work = list(dict.fromkeys(work))
    busy = work[0] if work else None
    if work[1:]:
        busy += f" (also {', '.join(work[1:])})"    # the scripts say "... is in progress"
    # one being cancelled is not named: nothing of it is to be started again
    downloading = models._download_state.get("status") == "running"
    return {"busy": busy,
            "restart_stops": "a model download" if downloading else None}
