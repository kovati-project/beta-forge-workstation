"""A switch or Stop that a restart of loadout-manager cut off (switch failure run,
S3 to S5). A start only corrects the record: it never starts, stops or removes a
container.

do_switch and do_stop save `switch_in_progress` before they take anything down,
and drop it in the save that records the result. A task cancelled at shutdown
leaves it there.

    switch_in_progress  {from, to, holds, started}. `to` null: a Stop. `holds`:
                        the one loadout whose containers can exist at that moment.
    switch_interrupted  {from, to, started, loadout, not_running, boot_restore,
                        boot_services, boot_unless_running}: what a start
                        corrected, until the next successful switch or a Stop.
                        `loadout`: the one recorded then, or null; `not_running`:
                        its services that did not run. The boot_ fields are for
                        scripts/start-all.sh: the loadout and services that were
                        still on record when the restart came (so during a
                        teardown; null and empty later), to be started again when
                        nothing is active and none of boot_unless_running runs.
                        Emptied by the next switch, whether it works or not.

A start that finds the mark records what Docker shows of `holds`. Without one (it
could not be saved), a recorded loadout is given up when one of its GPU services
has no container and a GPU service outside it runs.

Containers can still be coming back after a reboot, so a change is made only when
two looks LOOKS_APART_S apart agree, and no later than MAX_WAIT_S. Meanwhile
activations and single GPU service starts are refused (checking()). While Docker
does not answer, nothing is changed or refused and the next pass of the scheduler
loop looks again.

last_error, the Activity feed and /status are readable without credentials: fixed
text and names only.
"""

import asyncio
import logging
import time
from typing import Dict, List, Optional, Set, Tuple

from . import optional_services, profiles_file, runtime
from .activity import log_event
from .log_limit import warn_occasionally

try:
    import config
except ImportError:
    from .. import config

logger = logging.getLogger(__name__)

LOOKS_APART_S = 30
MAX_WAIT_S = 120

# `busy` of GET /status (the scripts say "... is in progress"), and the 409.
BUSY = "a check of what an interrupted switch left"
REFUSAL = "Still checking what an interrupted switch left"

# What `docker ps` lists: the container is there with its GPU memory.
_RUNNING = ("running", "restarting", "paused")

# What a look says.
OLD_MARK, RECORD, KEEP, GIVE_UP = "old mark", "record", "keep", "give up"

_now = time.monotonic       # a seam for tests

_host = None                # main.py, see bind_host()


def bind_host(module) -> None:
    global _host
    _host = module


# ── what the state file may hold ─────────────────────────────────────────────

def _names(value, keys: Tuple[str, ...], is_text) -> bool:
    return isinstance(value, dict) and all(
        k in value and (value[k] is None or is_text(value[k])) for k in keys)


def usable_mark(value, is_text, is_timestamp) -> bool:
    return (_names(value, ("from", "to", "holds"), is_text)
            and value["holds"] in (None, value["from"], value["to"])
            and is_timestamp(value.get("started")))


def usable_interrupted(value, is_text, is_timestamp) -> bool:
    return (_names(value, ("from", "to", "loadout", "boot_restore"), is_text)
            and is_timestamp(value.get("started"))
            and all(isinstance(value.get(k), list) and all(map(is_text, value[k]))
                    for k in ("not_running", "boot_services", "boot_unless_running")))


# ── what a look says (no I/O) ────────────────────────────────────────────────
# `found`: {container name: status} of every container, running or not.

def _services(profile: Optional[Dict]) -> List[str]:
    return list((profile or {}).get("services") or [])


def _gpu_services(profile: Optional[Dict]) -> Set[str]:
    """Its services that are given GPUs, without the optional ones (whisper)."""
    assigned = (profile or {}).get("gpu_assignment") or {}
    return ({s for s in _services(profile) if assigned.get(s)}
            - set(config.OPTIONAL_LOADOUT_SERVICES))


def _all_gpu_services(profiles: Dict) -> Set[str]:
    return set().union(*map(_gpu_services, profiles.values()))


def _runs(found: Dict[str, str], service: str) -> bool:
    return found.get(service) in _RUNNING


def _stopped(found: Dict[str, str], services) -> bool:
    """One of them has a container that does not run (yet)."""
    return any(s in found and not _runs(found, s) for s in services)


def judge_mark(mark: Dict, profiles: Dict, found: Dict[str, str]) -> Tuple[tuple, bool]:
    """((OLD_MARK,) or (RECORD, loadout or None, its running services), whether a
    container may still come up). The mark is old when what it says cannot be:
    `holds` is no longer defined, or a GPU service runs that it does not have (the
    disk was full after the mark was saved, so the switch went on without it)."""
    holds = mark["holds"]
    profile = profiles.get(holds)
    services = _services(profile)
    everything = _all_gpu_services(profiles)
    if ((holds is not None and profile is None)
            or any(_runs(found, s) for s in everything - set(services))):
        return (OLD_MARK,), False
    running = tuple(s for s in services if _runs(found, s))
    # also one that it does not have: once up, that makes the mark an old one
    waiting = _stopped(found, everything | set(services))
    if not _gpu_services(profile) & set(running):
        return (RECORD, None, ()), waiting
    return (RECORD, holds, running), waiting


def judge_record(recorded: str, profiles: Dict, found: Dict[str, str],
                 disabled) -> Tuple[tuple, bool]:
    """For a record without a mark: ((KEEP,) or (GIVE_UP,), whether a container
    may still come up)."""
    profile = profiles.get(recorded)
    if profile is None or all(s in found for s in _gpu_services(profile) - set(disabled)):
        return (KEEP,), False
    everything = _all_gpu_services(profiles)
    outside = everything - set(_services(profile))
    if any(_runs(found, s) for s in outside):
        # What runs instead is matched next: also a service it shares has to be up.
        return (GIVE_UP,), _stopped(found, everything)
    return (KEEP,), _stopped(found, outside)


def nothing_lost(mark: Dict, loadout: Optional[str], running, profiles: Dict, disabled,
                 listed=()) -> bool:
    """The interrupted switch had got there: all of the new loadout runs. Or it had
    changed nothing: what it came from runs, all of it, and so does all that was on
    record (`listed`: an optional one too)."""
    if (loadout is not None and loadout == mark["to"]
            and set(_services(profiles.get(loadout))) - set(disabled) <= set(running)):
        return True
    if loadout != mark["from"]:
        return False
    if loadout is None:
        return mark["to"] is None       # a Stop with nothing to stop
    required = set(_services(profiles.get(loadout))) - set(config.OPTIONAL_LOADOUT_SERVICES)
    return (required | set(listed)) - set(disabled) <= set(running)


def said(mark: Dict, loadout: Optional[str], running) -> str:
    """For last_error and the Activity feed."""
    before, to = mark["from"], mark["to"]
    if to is None:
        what = f"The Stop of '{before}'" if before else "A Stop"
    else:
        what = f"The switch from '{before}' to '{to}'" if before else f"The switch to '{to}'"
    text = f"{what} was interrupted by a restart."
    if loadout is None:
        return f"{text} No loadout is running now; activate the one you want."
    return (f"{text} Now running: {', '.join(running)} (loadout '{loadout}'). "
            f"Stop, then activate again.")


class Looks:
    """When enough has been seen to act on."""

    def __init__(self):
        self.first: Optional[float] = None
        self.seen: Optional[tuple] = None
        self.seen_at = 0.0

    def settled(self, verdict: tuple, waiting: bool, now: float) -> bool:
        if self.first is None:
            self.first = now
        if verdict != self.seen:
            self.seen, self.seen_at = verdict, now
        if now - self.first >= MAX_WAIT_S:
            return True
        return not waiting and now - self.seen_at >= LOOKS_APART_S


# ── the switch and the Stop ──────────────────────────────────────────────────

_record_due = False         # a record without a mark is still to be compared
_looks: Optional[Looks] = None
_checking = False           # undecided, and Docker answered the last look


def checking() -> bool:
    return _checking


def _stop_looking() -> None:
    global _looks, _checking
    _looks, _checking = None, False


def begin(to: Optional[str]) -> None:
    """Save the mark of a switch to `to` (None: a Stop), right before anything is
    taken down. It takes over from a check that has not decided: what that mark
    `holds` may be running, so it is recorded and is what a rollback goes back to."""
    global _record_due
    state = _host.state
    left = state["switch_in_progress"]
    holds = left["holds"] if left else state["active_profile"]
    if holds is not None and holds != state["active_profile"]:
        try:
            services = _services(_host.load_profiles().get(holds))
        except Exception as e:      # must not end the switch or the Stop
            logger.warning("Cannot read the services of '%s' (%s)", holds, type(e).__name__)
            services = []
        state.update(active_profile=holds, running_services=services, skipped_services=[])
    state["switch_in_progress"] = {"from": holds, "to": to, "holds": holds,
                                   "started": time.time()}
    if to is not None and state["switch_interrupted"]:
        # A loadout was chosen: a later boot must not bring the old one back. (A Stop
        # by the operator clears all of it; one around a reboot, keep_resume, nothing.)
        state["switch_interrupted"] = {**state["switch_interrupted"], "boot_restore": None,
                                       "boot_services": [], "boot_unless_running": []}
    _record_due = False
    _stop_looking()
    _host.save_state()


def now_holds(loadout: str) -> None:
    """Whose containers can exist from here on. The caller saves."""
    mark = _host.state["switch_in_progress"]
    if mark:
        _host.state["switch_in_progress"] = {**mark, "holds": loadout}


# ── the start ────────────────────────────────────────────────────────────────

async def at_start() -> None:
    """The first look, before requests are served."""
    global _record_due
    _record_due = True
    await check()


async def check() -> None:
    """One pass of the scheduler loop; does nothing once all is decided. Never raises."""
    try:
        await _check()
    except profiles_file.ProfilesUnreadable:
        _stop_looking()         # logged by the loader
    except Exception:
        _stop_looking()
        logger.exception("Could not check what an interrupted switch left")


def _settled(verdict: tuple, waiting: bool) -> bool:
    global _looks, _checking
    _looks = _looks or Looks()
    if _looks.settled(verdict, waiting, _now()):
        _stop_looking()
        return True
    _checking = True
    return False


async def _check() -> None:
    global _record_due
    state = _host.state
    if state["switching"]:
        return                  # a mark is then this process's own
    mark = state["switch_in_progress"]
    if mark is None:
        # an unread state file may yet name a loadout
        if not state["active_profile"] and not _host._state_unread:
            _record_due = False
        if not (_record_due and state["active_profile"]):
            _stop_looking()
            return
    try:
        found = await asyncio.to_thread(runtime.container_statuses)
    except runtime.DockerUnavailable as e:
        _stop_looking()
        warn_occasionally(logger, "Cannot check what an interrupted switch left yet: %s", e)
        return
    if (state["switching"] or state["switch_in_progress"] is not mark
            or (mark is None and not _record_due)):
        return                  # a switch or a Stop took over meanwhile
    profiles = _host.load_profiles()
    disabled = _host._disabled_services() or frozenset()

    if mark is not None:
        verdict, waiting = judge_mark(mark, profiles, found)
        if verdict != (OLD_MARK,):
            if _settled(verdict, waiting):
                _record_due = False
                _correct(mark, verdict[1], verdict[2], profiles, disabled)
                await _host.broadcast_state()
            return
        logger.warning("Dropping an old switch mark: it does not fit what runs")
        state["switch_in_progress"] = None
        _host.save_state()
        _stop_looking()
        _record_due = True
        if not state["active_profile"]:
            _host.reconcile_state(_running(found))

    recorded = state["active_profile"]
    verdict, waiting = (judge_record(recorded, profiles, found, disabled)
                        if recorded else ((KEEP,), False))
    if verdict == (KEEP,) and not waiting:
        _record_due = False
        _stop_looking()
    elif _settled(verdict, waiting):
        _record_due = False
        if verdict == (GIVE_UP,):
            _give_up(recorded, profiles, found)
            await _host.broadcast_state()


def _running(found: Dict[str, str]) -> Set[str]:
    return {name for name in found if _runs(found, name)}


def _correct(mark: Dict, loadout: Optional[str], running, profiles: Dict, disabled) -> None:
    """Record what runs of the interrupted switch or Stop, and say so."""
    state = _host.state
    # what was on record when the restart came
    was, listed = state["active_profile"], list(state["running_services"])
    down = [s for s in _services(profiles.get(loadout)) if s not in running]
    state.update(switch_in_progress=None, active_profile=loadout,
                 running_services=list(running),
                 skipped_services=optional_services.left_out(down, disabled))
    if mark["to"] is not None:
        # a newer choice than a resume marker of a driver update
        state["last_switched"] = mark["started"]
    if not nothing_lost(mark, loadout, running, profiles, disabled, listed):
        state["switch_interrupted"] = {
            "from": mark["from"], "to": mark["to"], "started": mark["started"],
            "loadout": loadout, "not_running": [s for s in down if s not in disabled],
            "boot_restore": was, "boot_services": listed,
            "boot_unless_running": sorted(_gpu_services(profiles.get(mark["from"]))
                                          | _gpu_services(profiles.get(mark["to"])))}
        text = said(mark, loadout, running)
        logger.warning(text)
        _host._set_last_error(text)
        log_event("loadout", text)
    elif loadout == mark["to"]:
        state["switch_interrupted"] = None      # it got there: an earlier one is over
    _host.save_state()


def _give_up(recorded: str, profiles: Dict, found: Dict[str, str]) -> None:
    """The record does not fit what runs: match as if nothing was recorded."""
    state = _host.state
    logger.warning("The saved loadout '%s' is not what runs", recorded)
    state.update(active_profile=None, running_services=[], skipped_services=[])
    _host.save_state()          # also ends the re-reading of an unreadable state file
    _host.reconcile_state(_running(found))
    if state["active_profile"] is None:
        running = sorted(s for s in _all_gpu_services(profiles) if _runs(found, s))
        _host._set_last_error(
            f"The saved loadout '{recorded}' is not what runs. These GPU services run and "
            f"match no one loadout: {', '.join(running)}. Stop, then activate again.")
