"""
DISABLED_SERVICES (#385) binds the API too.

Only the host scripts read it, so once a service had a SERVICE_MAP entry the UI
could start (and create) what the host had opted out of, OpenHands with the
Docker socket included. Starting is refused (409); stopping is not.
"""

import os
import subprocess
from pathlib import Path

import pytest

from test_no_fabricated_data import dk  # noqa: F401
from test_service_gates_and_storage_delete import (FakeContainer, start, stop,  # noqa: F401
                                                   svc)
from test_stack_rollback import (_healthy_rollback, _labels, _record, _rollback, _runs,  # noqa: F401
                                 stack)

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "scripts" / "lib" / "optional-services.sh"

OPTIONAL = ["langfuse", "label-studio", "mcp-filesystem", "mcp-fetch", "mcp-browser", "openhands"]


@pytest.fixture
def secrets_set(svc):
    """docker/.env with every secret a start asks for; returns a function that
    appends lines to it."""
    path = svc.mod._ENV_FILE
    path.write_text(path.read_text() + "LANGFUSE_DB_PASSWORD=x\nLANGFUSE_NEXTAUTH_SECRET=x\n"
                                       "LABEL_STUDIO_PASSWORD=x\n")

    def add(*lines):
        path.write_text(path.read_text() + "".join(f"{line}\n" for line in lines))
    return add


# ── parsing ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("", []),
    ("OTHER=openhands\n", []),
    ("#DISABLED_SERVICES=openhands\n", []),
    ("DISABLED_SERVICES=\n", []),
    ("DISABLED_SERVICES=openhands\n", ["openhands"]),
    ("DISABLED_SERVICES=openhands,label-studio\n", ["label-studio", "openhands"]),
    ("DISABLED_SERVICES=openhands label-studio\n", ["label-studio", "openhands"]),
    ("DISABLED_SERVICES=openhands, ,label-studio,\n", ["label-studio", "openhands"]),
    ("DISABLED_SERVICES=openhands\tlabel-studio\n", ["label-studio", "openhands"]),
    ('DISABLED_SERVICES="openhands, label-studio"\n', ["label-studio", "openhands"]),
    ("DISABLED_SERVICES='openhands label-studio'  # not here\n", ["label-studio", "openhands"]),
    ('DISABLED_SERVICES="openhands" label-studio\n', ["openhands"]),
    ('DISABLED_SERVICES=openhands, "label-studio"\n', ["label-studio", "openhands"]),
    ('DISABLED_SERVICES="openhands\n', ["openhands"]),
    ("DISABLED_SERVICES=openhands # label-studio\n", ["openhands"]),
    ("DISABLED_SERVICES=openhands#label-studio\n", ["openhands"]),
    ('DISABLED_SERVICES="openhands # label-studio"\n', ["openhands"]),
    ("DISABLED_SERVICES= # openhands\n", []),
    ("DISABLED_SERVICES=openhands\r\n", ["openhands"]),
    ("export DISABLED_SERVICES=openhands\n", ["openhands"]),
    ("export\tDISABLED_SERVICES=openhands\n", ["openhands"]),
    ("  DISABLED_SERVICES = openhands\n", ["openhands"]),
    ("DISABLED_SERVICES=openhands\nDISABLED_SERVICES=label-studio\n", ["label-studio"]),
    ("DISABLED_SERVICES=openhands\nDISABLED_SERVICES=\n", []),
    ("NOTE=caf\udce9\nDISABLED_SERVICES=openhands\n", ["openhands"]),   # not UTF-8 elsewhere
    ("\ufeffDISABLED_SERVICES=openhands\n", ["openhands"]),
    # a line inside another key's quoted value over several lines is no assignment
    ('NOTE="a\nDISABLED_SERVICES=openhands\n"\n', []),
    ('DISABLED_SERVICES=openhands\nNOTE="a\nDISABLED_SERVICES=\nb"\n', ["openhands"]),
    ("NOTE='a\nDISABLED_SERVICES=openhands\n'\nDISABLED_SERVICES=label-studio\n", ["label-studio"]),
    ('NOTE="a \\" b\nDISABLED_SERVICES=openhands\n"\n', []),
    ('note.x: "a\nDISABLED_SERVICES=openhands\n"\n', []),
    ('A="x" B="\nDISABLED_SERVICES=openhands\n"\n', []),
    ('NOTE="never closed\nDISABLED_SERVICES=openhands\n', ["openhands"]),
    ('NOTE="one line" # "\nDISABLED_SERVICES=openhands\n', ["openhands"]),
    ('DISABLED_SERVICES="openhands\nlabel-studio"\n', ["openhands"]),
])
def test_parsed_as_the_host_scripts_parse_it(lm, tmp_path, text, expected):
    from api.optional_services import disabled_services
    env_file = tmp_path / "opt.env"
    env_file.write_bytes(text.encode("utf-8", errors="surrogateescape"))

    assert sorted(disabled_services(env_file)) == expected

    environ = {k: v for k, v in os.environ.items() if k != "DISABLED_SERVICES"}
    environ["DISABLED_SERVICES_ENV_FILE"] = str(env_file)
    # Popen, not run(): the harness replaces subprocess.run with a fake
    bash = subprocess.Popen(["bash", "-c", f'source "{LIB}"; printf %s "$DISABLED_SERVICES_LIST"'],
                            stdout=subprocess.PIPE, env=environ)
    out, _ = bash.communicate(timeout=30)
    assert sorted(out.decode().split()) == expected


def test_no_env_file_disables_nothing(lm, tmp_path):
    from api.optional_services import disabled_services
    assert disabled_services(tmp_path / "missing.env") == frozenset()
    assert disabled_services(tmp_path) == frozenset()       # a bind mount of a missing file


# ── start ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", OPTIONAL)
def test_opted_out_service_is_not_started_but_can_be_stopped(lm, svc, secrets_set, name):
    secrets_set(f"DISABLED_SERVICES={name}")
    c = FakeContainer(name, "exited")
    svc.install(c)
    r = start(svc.api, name)
    assert r.status_code == 409, r.text
    assert "DISABLED_SERVICES" in r.json()["detail"]["message"]
    assert c.started == 0
    assert stop(svc.api, name).status_code == 200
    assert c.stopped == 1


@pytest.mark.parametrize("name", ["openhands", "label-studio", "mcp-fetch", "langfuse"])
def test_opted_out_service_is_not_created(lm, svc, secrets_set, monkeypatch, name):
    secrets_set('DISABLED_SERVICES="openhands, label-studio, mcp-fetch, langfuse"  # not here')

    async def fake_compose(*args, **kwargs):
        raise AssertionError("compose must not run")
    monkeypatch.setattr(svc.mod, "_compose", fake_compose)
    svc.install()
    assert start(svc.api, name).status_code == 409


def test_a_service_that_is_not_listed_still_starts(lm, svc, secrets_set):
    secrets_set("DISABLED_SERVICES=openhands")
    c = FakeContainer("label-studio", "exited")
    svc.install(c)
    assert start(svc.api, "label-studio").status_code == 200
    assert c.started == 1


@pytest.mark.parametrize("ui_name,compose_name", [("redis", "redis"), ("whisper-stt", "whisper"),
                                                  ("n8n", "n8n")])
def test_matched_on_the_compose_service_name(lm, svc, secrets_set, ui_name, compose_name):
    """Any listed service, not only the ones the scripts call optional."""
    secrets_set(f"DISABLED_SERVICES={compose_name}")
    svc.install()
    r = start(svc.api, ui_name)
    assert r.status_code == 409
    assert "DISABLED_SERVICES" in r.json()["detail"]["message"]


def test_unreadable_env_file_refuses_the_start(lm, svc, secrets_set, monkeypatch):
    from api import optional_services

    def unreadable(path):
        raise PermissionError(13, "Permission denied", str(path))
    monkeypatch.setattr(optional_services, "disabled_services", unreadable)
    c = FakeContainer("openhands", "exited")
    svc.install(c)
    r = start(svc.api, "openhands")
    assert r.status_code == 503 and "DISABLED_SERVICES" in r.json()["detail"]["message"]
    assert str(svc.mod._ENV_FILE) not in r.text
    assert c.started == 0


def test_list_says_why_a_service_cannot_be_started(lm, svc, secrets_set):
    secrets_set("DISABLED_SERVICES=openhands,redis")
    svc.install(FakeContainer("openhands", "exited"))
    body = svc.api.client.get("/api/services").json()

    assert {n for n, s in body.items() if s["disabled_reason"]} == {"openhands", "redis"}
    assert "DISABLED_SERVICES" in body["openhands"]["disabled_reason"]
    assert svc.api.client.get("/api/services/openhands").json()["disabled_reason"] \
        == body["openhands"]["disabled_reason"]


# ── the other ways to start a container ──────────────────────────────────────

@pytest.mark.parametrize("state", ["running", "exited"])
def test_operations_restart_is_refused(dk, state):
    dk.env_file.parent.mkdir(parents=True, exist_ok=True)
    dk.env_file.write_text("DISABLED_SERVICES=openhands\n")
    dk.host.add("openhands", state)
    r = dk.client.post("/api/operations/restart-service", json={"service": "openhands"})
    assert r.status_code == 409, r.text
    assert "DISABLED_SERVICES" in r.json()["detail"]["message"]
    assert not [c for c in dk.exec.calls if "up" in c]


def test_rollback_does_not_start_a_stopped_opted_out_service(stack):
    _record(stack)
    stack.env_file.write_text("DISABLED_SERVICES=grafana\n")
    _labels(stack)
    _runs(stack)                                    # `ps --status running` says nothing
    r = _rollback(stack)
    assert r.status_code == 409, r.text
    assert "DISABLED_SERVICES" in r.json()["detail"]["message"]
    assert not stack.exec.find("tag")
    assert not [c for c in stack.exec.calls if "up" in c]


def test_rollback_of_a_running_opted_out_service_goes_on(stack):
    """A running one is still updated (#385), so it can be rolled back."""
    _record(stack)
    stack.env_file.write_text("DISABLED_SERVICES=grafana\n")
    _healthy_rollback(stack)
    assert _rollback(stack).status_code == 200
