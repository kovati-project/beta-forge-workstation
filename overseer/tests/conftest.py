"""Fakes for OpenHands, the supervisor and time, so the loop runs without a network."""

import asyncio
import itertools
import json
from pathlib import Path

import httpx
import pytest

from overseer.config import Config
from overseer.runner import Overseer
from overseer.store import Store
from overseer.supervisor import Decision

FIXTURES = Path(__file__).parent / "fixtures"


def make_config(**over) -> Config:
    base = dict(
        api_token="t" * 32, db_path=":memory:", openhands_url="http://oh", supervisor="bedrock",
        aws_region="us-east-1", supervisor_model="anthropic.claude-opus-5-5",
        supervisor_fallback_model="anthropic.claude-opus-4-8", supervisor_effort="medium",
        escalation_llm_model="bedrock/anthropic.claude-opus-5-5", local_llm_api_key="local-llm",
        poll_seconds=15, review_seconds=180, idle_review_seconds=600, max_runtime_minutes=120,
        max_reviews=40, max_steers=8, max_escalations=1, digest_chars=24000,
        max_unreviewed_minutes=15, max_pause_minutes=45,
    )
    base.update(over)
    return Config(**base)


def ev(eid: int, kind: str, **kw) -> dict:
    """Build a minimal OpenHands event."""
    if kind.startswith("obs:"):
        e = {"id": eid, "source": kw.pop("source", "agent"), "observation": kind[4:]}
    else:
        e = {"id": eid, "source": kw.pop("source", "agent"), "action": kind}
    e.update(timestamp="2026-11-14T10:00:00", **kw)
    return e


def state(eid: int, s: str) -> dict:
    return ev(eid, "obs:agent_state_changed", source="environment", extras={"agent_state": s, "reason": ""})


def decision(action: str, msg: str = "", notes: str = "notes") -> Decision:
    return Decision(action=action, reason=f"because {action}", message_to_agent=msg,
                    progress_summary=notes, risk_flags=[])


class FakeOpenHands:
    """Each conversation has a script: a list of event batches, one served per
    poll. Messages sent to a conversation can trigger the next scripted batch."""

    def __init__(self):
        self.scripts: dict[str, list[list[dict]]] = {}
        self.served: dict[str, list[dict]] = {}
        self.next_scripts: list[list[list[dict]]] = []
        self.created: list[dict] = []
        self.messages: list[tuple[str, str]] = []
        self.stopped: list[str] = []
        self.settings_log: list[dict] = []
        self.current_settings = {"llm_model": "openai/qwen3.8-27b", "llm_base_url": "http://vllm-4gpu:8000/v1"}
        self.fail_create = False
        self.create_errors: list[Exception] = []  # raised by the next create_conversation calls
        self.create_attempts = 0
        self.status: dict[str, str] = {}  # conversation status override (default RUNNING)
        self.event_errors = 0  # the next N events_since calls raise an httpx error
        self.message_errors = 0  # the next N send_message calls raise
        self.fail_settings = 0  # the next N save_settings calls raise
        self.changes = [{"status": "A", "path": "hello.py"}]
        self.pauses: list[str] = []
        self.paused: set[str] = set()  # no scripted batch is served while paused
        self.pause_works = True
        # A message that was taken is an event of the conversation, as in OpenHands 0.59; the
        # scripted ids that come behind it move up.
        self.echo = True
        self.echoed: dict[str, int] = {}
        self._ids = itertools.count(1)

    async def create_conversation(self, message, instructions=None, repository=None, branch=None):
        self.create_attempts += 1
        if self.create_errors:
            raise self.create_errors.pop(0)
        if self.fail_create:
            raise RuntimeError("create failed")
        cid = f"c{next(self._ids)}"
        self.created.append({"cid": cid, "message": message, "settings": dict(self.current_settings)})
        self.scripts[cid] = self.next_scripts.pop(0) if self.next_scripts else []
        self.served[cid] = []
        return cid

    async def conversations(self):
        return [{"conversation_id": c["cid"], "status": "STOPPED" if c["cid"] in self.stopped
                 else self.status.get(c["cid"], "RUNNING")} for c in reversed(self.created)]

    async def first_message(self, cid):
        return next(c["message"] for c in self.created if c["cid"] == cid)

    async def conversation(self, cid):
        return {"conversation_id": cid, "status": self.status.get(cid, "RUNNING")}

    async def events_since(self, cid, after_id):
        if self.event_errors:
            self.event_errors -= 1
            raise httpx.ConnectError("OpenHands is restarting")
        script = self.scripts.get(cid, [])
        if script and cid not in self.paused:
            moved = self.echoed.get(cid, 0)
            self.served[cid].extend({**e, "id": e["id"] + moved} for e in script.pop(0))
        return [e for e in self.served[cid] if e["id"] > after_id]

    async def send_message(self, cid, text):
        if self.message_errors:
            self.message_errors -= 1
            raise httpx.ConnectError("OpenHands is restarting")
        self.messages.append((cid, text))
        if self.echo and cid in self.served:
            last = max((e["id"] for e in self.served[cid]), default=0)
            self.served[cid].append(ev(last + 1, "message", source="user", args={"content": text}))
            self.echoed[cid] = self.echoed.get(cid, 0) + 1
        if cid in self.paused:  # a message makes a paused agent go on
            self.paused.discard(cid)
            self._emit(cid, "running")

    async def pause(self, cid):
        self.pauses.append(cid)
        if self.pause_works:
            self.paused.add(cid)
            self._emit(cid, "paused")

    def _emit(self, cid, agent_state):
        """A state event between the scripted ones: scripts leave gaps in their ids."""
        last = max((e["id"] for e in self.served[cid]), default=0)
        self.served[cid].append(state(last + 1, agent_state))

    async def stop(self, cid):
        self.stopped.append(cid)

    async def git_changes(self, cid):
        return list(self.changes)

    async def git_diff(self, cid, path):
        return {"original": "", "modified": "print('hello')\n"}

    async def settings(self):
        return dict(self.current_settings)

    async def save_settings(self, changes):
        if self.fail_settings:
            self.fail_settings -= 1
            raise httpx.ConnectError("OpenHands is restarting")
        self.settings_log.append(dict(changes))
        # like OpenHands 0.59's store_llm_settings: null keeps the saved value
        self.current_settings.update({k: v for k, v in changes.items() if k != "llm_api_key" and v is not None})

    async def health(self):
        return True

    async def aclose(self):
        pass


class FakeSupervisor:
    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.reviews = []
        self.probes = 0
        self.probe_errors: list[Exception] = []  # raised by the next probes

    async def probe(self):
        self.probes += 1
        if self.probe_errors:
            raise self.probe_errors.pop(0)

    async def review(self, review, state):
        self.reviews.append(review)
        d = self.decisions.pop(0)
        if isinstance(d, Exception):
            raise d
        return d, {"model": "anthropic.claude-opus-5-5", "input_tokens": 1, "output_tokens": 1}


class Clock:
    def __init__(self, start=1_000_000.0):
        self.t = start

    def __call__(self):
        return self.t

    async def sleep(self, seconds):
        self.t += seconds
        await asyncio.sleep(0)


@pytest.fixture
def harness():
    def build(decisions, cfg=None, scripts=None):
        clock = Clock()
        oh = FakeOpenHands()
        oh.next_scripts = list(scripts or [])
        sup = FakeSupervisor(decisions) if decisions is not None else None
        store = Store(":memory:")
        store_create = store.create_task

        def create_task(*a, **kw):  # tasks are "created" on the fake clock
            tid = store_create(*a, **kw)
            store._db.execute("UPDATE tasks SET created = ? WHERE id = ?", (clock(), tid))
            return tid

        store.create_task = create_task
        ov = Overseer(cfg or make_config(), store, oh, sup, mint_token=lambda: "bedrock-token",
                      clock=clock, sleep=clock.sleep)
        return ov, oh, sup, clock

    return build


async def run_task(ov, task="Create hello.py that prints hello, with a test."):
    tid = ov.submit(task)
    await asyncio.wait_for(ov.runs[tid].handle, timeout=5)
    return tid, ov.store.task(tid)


@pytest.fixture
def fizzbuzz_events():
    return json.loads((FIXTURES / "fizzbuzz_events.json").read_text(encoding="utf-8"))
