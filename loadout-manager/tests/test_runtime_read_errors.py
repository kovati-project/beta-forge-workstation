"""
A compose file or profiles.yaml that api/runtime.py cannot read is logged, once
per change and without quoting it, and a name that is then not found is not
called unknown.

Nothing from ``api`` is imported at module level.
"""

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_no_fabricated_data import dk  # noqa: F401
from test_stack_rollback import stack, _record, _rollback  # noqa: F401

DOCKER = Path(__file__).resolve().parents[2] / "docker"
SECRET = "fake-value-7c1e"
MESSAGE = "Could not read the compose files; see the loadout-manager log"

GOOD = "services:\n  web:\n    image: nginx:1\n    ports: ['8081:80']\n"
SYNTAX_ERROR = f"services:\n  db:\n    environment:\n      PASSWORD: '{SECRET}\n"

# kind -> (what is in the broken file, the error the log names)
BROKEN = {
    "yaml syntax": (SYNTAX_ERROR.encode(), "ScannerError at line"),
    "bad date": (f"# {SECRET}\nx-since: 2026-13-45\n".encode(), "ValueError"),
    "not utf-8": (f"# {SECRET} caf".encode() + b"\xe9\n", "UnicodeDecodeError"),
    "a list": (f"- {SECRET}\n".encode(), "NotAMapping"),
    "text": (f"{SECRET}\n".encode(), "NotAMapping"),
    "services is a list": (f"services:\n  - {SECRET}\n".encode(), "NotAMapping"),
    "a service is text": (f"services:\n  db: {SECRET}\n".encode(), "NotAMapping"),
    "ports is a number": (b"services:\n  db:\n    ports: 5432\n", "TypeError"),
    "a directory": (None, "IsADirectoryError"),       # an OSError, even for root
}


def _break(path: Path, kind: str) -> None:
    content = BROKEN[kind][0]
    if content is None:
        path.mkdir()
    else:
        path.write_bytes(content)


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records
            if r.name == "api.runtime" and r.levelno >= logging.WARNING]


@pytest.fixture
def compose(api, monkeypatch, tmp_path):
    """An empty compose directory with one good file."""
    directory = tmp_path / "compose"
    directory.mkdir()
    (directory / "compose.good.yml").write_text(GOOD)
    monkeypatch.setattr(api.secrets, "COMPOSE_DIR", directory)
    return directory


@pytest.fixture
def broken_repo(api, tmp_path):
    """A copy of the repo's compose files; call it to break one of them."""
    directory = tmp_path / "repo-compose"
    directory.mkdir()
    for path in DOCKER.glob("compose.*.yml"):
        (directory / path.name).write_bytes(path.read_bytes())

    def break_file(name, monkeypatch):
        (directory / name).write_text(SYNTAX_ERROR)
        monkeypatch.setattr(api.secrets, "COMPOSE_DIR", directory)
    return break_file


# ── the catalog ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", BROKEN)
def test_an_unreadable_compose_file_is_logged_and_reported(compose, caplog, kind):
    from api import runtime
    _break(compose / "compose.broken.yml", kind)
    with caplog.at_level(logging.WARNING, logger="api.runtime"):
        services, unreadable = runtime.catalog_state()
    assert [s["name"] for s in services] == ["web"]          # the rest is still listed
    assert unreadable == ["compose.broken.yml"]
    (line,) = _warnings(caplog)
    assert str(compose / "compose.broken.yml") in line
    assert BROKEN[kind][1] in line
    assert SECRET not in caplog.text


def test_the_line_of_a_yaml_error_is_logged(compose, caplog):
    from api import runtime
    (compose / "compose.broken.yml").write_text("services:\n  db:\n\timage: x\n")
    with caplog.at_level(logging.WARNING, logger="api.runtime"):
        runtime.compose_catalog()
    (line,) = _warnings(caplog)
    assert line.endswith("ScannerError at line 3, column 1")


def test_it_is_logged_once_per_change_of_that_file(compose, caplog):
    from api import runtime
    broken = compose / "compose.broken.yml"
    broken.write_text(SYNTAX_ERROR)
    with caplog.at_level(logging.WARNING, logger="api.runtime"):
        for _ in range(3):
            runtime.compose_catalog()
        (compose / "compose.other.yml").write_text(GOOD.replace("web", "other"))
        runtime.compose_catalog()                            # read again, not logged again
        assert len(_warnings(caplog)) == 1

        broken.write_text(SYNTAX_ERROR + "# still broken\n")
        runtime.compose_catalog()
        assert len(_warnings(caplog)) == 2

        broken.write_text(GOOD.replace("web", "fixed"))
        assert runtime.catalog_state()[1] == []
        assert runtime.find_service("fixed")["compose_file"] == "compose.broken.yml"
        assert len(_warnings(caplog)) == 2


def test_a_passing_os_error_is_not_cached(compose, monkeypatch):
    from api import runtime
    real = Path.read_text

    def fail(self, *args, **kwargs):
        if self.name == "compose.good.yml":
            raise OSError(24, "Too many open files")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail)
    assert runtime.catalog_state() == ([], ["compose.good.yml"])
    monkeypatch.setattr(Path, "read_text", real)             # the file did not change
    assert [s["name"] for s in runtime.compose_catalog()] == ["web"]


def test_a_file_that_cannot_be_stat_ed_does_not_freeze_the_catalog(compose):
    from api import runtime
    (compose / "compose.gone.yml").symlink_to(compose / "nothing")
    assert runtime.catalog_state()[1] == ["compose.gone.yml"]
    (compose / "compose.other.yml").write_text(GOOD.replace("web", "other"))
    assert {s["name"] for s in runtime.compose_catalog()} == {"web", "other"}


# ── find_service ─────────────────────────────────────────────────────────────

def test_a_name_that_is_not_found_is_not_unknown_while_a_file_is_unreadable(compose):
    from api import runtime
    assert runtime.find_service("db") is None
    (compose / "compose.broken.yml").write_text(SYNTAX_ERROR)
    assert runtime.find_service("web")["name"] == "web"      # its own file is fine
    with pytest.raises(runtime.CatalogIncomplete) as error:
        runtime.find_service("db")
    assert (error.value.status_code, error.value.detail) == (500, MESSAGE)


def test_a_service_name_match_is_not_trusted_while_a_file_is_unreadable(api, broken_repo,
                                                                      monkeypatch):
    """``postgres`` is the shared database's container (compose.storage.yml) and
    Authentik's service name for authentik-postgres."""
    from api import runtime
    broken_repo("compose.storage.yml", monkeypatch)
    with pytest.raises(runtime.CatalogIncomplete):
        runtime.find_service("postgres")
    assert runtime.find_service("authentik-postgres")["compose_file"] == "compose.auth.yml"


# ── routes ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("headers", [{}, {"Accept": "text/event-stream"}])
def test_restart_of_a_service_in_an_unreadable_file_is_not_not_found(dk, broken_repo,
                                                                     monkeypatch, headers):
    broken_repo("compose.monitoring.yml", monkeypatch)
    r = dk.client.post("/api/operations/restart-service", json={"service": "grafana"},
                       headers=headers)
    assert r.status_code == 500, r.text
    assert r.json()["detail"]["message"] == MESSAGE
    assert dk.exec.calls == []


def test_logs_of_a_service_in_an_unreadable_file_are_not_not_found(dk, broken_repo, monkeypatch):
    broken_repo("compose.monitoring.yml", monkeypatch)
    r = dk.client.get("/api/operations/logs?service=grafana")
    assert r.status_code == 500, r.text
    assert r.json()["detail"]["message"] == MESSAGE


def test_the_service_list_names_the_unreadable_files(dk, broken_repo, monkeypatch):
    assert dk.client.get("/api/operations/services").json()["unreadable_compose_files"] == []
    broken_repo("compose.monitoring.yml", monkeypatch)
    r = dk.client.get("/api/operations/services")
    assert r.status_code == 200, r.text
    assert r.json()["unreadable_compose_files"] == ["compose.monitoring.yml"]
    assert "grafana" not in {s["name"] for s in r.json()["services"]}
    assert SECRET not in r.text


def test_the_runbook_says_which_file_is_missing(dk, broken_repo, monkeypatch):
    broken_repo("compose.monitoring.yml", monkeypatch)
    r = dk.client.get("/api/operations/runbook")
    (section,) = [s for s in r.json()["runbook"] if s["section"].startswith("Services and ports")]
    assert section["steps"][-1].startswith("compose.monitoring.yml: could not be read")
    assert SECRET not in r.text


def test_the_runbook_does_not_say_no_files_when_none_can_be_read(dk, compose):
    (compose / "compose.good.yml").write_text(SYNTAX_ERROR)
    r = dk.client.get("/api/operations/runbook")
    assert "no compose files found" not in r.text
    assert "compose.good.yml: could not be read" in r.text


def test_rollback_with_an_unreadable_file_is_logged_and_changes_nothing(stack, broken_repo,
                                                                        monkeypatch, caplog):
    broken_repo("compose.monitoring.yml", monkeypatch)
    _record(stack)
    with caplog.at_level(logging.WARNING, logger="api.runtime"):
        r = _rollback(stack)
    # 404 while api/stack.py turns any lookup error into "not found", else 500
    assert r.status_code in (404, 500), r.text
    assert stack.exec.calls == []
    (line,) = _warnings(caplog)
    assert "compose.monitoring.yml" in line
    assert SECRET not in caplog.text + r.text


def test_image_list_with_an_unreadable_file_is_logged(stack, broken_repo, monkeypatch, caplog):
    broken_repo("compose.monitoring.yml", monkeypatch)
    _record(stack)
    container = SimpleNamespace(name="grafana",
                                attrs={"Config": {"Image": "grafana:1"}, "Image": "sha256:a"})
    monkeypatch.setattr(stack.stack, "docker_client",
                        SimpleNamespace(containers=SimpleNamespace(list=lambda **_kw: [container])))
    with caplog.at_level(logging.WARNING, logger="api.runtime"):
        r = stack.client.get("/api/stack/images")
    assert r.status_code == 200, r.text
    assert r.json()["images"][0]["previous_digest"] is None  # the rollback target is lost
    (line,) = _warnings(caplog)
    assert "compose.monitoring.yml" in line
    assert SECRET not in caplog.text + r.text


# ── profiles.yaml ────────────────────────────────────────────────────────────

PROFILES = {
    "yaml syntax": (f"profiles:\n  a:\n    description: '{SECRET}\n".encode(), "ScannerError at line"),
    "not utf-8": (f"# {SECRET} caf".encode() + b"\xe9\n", "UnicodeDecodeError"),
    "a list": (f"- {SECRET}\n".encode(), "NotAMapping"),
    "profiles is a list": (f"profiles:\n  - {SECRET}\n".encode(), "NotAMapping"),
    "missing": (None, "FileNotFoundError"),
}


@pytest.mark.parametrize("kind", PROFILES)
def test_an_unreadable_profiles_file_is_logged_once(api, monkeypatch, tmp_path, caplog, kind):
    from api import runtime
    content, error = PROFILES[kind]
    path = tmp_path / "profiles.yaml"
    if content is not None:
        path.write_bytes(content)
    monkeypatch.setattr(runtime, "PROFILES_PATH", path)
    with caplog.at_level(logging.WARNING, logger="api.runtime"):
        # a file this new is read on every call (api/filecache.py)
        assert [runtime.load_profiles() for _ in range(3)] == [{}, {}, {}]
    (line,) = _warnings(caplog)
    assert str(path) in line and error in line
    assert SECRET not in caplog.text


def test_a_profiles_file_broken_again_is_logged_again(api, monkeypatch, tmp_path, caplog):
    from api import filecache, runtime
    monkeypatch.setattr(filecache, "RACY_SECONDS", 0)        # cache new files too
    path = tmp_path / "profiles.yaml"
    monkeypatch.setattr(runtime, "PROFILES_PATH", path)
    with caplog.at_level(logging.WARNING, logger="api.runtime"):
        assert runtime.load_profiles() == {}                 # missing
        path.write_text("profiles:\n  idle: {services: []}\n")
        assert runtime.load_profiles() == {"idle": {"services": []}}
        path.unlink()
        assert runtime.load_profiles() == {}                 # missing again
    assert len(_warnings(caplog)) == 2
