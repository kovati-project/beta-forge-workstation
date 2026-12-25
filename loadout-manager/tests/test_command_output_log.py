"""
Compose and docker output in the manager's log: the end is kept, where the error
is (compose prints its progress lines first), and secret values are blanked.
"""

import logging
import subprocess
from types import SimpleNamespace

import pytest

from test_no_fabricated_data import dk  # noqa: F401
from test_service_gates_and_storage_delete import svc  # noqa: F401

PASSWORD = "pw-Zq81-unmistakable"
PROGRESS = [f" Container service-{i}  Creating" for i in range(400)]
ERROR = "Error response from daemon: REAL-REASON"
OUTPUT = PROGRESS + [f"{ERROR} (auth {PASSWORD})"]


@pytest.fixture
def env(api):
    """docker/.env holds the password the fake compose output quotes."""
    api.env_file.write_text(f"POSTGRES_ADMIN_PASSWORD={PASSWORD}\n")
    return api


def _logged(caplog):
    assert "REAL-REASON" in caplog.text, "the end of the output is what says why"
    assert PASSWORD not in caplog.text


# ── main.py: switch and stop ─────────────────────────────────────────────────

@pytest.mark.parametrize("verb", ["pull", "up", "down"])
def test_switch_and_stop_log_the_end(lm, env, caplog, verb):
    lm.docker.rules.append(
        lambda c: subprocess.CompletedProcess(c.cmd, 1, "", "\n".join(OUTPUT))
        if c.verb == verb else None)
    lm.make_active("inference-pair-b")
    with caplog.at_level(logging.WARNING):
        lm.activate("training-unsloth")
    _logged(caplog)


# ── api/*: every route that logs a failed command ────────────────────────────

def test_service_start_by_compose_logs_the_end_without_secrets(env, svc, caplog):
    env.exec.on(lambda a: "up" in a, rc=1, lines=OUTPUT)
    svc.install()
    env.env_file.write_text(f"POSTGRES_ADMIN_PASSWORD={PASSWORD}\n")
    svc.mod._ENV_FILE.write_text(f"POSTGRES_ADMIN_PASSWORD={PASSWORD}\n")
    with caplog.at_level(logging.INFO):        # the line-by-line compose log too
        assert env.client.post("/api/services/postgres/start").status_code == 500
    _logged(caplog)


def test_docker_sdk_explanation_is_redacted(env, svc, caplog):
    import docker.errors
    from test_service_gates_and_storage_delete import FakeContainer

    def refuse(*_a, **_kw):
        error = docker.errors.APIError("500 Server Error")
        error.explanation = f"REAL-REASON {PASSWORD}"     # the stub has no constructor for it
        raise error

    container = FakeContainer("postgres", "running")
    container.stop = refuse
    svc.install(container)
    with caplog.at_level(logging.ERROR):
        env.client.post("/api/services/postgres/stop")
    _logged(caplog)


def test_restart_service_logs_the_end(env, dk, caplog):
    env.exec.on(lambda a: "up" in a, rc=1, lines=OUTPUT)
    dk.host.add("grafana", "running")
    with caplog.at_level(logging.ERROR):
        r = env.client.post("/api/operations/restart-service", json={"service": "grafana"})
    assert r.status_code == 502, r.text
    _logged(caplog)


@pytest.mark.parametrize("failing", ["ps", "up"])
@pytest.mark.anyio
async def test_secret_recreate_logs_the_end(env, caplog, failing):
    env.exec.on(lambda a: failing in a, rc=1, lines=OUTPUT)
    env.exec.on(lambda a: "ps" in a, rc=0, lines=["abc123"])
    with caplog.at_level(logging.ERROR):
        result = await env.secrets._recreate_if_running("compose.storage.yml", "postgres")
    assert result["status"] == "error"
    _logged(caplog)


def test_failed_backup_delete_logs_the_end(env, caplog):
    (env.backups / "20261001-020000").mkdir()
    env.exec.on(lambda a: "rm" in a, rc=1, lines=OUTPUT)
    with caplog.at_level(logging.ERROR):
        assert env.client.delete("/api/backup/20261001-020000").status_code == 500
    _logged(caplog)


@pytest.mark.anyio
async def test_stack_compose_config_failure_logs_the_end(env, caplog):
    from api import stack
    env.exec.on(lambda a: "config" in a, rc=1, lines=OUTPUT)
    with caplog.at_level(logging.WARNING):
        assert await stack._configured_image("compose.storage.yml", "postgres") is None
    _logged(caplog)


# ── the helper ───────────────────────────────────────────────────────────────

def test_short_output_is_unchanged(env):
    assert env.secrets.log_tail("  port is already allocated\n") == "port is already allocated"
    assert env.secrets.log_tail(None) == ""


def test_long_output_is_cut_at_the_front_on_a_line(env):
    out = env.secrets.log_tail("\n".join(OUTPUT))
    assert len(out) <= env.secrets.LOG_CHARS + 6
    assert out.startswith("[...]  Container service-") and out.split("\n")[0].endswith("Creating")
    assert out.endswith("(auth ***)")
    one_line = env.secrets.log_tail("x" * 10_000 + " the reason")
    assert one_line.endswith(" the reason") and len(one_line) <= env.secrets.LOG_CHARS + 6


def test_a_secret_across_the_cut_leaves_no_half(env):
    filler = "y" * (env.secrets.LOG_CHARS - len(PASSWORD) // 2)
    out = env.secrets.log_tail(f"error {PASSWORD}{filler}")
    assert PASSWORD[-6:] not in out


@pytest.mark.parametrize("line,shown,leak", [
    # as compose quotes it back: `$$` in config output, escaped, URL-encoded
    ('MINIO_ROOT_PASSWORD=\'pa$word9"x\'', 'value pa$$word9"x', "word9"),
    ('MINIO_ROOT_PASSWORD=\'pa$word9"x\'', 'value "pa$word9\\"x"', "word9"),
    ("DIFY_REDIS_PASSWORD=p@ss/word+9", "redis://:p%40ss%2Fword%2B9@redis", "word"),
    # an unquoted `$`: compose takes the rest for a variable name
    ("MINIO_ROOT_PASSWORD=pa$sw0rdTail", 'The "sw0rdTail" variable is not set.', "sw0rd"),
    ("MINIO_ROOT_PASSWORD=pa$sw0rdTail", 'msg="The \\"sw0rdTail\\" variable is not set."', "sw0rd"),
    # the parse error of docker/.env quotes the value
    ('WEBUI_SECRET_KEY="never-closed-9f', 'line 3: unterminated quoted value "never-closed-9f', "never-closed"),
    ("GHCR_TOKEN=ghp_abcdef123", "denied: ghp_abcdef123", "abcdef"),
    ("ALERT_WEBHOOK_URL=https://hooks.example/T0/abcdef123", "post https://hooks.example/T0/abcdef123", "abcdef"),
    # not from docker/.env at all
    ("", "env: API_TOKEN=deadbeef99 rejected", "deadbeef"),
    ("", "dial postgres://admin:hunter22@postgres:5432/db", "hunter22"),
])
def test_secret_values_are_blanked(env, line, shown, leak):
    env.env_file.write_text(line + "\n")
    out = env.secrets.log_tail(shown)
    assert leak not in out and "***" in out


def test_the_process_environment_is_covered(env, monkeypatch):
    """The manager can still hold a value docker/.env no longer has."""
    monkeypatch.setenv("LOADOUT_API_KEY", "nk_from-the-old-container")
    assert env.secrets.log_tail("bad nk_from-the-old-container") == "bad ***"


@pytest.mark.parametrize("text", [
    'The "HUGGINGFACE_TOKEN" variable is not set. Defaulting to a blank string.',
    "required variable POSTGRES_ADMIN_PASSWORD is missing a value: set it in docker/.env",
    "services.postgres.environment.POSTGRES_PASSWORD: required",
    "pull access denied for ghcr.io/example/app:1.2.3, ai.local:8000 refused (vllm 32768)",
])
def test_what_is_not_a_secret_stays_readable(env, text):
    env.env_file.write_text(f"POSTGRES_ADMIN_PASSWORD={PASSWORD}\nWORKSTATION_HOST=ai.local\n"
                            "OPENHANDS_LLM_MAX_INPUT_TOKENS=32768\nVLLM_TAG=1.2.3\n"
                            "MCP_ACCEPT_LEGACY_TOKEN=1\n")
    assert env.secrets.log_tail(text) == text


def test_unreadable_env_file_still_blanks_what_it_can(env, monkeypatch):
    def deny(_path):
        raise PermissionError("no")

    monkeypatch.setattr(env.secrets, "read_env", deny)
    assert env.secrets.log_tail("x POSTGRES_PASSWORD=abcdef") == "x POSTGRES_PASSWORD=***"
