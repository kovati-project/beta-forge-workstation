"""
/api/services (Tools page) when a start, a stop or the list cannot go as planned
(#682): refusals that must touch nothing, Docker errors that must not reach the
response, the clean-up of a left-over container, and a list that still answers
when one of its sources cannot be read.

Docker is faked (SDK client and compose subprocess). Not proven here: the wording
of docker compose's name-conflict error, or that a real removal frees the name.
"""

from types import SimpleNamespace

import docker.errors
import pytest

from test_service_gates_and_storage_delete import FakeContainer, start, stop, svc  # noqa: F401

SECRET_TEXT = "mount /srv/private-7c1e denied"
CONFLICT = ['Error response from daemon: Conflict. The container name "/minio" is already '
            'in use by container "abc".']


@pytest.fixture(autouse=True)
def _minio_secret(svc):
    with svc.mod._ENV_FILE.open("a") as f:
        f.write("MINIO_ROOT_PASSWORD=x\n")


def _ups(api):
    return [c for c in api.exec.calls if "up" in c]


# ── refusals ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("action", [start, stop])
def test_a_gpu_service_is_left_alone_without_the_loadout_state(lm, svc, monkeypatch, action):
    lm.make_active("inference-huihui-4gpu")
    box = FakeContainer("vllm-huihui", "exited" if action is start else "running")
    svc.install(box)
    monkeypatch.setattr(svc.mod, "_loadout_main", lambda: None)

    r = action(svc.api, "vllm-huihui")

    assert r.status_code == 503 and "GPU safety" in r.text
    assert (box.started, box.stopped) == (0, 0)


@pytest.mark.parametrize("method,path", [("get", "/api/services/minio"),
                                         ("post", "/api/services/minio/start"),
                                         ("post", "/api/services/minio/stop"),
                                         ("get", "/api/services/minio/logs"),
                                         ("get", "/api/services/minio/logs/stream")])
def test_without_a_docker_client_it_is_503_not_missing(svc, monkeypatch, method, path):
    monkeypatch.setattr(svc.mod, "docker_client", None)

    r = getattr(svc.api.client, method)(path)

    assert r.status_code == 503, r.text
    assert r.json() == {"detail": {"message": svc.mod.DOCKER_UNAVAILABLE}}


def test_missing_registry_credentials_are_named_with_how_to_get_them(svc, monkeypatch):
    box = FakeContainer("minio", "exited")
    svc.install(box)
    monkeypatch.setitem(svc.mod.SECRETS_REQUIRED, "minio", ["GHCR_USER", "GHCR_TOKEN"])

    r = start(svc.api, "minio")

    assert r.status_code == 424
    message = r.json()["detail"]["message"]
    assert "GHCR_USER, GHCR_TOKEN" in message and "read:packages" in message
    assert "init-secrets" not in message            # it cannot make these
    assert box.started == 0


# ── Docker errors stay in the log ────────────────────────────────────────────

def _api_error():
    error = docker.errors.APIError("500 Server Error")
    error.explanation = SECRET_TEXT         # the stub has no constructor for it
    return error


@pytest.mark.parametrize("error,answer", [
    (_api_error, "Docker could not start minio"),
    # not an OSError: that is Docker not answering (test_service_docker_down.py)
    (lambda: RuntimeError(SECRET_TEXT), "Could not start minio"),
], ids=["api-error", "other"])
def test_a_failed_start_answers_fixed_text_and_logs_the_cause(svc, caplog, error, answer):
    box = FakeContainer("minio", "exited")
    box.fail_start = error()
    svc.install(box)

    r = start(svc.api, "minio")

    assert r.status_code == 500
    assert answer in r.json()["detail"]["message"] and "7c1e" not in r.text
    assert "7c1e" in caplog.text


# ── never created: compose, and a left-over container ────────────────────────

def test_compose_is_given_the_hosts_project_directory(svc, monkeypatch):
    svc.install()
    monkeypatch.setattr(svc.mod, "_HOST_COMPOSE_DIR", "/srv/repo/docker")

    assert start(svc.api, "minio").status_code == 200

    (cmd,) = _ups(svc.api)
    assert cmd[cmd.index("--project-directory") + 1] == "/srv/repo/docker"


def test_a_start_goes_ahead_when_the_profile_environment_cannot_be_read(svc, lm, monkeypatch):
    svc.install()

    def broken():
        raise ValueError("bad profile")
    monkeypatch.setattr(lm.main, "active_profile_compose_env", broken)

    assert start(svc.api, "minio").status_code == 200
    assert len(_ups(svc.api)) == 1


def test_a_service_with_no_compose_file_cannot_be_created(svc, monkeypatch):
    svc.install()
    monkeypatch.delitem(svc.mod.COMPOSE_FILES, "minio")

    r = start(svc.api, "minio")

    assert r.status_code == 400 and "No compose file" in r.text
    assert _ups(svc.api) == []


def _conflict(svc, monkeypatch, orphan):
    """The first `up` reports a name conflict; `orphan` then holds the name."""
    client = svc.install()
    removed, attempts = [], []
    if orphan is not None:
        def remove(force=False):
            removed.append(force)
            client._c.remove(orphan)
        orphan.remove = remove

    def up(argv):
        attempts.append(argv)
        if len(attempts) == 1:
            if orphan is not None:
                client._c.append(orphan)        # it appears after the look-up
            return 1, CONFLICT
        return 0, []

    svc.api.exec.rules.append(lambda argv: up(argv) if "up" in argv else None)
    return SimpleNamespace(removed=removed, attempts=attempts)


def test_a_stopped_left_over_container_is_removed_and_the_start_retried(svc, monkeypatch):
    seen = _conflict(svc, monkeypatch, FakeContainer("minio", "exited"))

    r = start(svc.api, "minio")

    assert r.status_code == 200, r.text
    assert seen.removed == [True] and len(seen.attempts) == 2


@pytest.mark.parametrize("orphan", [FakeContainer("minio", "running"), None],
                         ids=["running", "gone"])
def test_nothing_else_is_removed_on_a_name_conflict(svc, monkeypatch, orphan):
    seen = _conflict(svc, monkeypatch, orphan)

    r = start(svc.api, "minio")

    assert r.status_code == 500 and "exit 1" in r.text
    assert seen.removed == [] and len(seen.attempts) == 1


# ── the list still answers ───────────────────────────────────────────────────

def test_an_unreadable_start_time_is_zero_uptime(svc):
    box = FakeContainer("minio", "running")
    box.attrs["State"]["StartedAt"] = "not a time"
    svc.install(box)

    body = svc.api.client.get("/api/services").json()

    assert body["minio"]["status"] == "running" and body["minio"]["uptime_seconds"] == 0


def test_a_whisper_probe_that_raises_leaves_the_service_running(svc, lm, monkeypatch):
    from api import voice
    lm.make_active("inference-4gpu")
    svc.install(FakeContainer("whisper", "running"))
    probes = []

    async def probe():
        probes.append(True)
        raise KeyError("probe bug")
    monkeypatch.setattr(voice, "probe_whisper", probe)

    r = svc.api.client.get("/api/services")

    assert r.status_code == 200 and probes
    assert r.json()["whisper-stt"]["status"] == "running"


def test_an_unreadable_opt_out_list_marks_nothing_as_opted_out(svc, monkeypatch):
    svc.install(FakeContainer("minio", "running"))

    def unreadable(_path):
        raise PermissionError(13, "denied")
    monkeypatch.setattr(svc.mod.optional_services, "disabled_services", unreadable)

    r = svc.api.client.get("/api/services")

    assert r.status_code == 200
    assert {s["disabled_reason"] for s in r.json().values()} == {None}


def test_an_unreadable_compose_file_does_not_open_the_gpu_gate(svc, lm, monkeypatch, tmp_path, caplog):
    (tmp_path / "compose.broken.yml").write_text("services: [")
    monkeypatch.setattr(svc.mod, "_COMPOSE_DIR", tmp_path)
    box = FakeContainer("vllm-huihui", "exited")
    svc.install(box)
    lm.make_active("inference-pair-a")

    r = start(svc.api, "vllm-huihui")

    assert r.status_code == 409 and box.started == 0
    assert "compose.broken.yml" in caplog.text


# ── log stream ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("chunks,before", [
    ([], ""),
    ([b"2026-01-01T00:00:00Z dying wo"], "data: 2026-01-01T00:00:00Z dying wo\n\n"),
], ids=["nothing-read", "half-a-line"])
def test_a_log_stream_that_breaks_sends_what_it_has_then_says_so(svc, monkeypatch, chunks, before):
    def stream():
        yield from chunks
        raise OSError(SECRET_TEXT)

    box = FakeContainer("minio", "running")
    box.logs = lambda **kw: stream()
    svc.install(box)

    with svc.api.client.stream("GET", "/api/services/minio/logs/stream") as r:
        body = "".join(r.iter_text())

    assert body == before + ("data: Error: could not read the logs of minio; "
                             "see the loadout-manager log\n\n")
