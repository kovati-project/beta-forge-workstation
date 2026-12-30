import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from overseer import api
from overseer.api import create_app
from overseer.runner import StaleDecision
from overseer.store import Store

TOKEN = "s" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class FakeOverseer:
    def __init__(self):
        self.store = Store(":memory:")
        self.runs = {}
        self.oh = SimpleNamespace(health=self._true, aclose=self._none)
        self.sent, self.stopped, self.resumed = [], [], False

    async def _true(self):
        return True

    async def _none(self):
        return None

    async def resume(self):
        self.resumed = True

    async def shutdown(self):
        pass

    def submit(self, task, repository=None, branch=None):
        return self.store.create_task(task, repository, branch)

    async def stop_task(self, tid, reason="stopped by operator"):
        self.stopped.append(tid)
        return True

    async def message(self, tid, text):
        self.sent.append((tid, text))
        return self.store.task(tid)["status"] == "running"

    async def digest(self, tid, wait=0):
        self.waited = wait
        t = self.store.task(tid)
        return t and {"id": tid, "status": t["status"], "review_due": True, "log": "[#1] RUN: ls"}

    def problems(self):
        return []

    async def decide(self, tid, action, reason, message="", notes="", cursor=None):
        if action != "stop" and not cursor:
            raise StaleDecision("send the cursor")
        if self.store.task(tid)["status"] != "running":
            return None
        self.decided = (tid, action, reason, message, notes)
        return action in ("done", "stop")


@pytest.fixture
def client():
    ov = FakeOverseer()
    with TestClient(create_app(lambda: (ov, TOKEN))) as c:
        c.ov = ov
        yield c


def test_health_is_open_and_resume_ran(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["openhands"] is True
    assert client.ov.resumed


@pytest.mark.parametrize("method,path", [("get", "/tasks"), ("post", "/tasks"), ("get", "/tasks/x"),
                                         ("post", "/tasks/x/stop"), ("post", "/tasks/x/message"),
                                         ("get", "/tasks/x/digest"), ("post", "/tasks/x/decision")])
def test_every_other_route_needs_the_token(client, method, path):
    assert getattr(client, method)(path).status_code == 401
    bad = {"Authorization": "Bearer nope"}
    assert getattr(client, method)(path, headers=bad).status_code == 401


def test_submit_list_show_stop(client):
    r = client.post("/tasks", json={"task": "Write a README for the repo."}, headers=AUTH)
    assert r.status_code == 201
    tid = r.json()["id"]
    assert [t["id"] for t in client.get("/tasks", headers=AUTH).json()] == [tid]
    shown = client.get(f"/tasks/{tid}", headers=AUTH).json()
    assert shown["status"] == "queued" and shown["decisions"] == []
    assert client.post(f"/tasks/{tid}/stop", headers=AUTH).json() == {"stopping": True}
    assert client.get("/tasks/nope", headers=AUTH).status_code == 404


def test_message_only_to_running_tasks(client):
    tid = client.post("/tasks", json={"task": "Write a README for the repo."}, headers=AUTH).json()["id"]
    assert client.post(f"/tasks/{tid}/message", json={"text": "hi"}, headers=AUTH).status_code == 409
    client.ov.store.update(tid, status="running")
    assert client.post(f"/tasks/{tid}/message", json={"text": "hi"}, headers=AUTH).json() == {"sent": True}


def test_task_text_is_validated(client):
    assert client.post("/tasks", json={"task": "short"}, headers=AUTH).status_code == 422


def test_digest_and_decision(client):
    tid = client.post("/tasks", json={"task": "Write a README for the repo."}, headers=AUTH).json()["id"]
    assert client.get(f"/tasks/{tid}/digest?wait=9999", headers=AUTH).json()["log"] == "[#1] RUN: ls"
    assert client.ov.waited == 300  # capped
    assert client.get("/tasks/nope/digest", headers=AUTH).status_code == 404

    url = f"/tasks/{tid}/decision"
    assert client.post(url, json={"action": "done", "reason": "ok", "cursor": "c1:1"}, headers=AUTH).status_code == 409
    client.ov.store.update(tid, status="running")
    assert client.post(url, json={"action": "steer", "reason": "x"}, headers=AUTH).status_code == 422
    assert client.post(url, json={"action": "escalate", "reason": "x"}, headers=AUTH).status_code == 422
    r = client.post(url, json={"action": "steer", "reason": "lost", "message": "Run pytest.", "cursor": "c1:1"},
                    headers=AUTH)
    assert r.json() == {"applied": "steer", "ended": False}
    assert client.ov.decided == (tid, "steer", "lost", "Run pytest.", "")
    r = client.post(url, json={"action": "done", "reason": "verified", "notes": "all good", "cursor": "c1:1"},
                    headers=AUTH)
    assert r.json() == {"applied": "done", "ended": True}
    r = client.post(url, json={"action": "continue", "reason": "x"}, headers=AUTH)
    assert r.status_code == 409 and "cursor" in r.json()["detail"]
    assert client.post("/tasks/nope/decision", json={"action": "done", "reason": "x"},
                       headers=AUTH).status_code == 404


def test_a_non_ascii_authorization_header_is_refused_not_an_error(client):
    # Starlette decodes headers as latin-1; compare_digest on such a str raises TypeError.
    r = client.get("/tasks", headers={"Authorization": "Bearer \u00e9t\u00e9".encode("latin-1")})
    assert r.status_code == 401


def test_health_answers_quickly_when_openhands_hangs(client, monkeypatch):
    import overseer.api as api

    async def hang():
        await asyncio.sleep(60)

    monkeypatch.setattr(api, "HEALTH_TIMEOUT", 0.05)
    client.ov.oh.health = hang
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["openhands"] is False


def test_an_openhands_error_is_a_502(client):
    import httpx

    async def fail(tid, text):
        raise httpx.ConnectError("OpenHands is restarting")

    client.ov.message = fail
    r = client.post("/tasks/x/message", json={"text": "hi"}, headers=AUTH)
    assert r.status_code == 502 and "OpenHands" in r.json()["detail"]


def test_the_api_schema_is_not_served():
    """Caddy lets any Bearer value through; only the token may reveal more than /health."""
    with TestClient(create_app(lambda: (FakeOverseer(), TOKEN))) as c:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert c.get(path, headers={"Authorization": "Bearer x"}).status_code == 401, path
            assert c.get(path, headers=AUTH).status_code == 404, path


def test_the_body_is_not_read_before_the_token_is_checked(client):
    r = client.post("/tasks", content=b"{not json", headers={"Authorization": "Bearer x"})
    assert r.status_code == 401
    r = client.post("/tasks", json={"task": "A valid task text.", "branch": "x" * 301}, headers=AUTH)
    assert r.status_code == 422


def test_the_task_list_and_a_task_are_redacted(client):
    fake = "Zx9" * 8  # stands for a credential; not one
    # in the list the @ that makes this a URL password lies behind the cut at 120 characters
    task = "x" * 80 + f" postgres://me:{fake}{fake}@host/db"
    tid = client.post("/tasks", json={"task": task, "repository": f"https://me:{fake}@host/r"},
                      headers=AUTH).json()["id"]
    client.ov.store.update(tid, notes=f"password: {fake}", outcome=f"token={fake}",
                           report="+API_KEY=[redacted]}\n+secret=as-stored")  # redacted when written, not again
    client.ov.store.add_decision(tid, "c1", "operator", "steer", f"secret={fake}", f"use --token {fake}",
                                 f"pwd: curl -u me:{fake}", [f"DB_PASSWORD={fake}"])
    listed = client.get("/tasks", headers=AUTH)
    shown = client.get(f"/tasks/{tid}", headers=AUTH)
    assert "Zx9" not in listed.text and "Zx9" not in shown.text
    assert listed.json()[0]["task"].startswith("x" * 80) and len(listed.json()[0]["task"]) <= 120
    t = shown.json()
    assert t["id"] == tid and t["report"] == client.ov.store.task(tid)["report"] and t["started"] is None
    assert t["decisions"][0]["message"] == "use --token [redacted]"
    assert client.ov.store.task(tid)["task"] == task  # stored as submitted: the agent gets it so


@pytest.mark.parametrize("before", [6, 9, 12, 15])
def test_the_task_list_shortens_a_task_only_after_it_was_masked(client, before):
    """The second value stands across position 4000 of the task, `before` characters of it
    before that position."""
    fake, url = "Zx9" * 8, "https://me:"
    start = "token=" + "x" * 3900 + " see "
    task = start + "y" * (4000 - len(start) - len(url) - before - 1) + f" {url}{fake}@host.example/repo"
    assert task[:4000].endswith(url + fake[:before])
    client.post("/tasks", json={"task": task}, headers=AUTH)
    listed = client.get("/tasks", headers=AUTH).json()[0]["task"]
    assert "Zx9" not in listed and f"{url}[redacted]@" in listed and len(listed) <= 120


def test_the_task_list_is_made_off_the_event_loop(client, monkeypatch):
    on_the_loop = []

    def watched(call):
        def run(*args):
            try:
                asyncio.get_running_loop()
                on_the_loop.append(True)
            except RuntimeError:
                on_the_loop.append(False)
            return call(*args)

        return run

    client.post("/tasks", json={"task": "y" * 200}, headers=AUTH)
    monkeypatch.setattr(client.ov.store, "tasks", watched(client.ov.store.tasks))
    monkeypatch.setattr(api, "redact", watched(api.redact))
    assert client.get("/tasks", headers=AUTH).json()[0]["task"] == "y" * 120
    assert len(on_the_loop) > 1 and not any(on_the_loop)


def test_an_openhands_error_of_two_lines_is_redacted(client):
    import httpx

    async def fail(tid, text):
        raise httpx.ConnectError("password: |\n  " + "Zx9" * 8)

    client.ov.message = fail
    r = client.post("/tasks/x/message", json={"text": "hi"}, headers=AUTH)
    assert r.status_code == 502 and "Zx9" not in r.text and "[redacted]" in r.text


def test_an_openhands_error_is_redacted(client):
    import httpx

    async def fail(tid, text):
        raise httpx.ConnectError(f"no route to http://me:{'Zx9' * 8}@openhands:3000")

    client.ov.message = fail
    r = client.post("/tasks/x/message", json={"text": "hi"}, headers=AUTH)
    assert r.status_code == 502 and "Zx9" not in r.text and "[redacted]" in r.text
