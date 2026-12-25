"""Training API endpoints.

This API does not run or track training jobs. start, stop and export used to
flip an in-memory flag and report success while nothing ran (#124); they now
answer 501 with what to do instead. Training happens in the training
containers (compose.training.yml), which a training loadout starts.
"""

import logging
from typing import Dict
from fastapi import APIRouter, HTTPException

try:
    from config import TrainingEngine
except ImportError:
    from ..config import TrainingEngine

from . import runtime

logger = logging.getLogger(__name__)
router = APIRouter()

TRAINING_LOADOUTS = "training-lora-text (Axolotl), training-lora-image (Kohya), training-unsloth (Unsloth)"
NOT_IMPLEMENTED = ("This API does not run training jobs. Activate a training loadout "
                   f"({TRAINING_LOADOUTS}) with POST /activate/<loadout> and run the job "
                   "inside its container")


def _not_implemented(action: str) -> HTTPException:
    return HTTPException(status_code=501, detail=f"Cannot {action} from the API. {NOT_IMPLEMENTED}.")


@router.post("/training/start")
async def start_training() -> Dict:
    """Not implemented: no job is launched."""
    raise _not_implemented("start a training job")


@router.get("/training/status")
async def get_training_status() -> Dict:
    """Training status is not tracked: this API starts no jobs, so it cannot say
    whether one is running. What it can report is the state of the training
    containers (a running container is not necessarily a running job)."""
    base = {"available": False, "status": "unknown", "active": None,
            "reason": "Training jobs are not tracked by this API; see containers for what Docker reports"}
    try:
        states = await runtime.container_states()
    except runtime.DockerUnavailable as e:
        # Docker's text can name the socket path, and this route is open (#434).
        logger.warning("Training status: %s", e)
        return {**base, "containers": {},
                "reason": f"{base['reason']} (Docker cannot be queried; see the loadout-manager log)"}
    containers = {e.value: runtime.NOT_DEPLOYED if e.value not in states else states[e.value]["status"]
                  for e in TrainingEngine}
    return {**base, "containers": containers}


@router.post("/training/stop")
async def stop_training() -> Dict:
    """Not implemented: no job is stopped."""
    raise _not_implemented("stop a training job")


@router.post("/training/export")
async def export_checkpoint() -> Dict:
    """Not implemented: nothing is exported."""
    raise _not_implemented("export a checkpoint")
