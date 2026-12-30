"""
How a training job ended is said once per run, however long it ran (api/job_watch.py).

Docker is a stand-in that holds one container. Not proven here: that a real
trainer's exit code is not 0 when it fails.
"""

import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from docker_fakes import by_id, listed
from test_alert_notify import anyio_backend  # noqa: F401

pytestmark = pytest.mark.anyio

LOADOUT = "training-lora-text"
ME = f"loadout '{LOADOUT}': axolotl"


class Job:
    def __init__(self, cid="c1", ran=timedelta(hours=3, minutes=12), ended_ago=5):
        self.id, self.name, self.status = cid, "axolotl", "running"
        self.ended = datetime.now(timezone.utc) - timedelta(seconds=ended_ago)
        self.attrs = {"Name": "/axolotl", "RestartCount": 0, "Config": {"Image": "axolotl"}, "State": {
            "StartedAt": (self.ended - ran).isoformat(), "FinishedAt": "0001-01-01T00:00:00Z",
            "ExitCode": 0, "OOMKilled": False}}

    def end(self, code=0, oom=False):
        self.status = "exited"
        self.attrs["State"].update(ExitCode=code, OOMKilled=oom, FinishedAt=self.ended.isoformat())
        return self


@pytest.fixture
def jobs(lm, monkeypatch):
    from api import activity, job_watch, runtime, service_locks, services
    j = SimpleNamespace(box=[Job()], mod=job_watch, lm=lm, asked=0, now=1000.0,
                        locks=service_locks, services=services, on_ask=None)

    def client(**_options):
        j.asked += 1
        if j.on_ask:
            j.on_ask()
        found = [c for c in j.box if c]
        return SimpleNamespace(close=lambda: None, containers=SimpleNamespace(
            list=lambda **kw: listed(found, **kw), get=lambda cid: by_id(found, cid)))

    monkeypatch.setattr(runtime, "_client", client)
    monkeypatch.setattr(job_watch, "_now", lambda: j.now)
    monkeypatch.setattr(services, "_loadout_main", lambda: lm.main)
    activity.activity_log.clear()
    lm.make_active(LOADOUT)
    j.lines = lambda: [e["detail"] for e in reversed(activity.activity_log)]
    j.health = lambda: lm.main.get_status()["health"]
    return j


@pytest.mark.parametrize("code,oom,said,state", [
    (0, False, "finished", "job_finished"),
    (0, True, "finished", "job_finished"),          # only a helper process was killed
    (1, False, "failed (exit code 1)", "job_failed"),
    (137, True, "failed (out of memory)", "job_failed"),
    (137, False, "was stopped or killed (exit code 137)", "job_failed"),
    (143, False, "was stopped or killed (exit code 143)", "job_failed"),
    (None, False, "failed", "job_failed"),
])
async def test_the_end_of_a_job_is_said_once(jobs, code, oom, said, state):
    await jobs.mod.check_once()
    assert jobs.lines() == [] and jobs.health() is None

    jobs.box[0].end(code, oom)
    for _ in range(3):
        await jobs.mod.check_once()

    assert jobs.lines() == [f"{ME} {said} after 3 h 12 min"]
    assert jobs.health() == {"state": state, "services": ["axolotl"]}


@pytest.mark.parametrize("ran,took", [
    (timedelta(seconds=59), " after less than a minute"),
    (timedelta(minutes=1), " after 1 min"),
    (timedelta(minutes=59, seconds=59), " after 59 min"),
    (timedelta(hours=1), " after 1 h 0 min"),
    (timedelta(seconds=-1), ""),
])
async def test_how_long_it_ran(jobs, ran, took):
    jobs.box = [Job(ran=ran).end()]
    await jobs.mod.check_once()
    assert jobs.lines() == [f"{ME} finished{took}"]


async def test_a_container_that_was_never_started_has_not_ended(jobs):
    jobs.box[0].status = "created"
    await jobs.mod.check_once()
    assert jobs.lines() == [] and jobs.health() is None


def _restart(jobs):
    """What a restart of loadout-manager forgets."""
    for known in (jobs.mod._last, jobs.mod._ran, jobs.mod._told, jobs.mod._said, jobs.mod._killed,
                  jobs.mod._stopped, jobs.mod._gone_since):
        known.clear()


async def test_a_job_that_ended_while_the_manager_was_down_is_reported(jobs):
    jobs.box = [Job(ended_ago=7200).end(1)]
    await jobs.mod.check_once()
    assert jobs.lines() == [f"{ME} failed (exit code 1) after 3 h 12 min"]


@pytest.mark.parametrize("code", [1, 137])
async def test_a_restart_does_not_repeat_the_line(jobs, code):
    jobs.box[0].end(code)
    for _ in range(2):
        await jobs.mod.check_once()
    _restart(jobs)

    for _ in range(2):
        await jobs.mod.check_once()

    assert len(jobs.lines()) == 1
    assert jobs.health() == {"state": "job_failed", "services": ["axolotl"]}


async def test_the_same_line_of_an_older_run_does_not_hide_this_one(jobs):
    from api import activity
    jobs.box[0].end(1)
    activity.activity_log.appendleft({"ts": time.time() - 86400, "type": "loadout",
                                      "detail": f"{ME} failed (exit code 1) after 3 h 12 min"})
    await jobs.mod.check_once()
    assert len(jobs.lines()) == 2


async def test_the_next_run_is_reported_again(jobs):
    jobs.box[0].end(1)
    await jobs.mod.check_once()
    jobs.box = [Job("c2")]
    await jobs.mod.check_once()
    assert jobs.health() is None
    jobs.box[0].end(1)
    await jobs.mod.check_once()
    assert len(jobs.lines()) == 2


async def test_a_container_that_is_gone_for_good_is_said_once(jobs):
    await jobs.mod.check_once()
    jobs.box = []
    await jobs.mod.check_once()
    jobs.now += 59
    await jobs.mod.check_once()
    assert jobs.lines() == [] and jobs.health() is None
    jobs.now += 1
    await jobs.mod.check_once()
    await jobs.mod.check_once()
    assert jobs.lines() == [f"{ME} has no container any more; how the job ended is not known"]
    assert jobs.health()["state"] == "job_failed"


async def test_a_container_that_comes_back_was_only_recreated(jobs):
    await jobs.mod.check_once()
    jobs.box = []
    await jobs.mod.check_once()
    jobs.box = [Job("c2")]
    jobs.now += 50
    await jobs.mod.check_once()
    jobs.box = []
    jobs.now += 50
    await jobs.mod.check_once()
    assert jobs.lines() == []


async def test_a_finished_job_whose_container_is_removed_is_not_said_twice(jobs):
    jobs.box[0].end()
    await jobs.mod.check_once()
    jobs.box = []
    for _ in range(2):
        await jobs.mod.check_once()
        jobs.now += 100
    assert jobs.lines() == [f"{ME} finished after 3 h 12 min"]


def _press_stop(jobs, ends=True, code=137):
    release = jobs.locks.claim("a stop", "axolotl")
    if ends:
        jobs.box[0].end(code)
    release()


@pytest.mark.parametrize("seen_before", [True, False])
@pytest.mark.parametrize("code", [137, 1])      # 1: torchrun's answer to SIGTERM
async def test_a_job_stopped_on_tools_was_stopped_and_did_not_fail(jobs, seen_before, code):
    if seen_before:
        await jobs.mod.check_once()
    _press_stop(jobs, code=code)
    for _ in range(2):
        await jobs.mod.check_once()
    stopped = [f"{ME} was stopped after 3 h 12 min"]
    assert jobs.lines() == stopped
    assert jobs.health() == {"state": "job_stopped", "services": ["axolotl"]}

    _restart(jobs)                              # the feed still knows
    for _ in range(2):
        await jobs.mod.check_once()
    assert jobs.lines() == stopped and jobs.health()["state"] == "job_stopped"


async def test_nothing_is_judged_while_the_container_is_claimed(jobs):
    release = jobs.locks.claim("a start", "axolotl")
    jobs.box[0].end(1)
    await jobs.mod.check_once()
    assert jobs.lines() == []
    release()
    await jobs.mod.check_once()
    assert jobs.lines() == [f"{ME} failed (exit code 1) after 3 h 12 min"]


async def test_a_stop_that_did_not_stop_it_does_not_hide_its_end(jobs):
    _press_stop(jobs, ends=False)
    await jobs.mod.check_once()
    jobs.box[0].end(1)
    await jobs.mod.check_once()
    assert jobs.lines() == [f"{ME} failed (exit code 1) after 3 h 12 min"]


async def test_a_start_after_a_stop_is_a_new_run(jobs):
    _press_stop(jobs)
    jobs.locks.claim("a start", "axolotl")()
    jobs.box = [Job("c2").end(1)]
    await jobs.mod.check_once()
    assert jobs.lines() == [f"{ME} failed (exit code 1) after 3 h 12 min"]


async def test_a_finished_job_that_is_stopped_has_finished(jobs):
    _press_stop(jobs, code=0)
    await jobs.mod.check_once()
    assert jobs.lines() == [f"{ME} finished after 3 h 12 min"]


async def test_a_restart_by_hand_passes_through_killed(jobs):
    await jobs.mod.check_once()
    jobs.box[0].end(143)
    await jobs.mod.check_once()
    assert jobs.lines() == [] and jobs.health() is None
    jobs.box = [Job()]
    await jobs.mod.check_once()
    assert jobs.lines() == []


@pytest.mark.parametrize("same", ["container", "start time"])
async def test_a_run_is_the_container_and_its_start_time(jobs, same):
    """`docker start` of the same container is a new run."""
    old = jobs.box[0].end(1)
    await jobs.mod.check_once()
    new = Job("c1" if same == "container" else "c2", ended_ago=0)
    new.attrs["State"]["StartedAt"] = (datetime.now(timezone.utc).isoformat() if same == "container"
                                       else old.attrs["State"]["StartedAt"])
    jobs.box = [new.end(1)]
    await jobs.mod.check_once()
    assert len(jobs.lines()) == 2


async def test_a_dead_container_has_ended(jobs):
    jobs.box[0].end(1).status = "dead"
    await jobs.mod.check_once()
    assert len(jobs.lines()) == 1


async def test_the_health_is_about_the_active_loadout_only(jobs):
    jobs.box[0].end()
    await jobs.mod.check_once()
    jobs.lm.make_active("inference-pair-a")         # before the next look
    assert jobs.health() is None


async def test_docker_is_not_asked_on_the_event_loop(jobs):
    where = []
    jobs.on_ask = lambda: where.append(threading.current_thread() is threading.main_thread())
    await jobs.mod.check_once()
    assert where == [False]


MARK = {"from": LOADOUT, "to": "idle", "holds": LOADOUT, "started": 1.0}


async def test_a_switch_that_begins_while_docker_answers_is_no_failure(jobs):
    await jobs.mod.check_once()
    jobs.box[0].end(1)
    jobs.on_ask = lambda: jobs.lm.state.update(switch_in_progress=MARK)
    await jobs.mod.check_once()
    assert jobs.lines() == []


async def test_a_switch_that_a_restart_cut_off_is_no_failure(jobs):
    """`switching` is false after the restart; the saved mark still stands."""
    jobs.lm.state["switch_in_progress"] = MARK
    jobs.box[0].end(1)
    await jobs.mod.check_once()
    assert jobs.lines() == [] and jobs.health() is None


async def test_a_job_that_ends_before_the_switch_takes_it_down_is_reported(jobs):
    jobs.lm.state["switching"] = True           # still pulling images
    jobs.box[0].end()
    await jobs.mod.check_once()
    assert jobs.lines() == [f"{ME} finished after 3 h 12 min"]


async def test_docker_is_only_asked_when_the_loadout_has_a_job(jobs):
    jobs.box[0].end()
    await jobs.mod.check_once()
    assert jobs.asked == 1
    jobs.lm.make_active("inference-pair-a")
    await jobs.mod.check_once()
    assert jobs.asked == 1 and jobs.health() is None


async def test_the_services_list_says_how_it_ended(jobs):
    from api import services
    assert services._job_end("axolotl", jobs.box[0]) is None
    jobs.box[0].end(137, oom=True)
    assert services._job_end("axolotl", jobs.box[0]) == "failed (out of memory)"
    assert services._job_end("axolotl", None) is None
    assert services._job_end("kohya", jobs.box[0]) is None


async def test_one_bad_look_does_not_end_the_watch(jobs, monkeypatch, caplog):
    from api import runtime
    looks = []

    async def look():
        looks.append(1)
        if len(looks) == 1:
            raise runtime.DockerUnavailable("down")
        if len(looks) == 2:
            raise ValueError("odd")

    class Done(Exception):
        pass

    async def pause(_s):
        if len(looks) == 3:
            raise Done

    monkeypatch.setattr(jobs.mod, "check_once", look)
    monkeypatch.setattr(jobs.mod, "_sleep", pause)
    with pytest.raises(Done):
        await jobs.mod._run()
    assert "Docker did not answer" in caplog.text and "job watch failed" in caplog.text
