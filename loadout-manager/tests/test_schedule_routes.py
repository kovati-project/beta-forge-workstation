"""
FR-04 / issue #122 - the /schedule routes must be reachable when a UI build
(static/index.html) is present, and scheduled runs must not fail silently.

The StaticFiles mount at "/" swallows any route registered after it, so the
mount has to be the last registration. The UI-present app is built by importing
a second copy of main.py while a dummy static/index.html exists.
"""

import asyncio
import importlib.util
import sys

import pytest
from fastapi.testclient import TestClient

from test_vram_gate import _run_one_scheduler_pass


@pytest.fixture
def ui_client(main_module, tmp_path, monkeypatch):
    # A scratch static dir, so a real UI build in loadout-manager/static (a
    # gitignored artifact present on dev boxes) neither breaks nor is touched
    # by these tests.
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html><body>dummy-ui</body></html>")
    monkeypatch.setenv("LOADOUT_STATIC_DIR", str(static))
    # Loading a second main.py rebinds what the first one set in api/*.
    from api import access, llm_proxy, secrets
    for mod, name in ((access, "STATIC_DIR"), (llm_proxy, "_host"), (secrets, "_host")):
        monkeypatch.setattr(mod, name, getattr(mod, name))
    spec = importlib.util.spec_from_file_location("main_with_ui", main_module.__file__)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["main_with_ui"] = mod
    try:
        spec.loader.exec_module(mod)
        assert mod.STATIC_DIR == static
        yield TestClient(mod.app), mod
    finally:
        sys.modules.pop("main_with_ui", None)


def test_schedule_routes_work_with_ui_build_present(ui_client, monkeypatch, tmp_path):
    client, mod = ui_client
    monkeypatch.setattr(mod, "SCHEDULE_PATH", tmp_path / "schedule.json")
    monkeypatch.setattr(mod, "schedule", [])

    assert client.get("/schedule").status_code == 200

    r = client.post("/schedule", json={"profile": "idle", "time": "03:00"})
    assert r.status_code == 200, r.text
    entry_id = r.json()["id"]
    assert [e["id"] for e in client.get("/schedule").json()["schedule"]] == [entry_id]

    assert client.delete(f"/schedule/{entry_id}").status_code == 200
    assert client.get("/schedule").json()["schedule"] == []


def test_ui_is_still_served_at_root(ui_client):
    client, _ = ui_client
    r = client.get("/")
    assert r.status_code == 200 and "dummy-ui" in r.text
    assert r.headers["cache-control"] == "no-cache"  # api/ui_files.py
    assert client.get("/health").status_code == 200


# -- POST /schedule checks the type of every field -----------------------------

_GOOD = {"profile": "idle", "time": "03:00"}


@pytest.mark.parametrize("change, field", [
    ({"profile": None}, "profile"), ({"profile": ""}, "profile"),
    ({"profile": 7}, "profile"), ({"profile": True}, "profile"),
    ({"profile": ["idle"]}, "profile"), ({"profile": {"name": "idle"}}, "profile"),
    ({"profile": "no-such-loadout"}, "Unknown profile"),
    ({"time": None}, "time"), ({"time": 700}, "time"), ({"time": ["03:00"]}, "time"),
    ({"enabled": "false"}, "enabled"), ({"enabled": "true"}, "enabled"),
    ({"enabled": 0}, "enabled"), ({"enabled": 1}, "enabled"),
    ({"enabled": None}, "enabled"), ({"enabled": []}, "enabled"),
])
def test_wrong_field_is_refused_with_422(lm, monkeypatch, tmp_path, change, field):
    path = tmp_path / "schedule.json"
    monkeypatch.setattr(lm.main, "SCHEDULE_PATH", path)
    r = lm.client.post("/schedule", json={**_GOOD, **change})
    assert r.status_code == 422, r.text
    assert field in r.json()["detail"]["message"]
    assert lm.main.schedule == [] and not path.exists()


@pytest.mark.parametrize("missing", ["profile", "time"])
def test_missing_required_field_is_refused_with_422(lm, missing):
    body = {k: v for k, v in _GOOD.items() if k != missing}
    r = lm.client.post("/schedule", json=body)
    assert r.status_code == 422, r.text
    assert missing in r.json()["detail"]["message"]


@pytest.mark.parametrize("extra, stored", [
    ({}, True), ({"enabled": True}, True), ({"enabled": False}, False)])
def test_boolean_enabled_is_stored_as_sent(lm, monkeypatch, tmp_path, extra, stored):
    monkeypatch.setattr(lm.main, "SCHEDULE_PATH", tmp_path / "schedule.json")
    r = lm.client.post("/schedule", json={**_GOOD, **extra})
    assert r.status_code == 200, r.text
    assert r.json()["enabled"] is stored
    assert lm.main.schedule[0]["enabled"] is stored


# -- Refused scheduled runs are recorded, not silently "fired" ----------------

@pytest.mark.anyio
async def test_refused_scheduled_run_is_marked_failed_with_reason(lm, monkeypatch):
    lm.set_free(1)  # training-lora-text cannot fit
    await _run_one_scheduler_pass(lm, monkeypatch, "training-lora-text")
    entry = lm.main.schedule[0]
    assert entry["last_status"] == "failed"
    assert entry["last_error"]
    assert lm.docker.calls == []


@pytest.mark.anyio
async def test_accepted_scheduled_run_is_marked_fired(lm, monkeypatch):
    await _run_one_scheduler_pass(lm, monkeypatch, "training-lora-text")
    entry = lm.main.schedule[0]
    assert entry["last_status"] == "fired" and entry["last_error"] is None


@pytest.mark.anyio
async def test_switch_task_is_referenced_until_done(lm, monkeypatch):
    await _run_one_scheduler_pass(lm, monkeypatch, "training-lora-text")
    await asyncio.sleep(0)
    assert lm.main._switch_tasks == set()  # discarded by the done-callback


# -- last_error is cleared when a new switch starts ---------------------------

@pytest.mark.anyio
async def test_new_switch_clears_stale_last_error(lm, monkeypatch):
    lm.state["last_error"] = "stale failure from an earlier switch"
    seen = []
    orig = lm.main.broadcast_state

    async def spy():
        seen.append(lm.state["last_error"])
        await orig()

    monkeypatch.setattr(lm.main, "broadcast_state", spy)
    assert lm.main._claim_switch()
    await lm.main.do_switch("idle")
    assert seen[0] is None
