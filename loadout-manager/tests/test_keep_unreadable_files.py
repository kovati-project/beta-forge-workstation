"""
State files that are there and cannot be used are not saved over: the alert
history, the assistant config, the switch schedule, state.json, the custom
loadouts and the API keys.

Nothing from ``api`` is imported at module level.
"""

import asyncio
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_vram_gate import _FixedDatetime, _StopLoop

SECRET = "hunter2-9f3a"
DEEP = "[" * 100_000 + "]" * 100_000
HUGE = "9" * 5000


def _warnings(caplog, logger):
    return [r.getMessage() for r in caplog.records
            if r.name == logger and r.levelno >= logging.WARNING]


def _fail_reads(monkeypatch, path, times):
    """The next ``times`` reads of ``path`` fail as on a busy or faulty host."""
    real_read, real_open, left = Path.read_bytes, open, [times]

    def failing(target):
        if str(target) == str(path) and left[0]:
            left[0] -= 1
            raise OSError(5, "I/O error")

    def read_bytes(self):
        failing(self)
        return real_read(self)

    def opening(file, mode="r", *a, **kw):
        if "r" in mode:
            failing(file)
        return real_open(file, mode, *a, **kw)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr("builtins.open", opening)


# ── alert history ────────────────────────────────────────────────────────────

def _record(name, **over):
    stamp = "2999-01-01T00:00:00Z"
    return {"id": f"{name}:{stamp}", "name": name, "status": "firing", "severity": "warning",
            "summary": "", "description": "", "instance": "", "fired_at": stamp,
            "resolved_at": None, "duration": None, "last_seen": stamp, **over}


@pytest.fixture
def alerts(lm, monkeypatch, tmp_path):
    from api import alerts as mod, notify
    path = tmp_path / "history" / "alert-history.json"
    path.parent.mkdir()
    monkeypatch.setattr(mod, "ALERT_HISTORY_PATH", path)
    monkeypatch.setattr(mod, "_history", {})
    monkeypatch.setattr(mod, "_loaded", False)
    sent = []
    monkeypatch.setattr(notify, "schedule", sent.append)

    async def unreachable():
        return None
    monkeypatch.setattr(mod, "_fetch_alertmanager", unreachable)

    def fire(name):
        r = lm.client.post("/api/alerts/webhook", json={"version": "4", "alerts": [
            {"status": "firing", "labels": {"alertname": name}, "fingerprint": name}]})
        assert r.status_code == 200 and r.json()["recorded"] == 1, r.text

    def names():
        r = lm.client.get("/api/alerts/history")
        assert r.status_code == 200, r.text
        return sorted(a["name"] for a in r.json()["alerts"])

    def stored(file=path):
        return sorted(a["name"] for a in json.loads(file.read_text())["alerts"])

    def restart():
        mod._history.clear()
        mod._loaded = False

    return SimpleNamespace(client=lm.client, mod=mod, path=path, sent=sent, fire=fire,
                           names=names, stored=stored, restart=restart,
                           copy=path.with_name(path.name + ".damaged"))


def test_one_failed_read_does_not_replace_the_history(alerts, monkeypatch):
    alerts.fire("old")
    alerts.restart()
    before = alerts.path.read_bytes()
    _fail_reads(monkeypatch, alerts.path, 1)
    alerts.fire("during")
    assert alerts.path.read_bytes() == before and len(alerts.sent) == 2
    alerts.fire("after")            # the next use reads it again: no restart
    assert alerts.names() == ["after", "during", "old"] == alerts.stored()


def test_a_read_that_recovers_on_a_page_view_saves_what_was_kept(alerts, monkeypatch):
    alerts.fire("old")
    alerts.restart()
    _fail_reads(monkeypatch, alerts.path, 1)
    alerts.fire("during")
    assert alerts.names() == ["during", "old"] == alerts.stored()


def test_unreadable_history_is_503_and_kept_while_alerts_go_on(alerts, caplog):
    alerts.path.mkdir()
    with caplog.at_level(logging.WARNING, logger="api.alerts"):
        r = alerts.client.get("/api/alerts/history")
        assert r.status_code == 503 and str(alerts.path) not in r.text
        r = alerts.client.get("/api/alerts")        # [] would read as "all clear"
        assert r.status_code == 503, r.text
        alerts.fire("new")
    assert len(alerts.sent) == 1
    live = alerts.client.get("/api/alerts").json()
    assert [(a["name"], a["source"]) for a in live] == [("new", "history")]
    assert alerts.path.is_dir() and not alerts.copy.exists()
    # once for the file, once for the partial list
    assert len(_warnings(caplog, "api.alerts")) == 2
    assert "older ones may be missing" in _warnings(caplog, "api.alerts")[1]


DAMAGED = {
    "not JSON": b'{"alerts": [',
    "not UTF-8": b'{"alerts": "\xff"}',
    "a list": b"[1]",
    "a string": b'"abc"',
    "alerts no list": b'{"alerts": {"a": 1}}',
    "another object": b'{"something": 1}',
    "deeply nested": DEEP.encode(),
    "huge number": b'{"alerts": [], "n": ' + HUGE.encode() + b"}",
}


@pytest.mark.parametrize("content", DAMAGED.values(), ids=DAMAGED.keys())
def test_damaged_history_is_kept_once_and_a_new_one_started(alerts, content):
    alerts.path.write_bytes(content)
    alerts.path.chmod(0o640)
    alerts.fire("new")
    alerts.fire("newer")
    alerts.restart()
    assert alerts.names() == ["new", "newer"] == alerts.stored() and len(alerts.sent) == 2
    assert alerts.copy.read_bytes() == content
    assert alerts.copy.stat().st_mode & 0o777 == 0o640
    assert sorted(p.name for p in alerts.path.parent.iterdir()) == [
        alerts.path.name, alerts.copy.name]


@pytest.mark.parametrize("bad", ["abc", {}, {"id": "x"}, _record("x", last_seen=5),
                                 _record("x", status=None), _record("x", resolved_at=5)])
def test_one_bad_record_costs_itself_and_the_file_is_kept(alerts, bad):
    content = json.dumps({"alerts": [_record("good"), bad]})
    alerts.path.write_text(content)
    assert alerts.names() == ["good"] == alerts.stored()
    assert alerts.copy.read_text() == content
    assert alerts.client.get("/api/alerts").status_code == 200


def test_earlier_copies_are_never_replaced_and_do_not_pile_up(alerts):
    for n in range(1, 4):
        alerts.path.write_text(f"damage {n}")
        alerts.restart()
        alerts.fire(f"a{n}")
    copies = [alerts.path.with_name(alerts.path.name + s)
              for s in (".damaged", ".damaged-2", ".damaged-3")]
    assert [p.read_text() for p in copies] == ["damage 1", "damage 2", "damage 3"]
    alerts.path.write_text("damage 4")
    alerts.restart()
    alerts.fire("a4")               # no name left: neither moved nor saved over
    assert alerts.path.read_text() == "damage 4" and len(alerts.sent) == 4
    assert alerts.client.get("/api/alerts/history").status_code == 503
    assert [p.read_text() for p in copies] == ["damage 1", "damage 2", "damage 3"]
    assert len(list(alerts.path.parent.iterdir())) == 4


def test_history_that_cannot_be_set_aside_is_left_alone(alerts, monkeypatch):
    alerts.path.write_text("{not json")

    def refuse(*_):
        raise PermissionError(13, "denied")
    monkeypatch.setattr(os, "rename", refuse)
    alerts.fire("new")
    assert alerts.path.read_text() == "{not json" and len(alerts.sent) == 1


@pytest.mark.parametrize("content", [None, "", "\n", "{}"])
def test_missing_or_empty_history_is_a_fresh_one(alerts, content):
    if content is not None:
        alerts.path.write_text(content)
    assert alerts.names() == []
    assert alerts.client.get("/api/alerts").json() == []
    alerts.fire("new")
    assert alerts.stored() == ["new"] and not alerts.copy.exists()


# ── assistant config ─────────────────────────────────────────────────────────

def _config(**over):
    return {"provider": "openai", "base_url": "http://192.168.1.20:8000/v1", "model": "m",
            "api_key": SECRET, "runs_on": "external", "timeout_s": 60, **over}


def _store(configs, active="local", **over):
    return json.dumps({"version": 2, "active": active, "configs": configs, **over})


@pytest.fixture
def assistant(lm):
    path = lm.main.assistant_api.CONFIG_PATH
    return SimpleNamespace(client=lm.client, api=lm.main.assistant_api, path=path)


WRITES = [
    ("put", "/api/assistant/config", {"model": "x"}),
    ("put", "/api/assistant/configs/local", {"model": "x"}),
    ("post", "/api/assistant/configs", {"name": "new", "base_url": "http://192.168.1.21:8000"}),
    ("post", "/api/assistant/configs/other/activate", None),
    ("delete", "/api/assistant/configs/other", None),
]
READS = [
    ("get", "/api/assistant/config", None),
    ("get", "/api/assistant/configs", None),
    ("post", "/api/assistant/test", {}),
    ("post", "/api/assistant/configs/local/test", {}),
    ("post", "/api/assistant/chat", {"messages": [{"role": "user", "content": "hi"}]}),
]


def _call(client, method, url, body):
    return client.request(method.upper(), url, **({} if body is None else {"json": body}))


UNUSABLE_FILES = {
    "not JSON": '{"api_key": "' + SECRET,
    "not an object": '["' + SECRET + '"]',
    "deeply nested": DEEP,
    "huge number": '{"timeout_s": ' + HUGE + "}",
    "configs no object": '{"version": 2, "configs": ["' + SECRET + '"]}',
    "no configs": '{"version": 2, "active": "local"}',
    "no usable config": _store({"My Config": _config()}),
    "active unusable": _store({"local": _config(provider="gemini"), "other": _config()}),
    "active misnamed": _store({"Local": _config(), "other": _config()}, active="Local"),
    "old file, unknown provider": json.dumps(_config(provider="Anthropic")),
}


@pytest.mark.parametrize("content", UNUSABLE_FILES.values(), ids=UNUSABLE_FILES.keys())
def test_unusable_assistant_config_is_503_and_kept(assistant, caplog, content):
    assistant.path.write_text(content)
    with caplog.at_level(logging.WARNING):
        for method, url, body in READS + WRITES:
            r = _call(assistant.client, method, url, body)
            assert r.status_code == 503, (method, url, r.text)
            assert SECRET not in r.text and str(assistant.path) not in r.text
    assert assistant.path.read_text() == content
    assert not list(assistant.path.parent.glob("assistant.json.*"))
    assert _warnings(caplog, "api.assistant") and SECRET not in caplog.text


def test_one_config_that_cannot_be_used_stops_saving_not_reading(assistant):
    content = _store({"local": _config(), "other": _config(),
                      "later": _config(provider="from-a-newer-release")})
    assistant.path.write_text(content)
    for method, url, body in READS[:2]:
        assert _call(assistant.client, method, url, body).status_code == 200, url
    for method, url, body in WRITES + [("put", "/api/assistant/configs/later", {"model": "x"})]:
        r = _call(assistant.client, method, url, body)
        assert r.status_code == 503 and "nothing is saved" in r.text, (url, r.text)
    assert assistant.path.read_text() == content


def test_one_failed_read_does_not_replace_the_assistant_config(assistant, monkeypatch):
    content = _store({"local": _config(), "other": _config()})
    assistant.path.write_text(content)
    _fail_reads(monkeypatch, assistant.path, 1)
    r = assistant.client.post("/api/assistant/configs",
                              json={"name": "new", "base_url": "http://192.168.1.21:8000"})
    assert r.status_code == 503 and assistant.path.read_text() == content
    assert assistant.client.put("/api/assistant/config", json={"model": "x"}).status_code == 200
    saved = json.loads(assistant.path.read_text())["configs"]
    assert sorted(saved) == ["local", "other"] and saved["local"]["api_key"] == SECRET


def test_confirm_on_an_unusable_config_keeps_the_proposal(assistant):
    assistant.path.write_text("{not json")
    proposal = assistant.api.create_proposal("stop", None, "Stop")
    r = assistant.client.post("/api/assistant/confirm", json={"id": proposal["id"]})
    assert r.status_code == 503, r.text
    assert assistant.api.take_proposal(proposal["id"])


@pytest.mark.parametrize("content", [None, "", "\n"])
def test_missing_or_empty_assistant_config_is_a_fresh_install(assistant, content):
    if content is not None:
        assistant.path.write_text(content)
    assert assistant.client.get("/api/assistant/config").json()["name"] == "default"
    assert assistant.client.put("/api/assistant/config", json={"model": "x"}).status_code == 200


# ── switch schedule ──────────────────────────────────────────────────────────

def _entry(**over):
    return {"id": "sch-1", "profile": "idle", "time": "03:00", "days": None, "enabled": True,
            **over}


@pytest.fixture
def schedule(lm, monkeypatch, tmp_path):
    main = lm.main
    path = tmp_path / "schedule.json"
    monkeypatch.setattr(main, "SCHEDULE_PATH", path)
    main._last_fired.clear()

    async def scheduler_pass(times=1):
        monkeypatch.setattr(main, "datetime", _FixedDatetime)     # 03:00
        left = [times]

        async def sleep(delay):
            if delay == 30:
                left[0] -= 1
                if not left[0]:
                    raise _StopLoop()
        lm.sleep_hook = sleep
        with pytest.raises(_StopLoop):
            await main.scheduler_loop()
        await asyncio.gather(*lm.tasks)

    return SimpleNamespace(main=main, path=path, client=lm.client, run=scheduler_pass, lm=lm)


def _schedule_refused(schedule, content):
    for method, url, body in (("get", "/schedule", None),
                              ("post", "/schedule", {"profile": "idle", "time": "04:00"}),
                              ("delete", "/schedule/sch-1", None)):
        r = _call(schedule.client, method, url, body)
        assert r.status_code == 503, (method, r.text)
        assert str(schedule.path) not in r.text
    assert schedule.path.read_text() == content


BAD_SCHEDULES = {
    "not JSON": "[{",
    "an object": '{"id": "sch-1"}',
    "deeply nested": DEEP,
    "huge number": "[" + HUGE + "]",
    "an entry that is no object": json.dumps([_entry(), "x"]),
    "no id": json.dumps([_entry(), {"profile": "idle", "time": "03:00"}]),
    "profile no text": json.dumps([_entry(), _entry(id="sch-2", profile=["idle"])]),
    "time no text": json.dumps([_entry(), _entry(id="sch-2", time=300)]),
    "days no list": json.dumps([_entry(), _entry(id="sch-2", days=5)]),
}


@pytest.mark.anyio
@pytest.mark.parametrize("content", BAD_SCHEDULES.values(), ids=BAD_SCHEDULES.keys())
async def test_unusable_schedule_runs_nothing_and_is_kept(schedule, content):
    schedule.path.write_text(content)
    schedule.main.load_schedule()
    assert schedule.main.schedule == []
    await schedule.run()
    assert schedule.lm.docker.writes == []
    await asyncio.to_thread(_schedule_refused, schedule, content)


def test_one_failed_read_of_the_schedule_recovers_by_itself(schedule, monkeypatch):
    content = json.dumps([_entry()])
    schedule.path.write_text(content)
    _fail_reads(monkeypatch, schedule.path, 1)
    schedule.main.load_schedule()           # start-up
    r = schedule.client.post("/schedule", json={"profile": "idle", "time": "04:00"})
    assert r.status_code == 200, r.text
    ids = [e["id"] for e in json.loads(schedule.path.read_text())]
    assert ids == ["sch-1", r.json()["id"]]


@pytest.mark.anyio
async def test_the_scheduler_reads_a_schedule_again_and_runs_it(schedule, monkeypatch):
    schedule.path.write_text(json.dumps([_entry()]))
    _fail_reads(monkeypatch, schedule.path, 2)
    schedule.main.load_schedule()           # start-up; the first pass fails too
    await schedule.run(times=2)
    assert schedule.main.schedule[0]["last_status"] == "fired"
    assert json.loads(schedule.path.read_text())[0]["last_status"] == "fired"


def test_a_loadout_is_not_deleted_while_the_schedule_cannot_be_read(schedule):
    assert schedule.client.post("/loadouts", json={
        "name": "mine", "description": "d", "services": ["comfyui"],
        "vram_required_gb": 8}).status_code == 201
    schedule.path.write_text("[{")
    schedule.main.load_schedule()
    r = schedule.client.delete("/loadouts/mine")
    assert r.status_code == 503, r.text
    assert "mine" in schedule.client.get("/loadouts").json()


@pytest.mark.parametrize("content", [None, "", "\n", "[]"])
def test_missing_or_empty_schedule_is_a_fresh_one(schedule, content):
    if content is not None:
        schedule.path.write_text(content)
    schedule.main.load_schedule()
    assert schedule.client.get("/schedule").json()["schedule"] == []
    assert schedule.client.post("/schedule",
                                json={"profile": "idle", "time": "04:00"}).status_code == 200


# ── state.json ───────────────────────────────────────────────────────────────

@pytest.fixture
def state_file(lm, monkeypatch, tmp_path):
    path = tmp_path / "state" / "state.json"
    path.parent.mkdir()
    monkeypatch.setattr(lm.main, "STATE_PATH", path)
    return SimpleNamespace(main=lm.main, path=path, copy=path.with_name("state.json.damaged"))


RECORDED = json.dumps({"active_profile": "inference-4gpu", "last_switched": 5.0,
                       "running_services": ["vllm-4gpu"]})


@pytest.mark.parametrize("content", ["{not json", "[1]", DEEP, HUGE])
def test_damaged_state_file_is_kept_before_the_next_save(state_file, content):
    state_file.path.write_text(content)
    state_file.main.load_state()
    state_file.main.save_state()
    state_file.main.save_state()
    assert state_file.copy.read_text() == content
    assert json.loads(state_file.path.read_text())["active_profile"] is None
    assert len(list(state_file.path.parent.iterdir())) == 2


def test_state_file_that_failed_once_is_read_again(state_file, monkeypatch):
    state_file.path.write_text(RECORDED)
    _fail_reads(monkeypatch, state_file.path, 1)
    state_file.main.load_state()
    assert state_file.main.state["active_profile"] is None
    state_file.main._retry_state_read()
    assert state_file.main.state["active_profile"] == "inference-4gpu"
    state_file.main.save_state()
    assert not state_file.copy.exists()


def test_no_read_again_during_a_switch_or_after_a_save(state_file):
    state_file.path.write_text("{not json")
    state_file.main.load_state()
    state_file.path.write_text(RECORDED)
    state_file.main.state["switching"] = True
    state_file.main._retry_state_read()
    assert state_file.main.state["switching"] and not state_file.main.state["active_profile"]
    state_file.main.save_state()            # keeps what it did not read
    state_file.main.state["switching"] = False
    state_file.main._retry_state_read()
    assert state_file.main.state["active_profile"] is None
    assert state_file.copy.read_text() == RECORDED


def test_an_old_state_file_is_not_read_over_a_save_that_failed(state_file, monkeypatch):
    state_file.path.write_text(RECORDED)
    _fail_reads(monkeypatch, state_file.path, 1)
    state_file.main.load_state()

    def refuse(*_):
        raise PermissionError(13, "denied")
    with monkeypatch.context() as m:
        m.setattr(os, "rename", refuse)
        state_file.main.state["active_profile"] = "idle"
        state_file.main.save_state()
    state_file.main._retry_state_read()
    assert state_file.main.state["active_profile"] == "idle"
    assert state_file.path.read_text() == RECORDED
    state_file.main.save_state()            # the next one that works keeps it
    assert state_file.copy.read_text() == RECORDED
    assert json.loads(state_file.path.read_text())["active_profile"] == "idle"


@pytest.mark.anyio
async def test_the_scheduler_loop_reads_the_state_file_again(state_file, lm, monkeypatch):
    state_file.path.write_text(RECORDED)
    _fail_reads(monkeypatch, state_file.path, 1)
    state_file.main.load_state()

    async def sleep(delay):
        raise _StopLoop()
    lm.sleep_hook = sleep
    with pytest.raises(_StopLoop):
        await state_file.main.scheduler_loop()
    assert state_file.main.state["active_profile"] == "inference-4gpu"


def test_the_record_is_read_again_before_a_running_loadout_is_adopted(state_file, lm, monkeypatch):
    state_file.path.write_text(RECORDED)
    _fail_reads(monkeypatch, state_file.path, 1)
    state_file.main.load_state()
    state_file.main.reconcile_state()
    assert state_file.main.state["active_profile"] == "inference-4gpu"
    assert lm.docker.calls == [] and not state_file.copy.exists()


@pytest.mark.parametrize("content", [None, ""])
def test_missing_or_empty_state_file_starts_cold(state_file, content):
    if content is not None:
        state_file.path.write_text(content)
    state_file.main.load_state()
    state_file.main.save_state()
    assert not state_file.copy.exists()


# ── custom loadouts ──────────────────────────────────────────────────────────

LOADOUT = {"name": "mine", "description": "d", "services": ["comfyui"], "vram_required_gb": 8}


@pytest.mark.parametrize("content", ["- a\n- b\n", "just text\n", "loadout: {mine: {}}\n"])
def test_custom_loadouts_file_of_another_shape_is_not_saved_over(lm, content):
    path = lm.main.custom_loadouts.CUSTOM_PATH
    path.write_text(content)
    assert lm.client.post("/loadouts", json=LOADOUT).status_code == 500
    assert path.read_text() == content
    assert "(custom loadouts file)" in lm.client.get("/loadouts/catalog").json()["skipped"]


@pytest.mark.parametrize("content", ["", "# nothing yet\n", "{}\n", "loadouts:\n"])
def test_empty_custom_loadouts_file_is_a_fresh_one(lm, content):
    lm.main.custom_loadouts.CUSTOM_PATH.write_text(content)
    assert lm.client.post("/loadouts", json=LOADOUT).status_code == 201


# ── API keys ─────────────────────────────────────────────────────────────────

@pytest.fixture
def keys(lm, monkeypatch, tmp_path):
    from api import keys as mod
    path = tmp_path / "api_keys.json"
    monkeypatch.setattr(mod, "KEYS_FILE", str(path))
    return SimpleNamespace(mod=mod, path=path, client=lm.client, lm=lm)


ROUTES = [("get", "/api/keys"), ("post", "/api/keys/generate?name=new"),
          ("post", "/api/keys/good/touch"), ("delete", "/api/keys/good")]


def _refused_routes(keys, content):
    for method, url in ROUTES:
        r = getattr(keys.client, method)(url)
        assert r.status_code == 503, (method, url, r.text)
    assert keys.path.read_text() == content


@pytest.mark.parametrize("content", [
    '{"a": "x"}', '{"a": ' + HUGE + "}", DEEP, '{"a": ' + DEEP + "}",
    '{"a": {"x": ' + "[" * 3000 + "]" * 3000 + "}}",        # parses, too deep to copy
], ids=["entry no object", "huge number", "deep", "deep entry", "deep field"])
def test_broken_key_file_is_unreadable_not_a_500(keys, content):
    keys.path.write_text(content)
    assert keys.mod.verify_api_key("nk_x") is None
    assert keys.mod.key_count() is None
    _refused_routes(keys, content)
    with pytest.raises(Exception) as e:
        keys.mod.create_key("admin", only_if_empty=True)
    assert e.value.status_code == 409
    assert keys.path.read_text() == content


BAD_ENTRIES = {
    "no object": '"x"',
    "null": "null",
    "hash no text": '{"hash": 5}',
    "hash not ASCII": '{"hash": "\\u00e9"}',
    "hash null": '{"hash": null}',
    "prefix no text": '{"prefix": 5}',
    "scope no text": '{"scope": {}}',
    "scope false": '{"scope": false}',          # would have been an admin key
    "created not a time": '{"created": NaN}',
    "last used no text": '{"last_used": [1]}',
    "raw key no text": '{"key": 5}',
    "lone surrogate": '{"created": "\\ud800"}',
}


@pytest.mark.parametrize("bad", BAD_ENTRIES.values(), ids=BAD_ENTRIES.keys())
def test_one_bad_entry_is_refused_and_the_others_still_work(keys, caplog, bad):
    # "good" is a legacy entry with its raw key: reading it would rewrite the file
    good = "nk_" + "g" * 40
    content = '{"bad": ' + bad + ', "good": {"key": "' + good + '", "created": "then"}}'
    keys.path.write_text(content)
    with caplog.at_level(logging.WARNING, logger="api.keys"):
        assert keys.mod.verify_api_key("nk_x") is None
        assert keys.mod.verify_api_key(good) == "good"      # and no last_used is written
    assert keys.path.read_text() == content
    assert good not in caplog.text and "entry number 1" in caplog.text
    _refused_routes(keys, content)
    with pytest.raises(Exception) as e:
        keys.mod.create_key("admin", only_if_empty=True)
    assert e.value.status_code == 409 and "already exist" in e.value.detail


def test_a_repaired_key_file_works_again_without_a_restart(keys):
    keys.path.write_text('{"bad": 1}')
    assert keys.client.get("/api/keys").status_code == 503
    keys.path.write_text("{}")
    assert keys.client.get("/api/keys").json() == {"keys": [], "count": 0}


@pytest.mark.parametrize("content", ["{not json", '{"bad": 1}', None],
                         ids=["unreadable", "no usable entry", "no file"])
def test_startup_suggests_bootstrap_only_when_it_would_work(keys, caplog, monkeypatch, content):
    from api import access
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "true")
    if content is not None:
        keys.path.write_text(content)
    with caplog.at_level(logging.INFO, logger="api.access"):
        access.log_startup_posture()
    text = "\n".join(_warnings(caplog, "api.access"))
    assert ("No API keys exist" in text and "keys/bootstrap" in text) == (content is None)
    assert ("repair the file on the host" in text) == (content is not None)
    assert "0 API key(s)" in caplog.text


def test_startup_counts_the_keys_that_work_next_to_a_bad_entry(keys, caplog, monkeypatch):
    from api import access
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "true")
    keys.path.write_text('{"bad": 1, "good": {"hash": "abc"}}')
    with caplog.at_level(logging.INFO, logger="api.access"):
        access.log_startup_posture()
    assert keys.mod.key_count() == 1 and "1 API key(s)" in caplog.text
    assert "No API keys exist" not in caplog.text and "repair the file on" not in caplog.text
