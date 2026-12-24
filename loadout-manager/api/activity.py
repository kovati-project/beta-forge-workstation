"""Activity logging API endpoints."""

import time
from collections import deque
from typing import Dict, List
from fastapi import APIRouter

router = APIRouter()

# In-memory activity log (last 100 events; not persisted)
activity_log = deque(maxlen=100)


def log_event(event_type: str, detail: str):
    """Log an event to the activity log."""
    event = {
        "ts": time.time(),
        "type": event_type,
        "detail": detail,
    }
    activity_log.appendleft(event)


@router.get("/activity")
async def get_activity(n: int = 10) -> Dict:
    """Get the last N activity log entries, newest first. N is clamped to
    0..activity_log.maxlen: a negative N used to slice from the end (#289).
    The log is in memory only and starts empty after a restart."""
    n = max(0, min(n, activity_log.maxlen))
    return {
        "events": list(activity_log)[:n]
    }
