"""
A docker/.env that exists but cannot be read fails closed (api/access.py).

Four ways to break it: no permission, bytes that are not UTF-8, an I/O error in
the middle of the read, and an unfinished write. The settings as last read stay in
effect; with sign-in on in them, or with nothing read since start, what needs
sign-in is refused with 503.
"""

import asyncio
import errno
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

CADDY_IP = "172.29.250.254"
LAN_IP = "192.168.1.50"
MARKER = "fake-content-marker-9d2f"      # in every file: must reach no response or log
ON = f"LOADOUT_REQUIRE_AUTH=true\nPOSTGRES_PASSWORD={MARKER}\n"
OFF = f"LOADOUT_REQUIRE_AUTH=false\nPOSTGRES_PASSWORD={MARKER}\n"
IDENTITY = {"X-Authentik-Username": "alice", "X-Authentik-Groups": "authentik Admins"}
BROKEN = {"permission": "PermissionError", "undecodable": "UnicodeDecodeError",
          "io-error": "OSError", "unfinished": "UnfinishedWrite"}
COPY = ".env.bak-write-Ab12Cd"
PART = f"POSTGRES_PASSWORD={MARKER}\n"      # a file that holds only a part
WHOLE = PART + "WORKSTATION_HOST=box.example.test\nLOADOUT_REQUIRE_AUTH=true\n"
LIB = Path(__file__).resolve().parents[2] / "scripts" / "lib" / "env-file.sh"
_RUN = subprocess.run       # the harness (`lm`) replaces it


def _copy(env_file, text, place=".", age=3600, name=COPY):
    """A file beside docker/.env (or in docker/env-pending) written ``age`` seconds ago."""
    copy = env_file.parent / place / name
    copy.parent.mkdir(exist_ok=True)
    copy.write_text(text)
    _aged(copy, age)
    return copy


def _aged(path, age):
    then = time.time() - age
    os.utime(path, (then, then))


@pytest.fixture
def access(lm, monkeypatch, tmp_path):
    from api import access as access_mod
    from api import keys as keys_mod
    monkeypatch.setattr(keys_mod, "KEYS_FILE", str(tmp_path / "api_keys.json"))
    monkeypatch.setattr(access_mod, "ENV_FILE", tmp_path / ".env")
    for var in ("LOADOUT_REQUIRE_AUTH", "LOADOUT_TRUSTED_PROXIES", "KOVATI_OS_MODE",
                "CADDY_LOADOUT_IP", "ALERTMANAGER_WEBHOOK_TOKEN", "LLM_PROXY_API_KEY",
                "LLM_PROXY_LAN_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    # as in a process that has read nothing yet (importing the app read "no file")
    monkeypatch.setattr(access_mod, "_last_read", None)
    monkeypatch.setattr(access_mod, "_read_error", None)
    return access_mod


@pytest.fixture
def break_env(access, monkeypatch):
    """break_env(kind) makes reading ENV_FILE fail; .repair(text) makes it work again."""
    from api import envfile

    class Breaker:
        def __call__(self, kind, text=ON):
            path = access.ENV_FILE
            if kind == "unfinished":        # the copy of a write that stopped part-way
                path.write_text(PART)
                _copy(path, text)
                return
            if kind == "undecodable":
                path.write_bytes(text.encode() + b"BAD=\xff\xfe\n")
                return
            path.write_text(text)
            if kind == "permission":
                path.chmod(0)
                if os.access(path, os.R_OK):
                    pytest.skip("this user reads the file whatever its mode (root)")
                return
            real = open

            class FailsMidRead:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def read(self):
                    raise OSError(errno.EIO, f"I/O error after {MARKER}")

            def failing(file, *a, **kw):
                return FailsMidRead() if str(file) == str(path) else real(file, *a, **kw)

            monkeypatch.setattr(envfile, "open", failing, raising=False)

        def repair(self, text):
            monkeypatch.delattr(envfile, "open", raising=False)
            if access.ENV_FILE.exists():
                access.ENV_FILE.chmod(0o600)
            access.ENV_FILE.write_text(text)
            (access.ENV_FILE.parent / COPY).unlink(missing_ok=True)

    breaker = Breaker()
    yield breaker
    if access.ENV_FILE.is_file():
        access.ENV_FILE.chmod(0o600)


def _client(lm, host=LAN_IP):
    return TestClient(lm.main.app, client=(host, 50000))


def _make_key():
    from api import keys
    raw = f"{keys.KEY_PREFIX}test-ci-0123456789abcdef"
    keys._save_keys({"ci": {"hash": keys._hash(raw), "prefix": raw[:10],
                            "created": "2026-01-01T00:00:00Z", "last_used": None}})
    return {"X-API-Key": raw}


def _assert_unavailable(access, response):
    assert response.status_code == 503
    assert response.json() == {"detail": {"message": access.UNAVAILABLE_MESSAGE}}
    assert MARKER not in response.text


def _errors(caplog):
    return [r.getMessage() for r in caplog.records
            if r.name == "api.access" and r.levelno >= logging.ERROR]


# ── never read since start ───────────────────────────────────────────────────

@pytest.mark.parametrize("kind", BROKEN)
def test_nothing_read_since_start_refuses_what_needs_sign_in(lm, access, break_env, kind):
    key = _make_key()
    break_env(kind, OFF)          # even "off": it cannot be known
    lan, caddy = _client(lm), _client(lm, CADDY_IP)
    for response in (lan.get("/api/keys"), lan.post("/stop"), lan.get("/api/keys", headers=key),
                     caddy.post("/stop", headers=IDENTITY), caddy.get("/openapi.json")):
        _assert_unavailable(access, response)
    assert lm.docker.calls == []
    # health and the dashboard's own reads need no sign-in in any mode
    assert lan.get("/health").status_code == 200
    assert lan.get("/status").status_code != 503
    assert access.require_auth_enabled() is True and access.auth_enforced() is True


# ── as last read ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", BROKEN)
def test_sign_in_on_as_last_read_refuses(lm, access, break_env, kind):
    key = _make_key()
    access.ENV_FILE.write_text(ON)
    lan = _client(lm)
    assert lan.get("/api/keys").status_code == 401
    assert lan.get("/api/keys", headers=key).status_code == 200

    break_env(kind)
    _assert_unavailable(access, lan.get("/api/keys"))
    _assert_unavailable(access, lan.get("/api/keys", headers=key))
    _assert_unavailable(access, lan.post("/stop", headers=key))
    assert lan.get("/health").status_code == 200

    break_env.repair(ON)                # no restart
    assert lan.get("/api/keys").status_code == 401
    assert lan.get("/api/keys", headers=key).status_code == 200


@pytest.mark.parametrize("kind", BROKEN)
def test_sign_in_off_as_last_read_stays_off(lm, access, break_env, kind):
    access.ENV_FILE.write_text(OFF)
    lan = _client(lm)
    assert lan.post("/stop").status_code == 200
    break_env(kind, OFF)
    assert lan.post("/stop").status_code == 200
    assert access.require_auth_enabled() is False and access.settings_unavailable() is False


@pytest.mark.parametrize("kind", BROKEN)
def test_the_other_settings_are_kept_too(lm, access, break_env, kind):
    text = OFF + "LOADOUT_ADMIN_GROUP=ops\nWORKSTATION_HOST=box.example.test\n"
    access.ENV_FILE.write_text(text)
    assert access.admin_group() == "ops"
    break_env(kind, text)
    assert access.admin_group() == "ops"
    assert access.host_allowed("box.example.test:8800") is True


def test_appliance_mode_as_last_read_refuses(lm, access, break_env):
    access.ENV_FILE.write_text("KOVATI_OS_MODE=appliance\n")
    assert _client(lm).get("/status").status_code == 401
    break_env("undecodable", "KOVATI_OS_MODE=appliance\n")
    _assert_unavailable(access, _client(lm).post("/stop"))
    # appliance mode also asks for credentials on the dashboard's reads
    assert _client(lm).get("/status").status_code == 401


# ── a valid file, a missing file ─────────────────────────────────────────────

def test_a_readable_file_behaves_as_before(lm, access):
    key = _make_key()
    access.ENV_FILE.write_text(ON)
    assert _client(lm).post("/stop").status_code == 401
    assert _client(lm).post("/stop", headers=key).status_code == 200
    assert _client(lm, CADDY_IP).post("/stop", headers=IDENTITY).status_code == 200
    access.ENV_FILE.write_text(OFF)
    assert _client(lm).post("/stop").status_code == 200


def test_no_file_at_all_is_a_fresh_install(lm, access, caplog):
    assert not access.ENV_FILE.exists()
    with caplog.at_level(logging.INFO, logger="api.access"):
        assert _client(lm).post("/stop").status_code == 200
        assert _client(lm).post("/api/alerts/webhook",
                                json={"version": "4", "alerts": []}).status_code == 200
        access.log_startup_posture()
    assert access.require_auth_enabled() is False
    assert _errors(caplog) == []
    assert "SECURITY WARNING" in caplog.text


def test_a_directory_in_its_place_is_unreadable_not_missing(lm, access):
    access.ENV_FILE.mkdir()
    _assert_unavailable(access, _client(lm).post("/stop"))


def test_exists_saying_no_does_not_make_an_unreadable_file_missing(lm, access, monkeypatch):
    """Python 3.14: Path.exists() answers False where it used to raise."""
    from api import envfile
    access.ENV_FILE.write_text(ON)
    real_exists = Path.exists
    monkeypatch.setattr(Path, "exists",
                        lambda self, *a, **kw: self != access.ENV_FILE and real_exists(self, *a, **kw))

    def denied(file, *a, **kw):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(envfile, "open", denied, raising=False)
    with pytest.raises(PermissionError):
        envfile.read_env(access.ENV_FILE)
    _assert_unavailable(access, _client(lm).post("/stop"))


@pytest.mark.parametrize("left", ["", "# cut short\n"], ids=["empty", "comment-only"])
def test_a_file_that_lost_its_settings_does_not_turn_sign_in_off(lm, access, caplog, left):
    access.ENV_FILE.write_text(ON)
    assert _client(lm).post("/stop").status_code == 401
    access.ENV_FILE.write_text(left)
    with caplog.at_level(logging.ERROR, logger="api.access"):
        _assert_unavailable(access, _client(lm).post("/stop"))
        _assert_unavailable(access, _client(lm).post("/stop"))
    (line,) = _errors(caplog)
    assert "(EmptyEnvFile)" in line
    access.ENV_FILE.write_text(OFF)         # a file with settings is believed again
    assert _client(lm).post("/stop").status_code == 200


def test_an_emptied_file_keeps_the_webhook_token_and_the_model_keys(lm, access):
    access.ENV_FILE.write_text(OFF + "ALERTMANAGER_WEBHOOK_TOKEN=fake-webhook-token\n"
                                     "LLM_PROXY_API_KEY=sk-fake-docker\n")
    assert access.webhook_token() == "fake-webhook-token"
    access.ENV_FILE.write_text("")
    assert _client(lm).post("/stop").status_code == 200         # sign-in was off
    assert _client(lm).post("/api/alerts/webhook",
                            json={"version": "4", "alerts": []}).status_code == 401
    assert _llm(lm).status_code == 401


def test_an_empty_file_on_a_new_install_refuses_nothing(lm, access, caplog):
    access.ENV_FILE.write_text("")
    with caplog.at_level(logging.ERROR, logger="api.access"):
        assert _client(lm).post("/stop").status_code == 200
    assert _errors(caplog) == []


# ── what the process environment already settles ─────────────────────────────

def test_switch_and_mode_off_in_the_environment_need_no_file(lm, access, break_env, monkeypatch):
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "false")
    monkeypatch.setenv("KOVATI_OS_MODE", "workstation")
    break_env("undecodable")
    assert _client(lm).post("/stop").status_code == 200
    # the secrets only the file holds are still unknown
    _assert_unavailable(access, _client(lm).post("/api/alerts/webhook",
                                                 json={"version": "4", "alerts": []}))
    assert _llm(lm).status_code == 503


@pytest.mark.parametrize("name, value", [("LOADOUT_REQUIRE_AUTH", "false"),
                                         ("KOVATI_OS_MODE", "workstation")])
def test_one_of_the_two_off_is_not_enough(lm, access, break_env, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    break_env("undecodable")
    _assert_unavailable(access, _client(lm).post("/stop"))


def test_sign_in_on_in_the_environment_still_refuses(lm, access, break_env, monkeypatch):
    # the admin group and trusted proxies of the file are unknown
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "true")
    break_env("undecodable")
    _assert_unavailable(access, _client(lm, CADDY_IP).post("/stop", headers=IDENTITY))


# ── the webhook, /ws ─────────────────────────────────────────────────────────

def test_the_webhook_keeps_the_last_read_token(lm, access, break_env):
    text = ON + "ALERTMANAGER_WEBHOOK_TOKEN=fake-webhook-token\n"
    access.ENV_FILE.write_text(text)
    assert access.webhook_token() == "fake-webhook-token"
    break_env("undecodable", text)
    body = {"version": "4", "alerts": []}
    assert _client(lm).post("/api/alerts/webhook", json=body).status_code == 401
    assert _client(lm).post("/api/alerts/webhook", json=body, headers={
        "Authorization": "Bearer fake-webhook-token"}).status_code == 200


def test_the_webhook_is_not_open_when_its_token_was_never_read(lm, access, break_env):
    break_env("undecodable")
    # 503 and not 401: Alertmanager retries a 5xx, so the alert is not dropped at once
    _assert_unavailable(access, _client(lm).post("/api/alerts/webhook",
                                                 json={"version": "4", "alerts": []}))


@pytest.mark.parametrize("read_first", [True, False])
def test_websocket_is_refused(lm, access, break_env, read_first):
    key = _make_key()
    if read_first:
        access.ENV_FILE.write_text(ON)
        with _client(lm).websocket_connect("/ws", headers=key) as ws:
            assert ws.receive_json()["type"] == "state"
    break_env("undecodable")
    with pytest.raises(WebSocketDisconnect) as refused:
        with _client(lm).websocket_connect("/ws", headers=key):
            pass
    assert refused.value.code == 1008


# ── Security Policies (api/admin.py, access.auth_enforcement_source) ─────────

def _reported():
    """(require_auth, require_auth_source) as the route answers. Called directly:
    while the file cannot be read and sign-in is on, the route itself is a 503."""
    from api import access, admin
    policies = asyncio.run(admin.get_security_policies())["policies"]
    assert (access.auth_enforcement_source() is not None) == access.auth_enforced()
    assert policies["require_auth"] == access.auth_enforced()
    return policies["require_auth"], policies["require_auth_source"]


@pytest.mark.parametrize("kind", BROKEN)
def test_a_file_never_read_is_reported_as_the_reason(lm, access, break_env, kind):
    break_env(kind, OFF)
    assert _reported() == (True, "unreadable")
    refused = _client(lm).get("/api/admin/security-policies")
    _assert_unavailable(access, refused)        # what the page shows instead
    assert "sign-in is required" in refused.text


@pytest.mark.parametrize("kind", BROKEN)
@pytest.mark.parametrize("text, readable_source", [
    (ON, "env"),
    ("KOVATI_OS_MODE=appliance\n", "appliance"),
    (ON + "KOVATI_OS_MODE=appliance\n", "both"),
], ids=["env", "appliance", "both"])
def test_sign_in_as_last_read_is_reported_as_unreadable(lm, access, break_env, kind, text,
                                                        readable_source):
    access.ENV_FILE.write_text(text)
    assert _reported() == (True, readable_source)
    break_env(kind, text)
    assert _reported() == (True, "unreadable")
    break_env.repair(text)
    assert _reported() == (True, readable_source)


@pytest.mark.parametrize("kind", BROKEN)
def test_sign_in_off_as_last_read_is_reported_off(lm, access, break_env, kind):
    access.ENV_FILE.write_text(OFF)
    assert _reported() == (False, None)
    break_env(kind, OFF)
    assert _reported() == (False, None)
    r = _client(lm).get("/api/admin/security-policies")
    assert r.status_code == 200 and r.json()["policies"]["require_auth"] is False


def test_a_switch_on_in_the_environment_still_reports_the_file(lm, access, break_env, monkeypatch):
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "true")
    assert _reported() == (True, "env")
    break_env("undecodable")
    assert _reported() == (True, "unreadable")


def test_an_emptied_file_is_reported_as_unreadable(lm, access):
    access.ENV_FILE.write_text(ON)
    assert _reported() == (True, "env")
    access.ENV_FILE.write_text("")
    assert _reported() == (True, "unreadable")


@pytest.mark.parametrize("content", [None, ""], ids=["missing", "empty"])
def test_no_settings_and_none_before_is_reported_off(lm, access, content):
    if content is not None:
        access.ENV_FILE.write_text(content)
    assert _reported() == (False, None)


# ── the log ──────────────────────────────────────────────────────────────────

def test_the_error_type_is_logged_once_per_change(lm, access, break_env, caplog):
    lan = _client(lm)
    with caplog.at_level(logging.INFO, logger="api.access"):
        break_env("undecodable")
        for _ in range(3):
            lan.post("/stop")
        (first,) = _errors(caplog)
        assert "(UnicodeDecodeError)" in first and "not been read since start" in first

        break_env.repair(ON)
        for _ in range(3):
            lan.post("/stop")
        assert len([r for r in caplog.records if "can be read again" in r.getMessage()]) == 1
        assert len(_errors(caplog)) == 1

        break_env("io-error")
        for _ in range(3):
            lan.post("/stop")
        second = _errors(caplog)[1:]
        assert len(second) == 1 and "(OSError)" in second[0] and "as last read" in second[0]
    assert MARKER not in caplog.text


def test_startup_says_access_is_refused(lm, access, break_env, caplog):
    break_env("undecodable")
    # what main.py does at import: must not raise on a file that is not UTF-8
    assert "http://localhost" in access.allowed_origins()
    with caplog.at_level(logging.INFO, logger="api.access"):
        access.log_startup_posture()
    assert "API access REFUSED" in caplog.text
    assert "ENFORCED" not in caplog.text and "SECURITY WARNING" not in caplog.text


# ── an unfinished write ──────────────────────────────────────────────────────

LEFT = {"at-a-line": PART, "in-a-line": WHOLE[:-7], "emptied": "", "gone": None,
        "comment": "# nothing\n"}


def _leave(env_file, content):
    if content is None:
        env_file.unlink()
    else:
        env_file.write_text(content)


@pytest.mark.parametrize("place", [".", "env-pending"])
@pytest.mark.parametrize("left", LEFT)
def test_an_unfinished_write_keeps_the_settings_as_last_read(lm, access, caplog, place, left):
    from api import envfile
    key = _make_key()
    access.ENV_FILE.write_text(WHOLE)
    lan = _client(lm)
    assert lan.post("/stop").status_code == 401

    _leave(access.ENV_FILE, LEFT[left])
    copy = _copy(access.ENV_FILE, WHOLE, place)
    with caplog.at_level(logging.INFO, logger="api.access"):
        for _ in range(3):
            _assert_unavailable(access, lan.post("/stop"))
            _assert_unavailable(access, lan.post("/stop", headers=key))
        (line,) = _errors(caplog)
        assert "(UnfinishedWrite)" in line and "as last read" in line
        assert envfile.PENDING_COMMAND in line

        access.ENV_FILE.write_text(copy.read_text())    # finished by hand, the copy not removed
        assert lan.post("/stop").status_code == 401
        assert lan.post("/stop", headers=key).status_code == 200
    assert "can be read again" in caplog.text
    assert MARKER not in caplog.text


@pytest.mark.parametrize("age", [3600, 0, -3600], ids=["old", "new", "ahead-of-the-clock"])
@pytest.mark.parametrize("left", LEFT)
def test_an_unfinished_write_found_at_start(lm, access, caplog, left, age):
    key = _make_key()
    if LEFT[left] is not None:
        access.ENV_FILE.write_text(LEFT[left])
    _copy(access.ENV_FILE, WHOLE, age=age)
    lan = _client(lm)
    with caplog.at_level(logging.INFO, logger="api.access"):
        access.log_startup_posture()
        _assert_unavailable(access, lan.post("/stop", headers=key))
        _assert_unavailable(access, _client(lm, CADDY_IP).post("/stop", headers=IDENTITY))
        _assert_unavailable(access, lan.post("/api/alerts/webhook",
                                             json={"version": "4", "alerts": []}))
        assert _llm(lm).status_code == 503
    assert "API access REFUSED" in caplog.text
    assert "not been read since start" in _errors(caplog)[0]
    assert len([m for m in _errors(caplog) if m.startswith("Cannot read")]) == 1
    access.ENV_FILE.write_text(WHOLE)
    assert lan.post("/stop", headers=key).status_code == 200


@pytest.mark.parametrize("leftover", [False, True], ids=["alone", "beside-an-old-leftover"])
@pytest.mark.parametrize("left", LEFT)
def test_a_write_that_is_running_refuses_nothing(lm, access, caplog, left, leftover):
    key = _make_key()
    access.ENV_FILE.write_text(WHOLE)
    lan = _client(lm)
    assert lan.post("/stop").status_code == 401
    if leftover:        # of a finished write: it differs only while the file is written
        _copy(access.ENV_FILE, WHOLE, name=".env.bak-write-old")
    _leave(access.ENV_FILE, LEFT[left])
    copy = _copy(access.ENV_FILE, "ADDED=1\n" + WHOLE, age=1)
    with caplog.at_level(logging.INFO, logger="api.access"):
        assert lan.post("/stop").status_code == 401
        assert lan.post("/stop", headers=key).status_code == 200
        assert access.settings_unavailable() is False
        assert access.host_allowed("box.example.test:8800") is True
    assert caplog.records == [] or not _errors(caplog)
    _aged(copy, access.WRITE_SECONDS + 1)       # it never finishes
    _assert_unavailable(access, lan.post("/stop", headers=key))


def test_a_copy_dated_ahead_of_the_clock_is_no_running_write(lm, access):
    access.ENV_FILE.write_text(ON)
    assert _client(lm).post("/stop").status_code == 401
    access.ENV_FILE.write_text(PART)
    _copy(access.ENV_FILE, ON, age=-3600)
    _assert_unavailable(access, _client(lm).post("/stop"))


def test_a_new_copy_does_not_lift_a_refusal(lm, access):
    access.ENV_FILE.write_text(ON)
    assert _client(lm).post("/stop").status_code == 401
    access.ENV_FILE.write_text(PART)
    copy = _copy(access.ENV_FILE, ON)
    _assert_unavailable(access, _client(lm).post("/stop"))
    _aged(copy, 0)
    _assert_unavailable(access, _client(lm).post("/stop"))


@pytest.mark.parametrize("half", [PART, ""], ids=["part", "emptied"])
def test_a_save_by_the_api_refuses_nothing(lm, access, caplog, monkeypatch, half):
    """Requests while set_env_values is half way through the file."""
    from api import envfile
    key = _make_key()
    access.ENV_FILE.write_text(WHOLE)
    lan = _client(lm)
    assert lan.post("/stop").status_code == 401
    real, seen = envfile._overwrite, []

    def half_way(path, data):
        path.write_text(half)
        seen.append((lan.post("/stop").status_code,
                     lan.post("/stop", headers=key).status_code))
        real(path, data)

    monkeypatch.setattr(envfile, "_overwrite", half_way)
    with caplog.at_level(logging.INFO, logger="api.access"):
        envfile.set_env_values(access.ENV_FILE, {"WORKSTATION_HOST": "new.example.test"})
        assert seen == [(401, 200)]
        assert access.host_allowed("new.example.test:8800") is True
    assert _errors(caplog) == []


def test_a_failed_save_by_the_api_counts_as_unfinished(lm, access, monkeypatch):
    from api import envfile
    access.ENV_FILE.write_text(WHOLE)
    assert _client(lm).post("/stop").status_code == 401

    def full(path, data):
        path.write_text(PART)
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(envfile, "_overwrite", full)
    with pytest.raises(OSError):
        envfile.set_env_values(access.ENV_FILE, {"WORKSTATION_HOST": "new.example.test"})
    (copy,) = access.ENV_FILE.parent.rglob(".env.bak-write-*")
    _aged(copy, 3600)
    _assert_unavailable(access, _client(lm).post("/stop"))


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="needs bash")
def test_a_failed_write_by_the_host_scripts_counts_as_unfinished(access):
    access.ENV_FILE.write_text(WHOLE)
    assert access.require_auth_enabled() is True and access.settings_unavailable() is False
    # env_file_write whose copy over the file fails after a part
    script = ('source "$1"; cat() { head -c 20 "$1"; return 1; }; '
              'env_file_write "$2" "$3"')
    run = _RUN(["bash", "-c", script, "_", str(LIB), str(access.ENV_FILE), "ADDED=1\n" + WHOLE],
               capture_output=True, text=True)
    assert run.returncode == 1 and len(access.ENV_FILE.read_text()) == 20, run.stderr
    (copy,) = access.ENV_FILE.parent.glob(".env.bak-write-*")
    _aged(copy, 3600)
    assert access.require_auth_enabled() is True and access.settings_unavailable() is True
    access.ENV_FILE.write_text(copy.read_text())
    copy.unlink()
    assert access.settings_unavailable() is False


@pytest.mark.parametrize("name, holds", [
    (COPY, "same"), ("env-pending/" + COPY, "same"),
    (".env.bak", PART), (".env.bak-20260101-120000", PART), (".env.bak-encoding-x", PART),
    (".env.bak-kept-Ab12Cd", PART), (".env.bak-new-Ab12Cd", PART), (".env.bak-n8n-Ab12Cd", PART),
])
@pytest.mark.parametrize("read_first", [True, False])
def test_other_copies_change_nothing(lm, access, caplog, name, holds, read_first):
    if read_first:
        access.ENV_FILE.write_text(WHOLE)
        assert _client(lm).post("/stop").status_code == 401
    access.ENV_FILE.write_text(OFF)
    place, _, base = name.rpartition("/")
    _copy(access.ENV_FILE, OFF if holds == "same" else holds, place or ".", name=base)
    with caplog.at_level(logging.ERROR, logger="api.access"):
        assert _client(lm).post("/stop").status_code == 200
    assert _errors(caplog) == []


def test_a_copy_that_cannot_be_read_counts(lm, access):
    access.ENV_FILE.write_text(ON)
    assert _client(lm).post("/stop").status_code == 401
    copy = _copy(access.ENV_FILE, ON)
    copy.chmod(0)
    if os.access(copy, os.R_OK):
        pytest.skip("this user reads the file whatever its mode (root)")
    _assert_unavailable(access, _client(lm).post("/stop"))


def test_a_directory_that_cannot_be_listed_counts(lm, access, monkeypatch, caplog):
    from api import envfile
    access.ENV_FILE.write_text(ON)
    assert _client(lm).post("/stop").status_code == 401

    def denied(path):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(envfile, "_copies", denied)
    with caplog.at_level(logging.ERROR, logger="api.access"):
        _assert_unavailable(access, _client(lm).post("/stop"))
    assert "(PermissionError)" in _errors(caplog)[0]


@pytest.mark.parametrize("read_first", [True, False])
def test_a_file_that_changes_while_it_is_read_is_not_believed(access, monkeypatch, read_first):
    """A write that starts and ends inside one read: its copy is gone again."""
    access.ENV_FILE.write_text(WHOLE)
    if read_first:
        assert access.require_auth_enabled() is True
    access.ENV_FILE.write_text(PART)
    real = access.read_env

    def finished_meanwhile(path):
        values = real(path)
        path.write_text(WHOLE)
        return values

    monkeypatch.setattr(access, "read_env", finished_meanwhile)
    assert access.require_auth_enabled() is True
    assert access.settings_unavailable() is (not read_first)


@pytest.mark.parametrize("place", [".", "env-pending"])
def test_the_cache_notices_a_copy_that_appears_and_goes(access, monkeypatch, tmp_path, place):
    from api import filecache
    monkeypatch.setattr(filecache, "RACY_SECONDS", 0)
    docker = tmp_path / "docker"        # nothing else is written in it
    (docker / "env-pending").mkdir(parents=True)
    monkeypatch.setattr(access, "ENV_FILE", docker / ".env")
    access.ENV_FILE.write_text(ON)
    for directory in (docker / "env-pending", docker):
        os.utime(directory, (1, 1))     # so that any change shows
    real, looked = access.pending_write_age, []
    monkeypatch.setattr(access, "pending_write_age",
                        lambda path: looked.append(path) or real(path))

    for _ in range(5):
        assert access.settings_unavailable() is False
    assert len(looked) == 1             # no listing per request

    copy = _copy(access.ENV_FILE, OFF, place)       # docker/.env itself does not change
    assert access.settings_unavailable() is True
    copy.unlink()
    assert access.settings_unavailable() is False


# ── the LLM endpoint (:8801) ─────────────────────────────────────────────────

def _llm(lm, headers=None):
    client = TestClient(lm.main.llm_proxy.app, client=("172.30.0.5", 40000))
    return client.get("/v1/models", headers=headers or {})


def test_llm_endpoint_refuses_everyone_when_its_keys_were_never_read(lm, access, break_env):
    break_env("undecodable", "LLM_PROXY_API_KEY=sk-fake-docker\n")
    for headers in ({}, {"Authorization": "Bearer sk-fake-docker"}):
        r = _llm(lm, headers)
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "access_settings_unavailable"
        assert r.json()["error"]["message"] == access.UNAVAILABLE_MESSAGE


def test_llm_endpoint_does_not_ask_to_retry_what_a_person_must_fix(lm, access, break_env):
    """Only fixing docker/.env ends this 503: no Retry-After, so that an SDK client
    shows it at once instead of after a minute of retries."""
    break_env("undecodable", "LLM_PROXY_API_KEY=sk-fake-docker\n")
    r = _llm(lm)
    assert r.status_code == 503
    assert "retry-after" not in r.headers and r.headers["x-should-retry"] == "false"


@pytest.mark.parametrize("kind", BROKEN)
def test_llm_endpoint_keeps_asking_for_the_last_read_key(lm, access, break_env, kind):
    text = "LLM_PROXY_API_KEY=sk-fake-docker\n"
    access.ENV_FILE.write_text(text)
    assert _llm(lm).status_code == 401
    break_env(kind, text)
    assert _llm(lm).status_code == 401
    # authorised: whatever the loadout then answers, it is not a key error
    assert _llm(lm, {"Authorization": "Bearer sk-fake-docker"}).status_code != 401
