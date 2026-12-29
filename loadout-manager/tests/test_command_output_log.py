"""
Compose and docker output in the manager's log: the end is kept, where the error
is (compose prints its progress lines first), and secret values are blanked.
"""

import logging
import subprocess
import time

import pytest

from test_backup_api import _make_run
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

    container = FakeContainer("minio", "running")
    container.stop = refuse
    svc.install(container)
    with caplog.at_level(logging.ERROR):
        env.client.post("/api/services/minio/stop")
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
    _make_run(env, "20261001-020000")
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
    # a long line and a short one after it: not only the short one
    two = env.secrets.log_tail("x" * 10_000 + " the reason\nexit status 1")
    assert two.endswith(" the reason\nexit status 1")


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
    # quoted back URL-encoded, the slash included
    ("DIFY_REDIS_PASSWORD=ab/cd-wxyz", "no such key ab%2Fcd-wxyz", "wxyz"),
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
    monkeypatch.undo()
    env.env_file.write_bytes(b"\xff\n")                         # no UTF-8
    assert env.secrets.log_tail("x POSTGRES_PASSWORD=abcdef") == "x POSTGRES_PASSWORD=***"


# ── #454: old values, unencoded URL passwords, multi-line values ─────────────
# None of these values is in docker/.env: an old password after a rotation.

@pytest.mark.parametrize("shown,expected", [
    ('X_PASSWORD="old-Value9"', 'X_PASSWORD="***"'),
    ("X_PASSWORD='old value 9' rejected", "X_PASSWORD='***' rejected"),
    ('X_PASSWORD="old-Value9', 'X_PASSWORD="***'),                      # unterminated
    ("dsn: host=db password=old-Value9 dbname=n8n", "dsn: host=db password=*** dbname=n8n"),
    ('api_key="old-Value9"', 'api_key="***"'),
    ("--client-secret=old-Value9 refused", "--client-secret=*** refused"),
    ("GET /hook?token=old-Value9 failed", "GET /hook?token=*** failed"),
    ("      POSTGRES_PASSWORD: old-Value9", "      POSTGRES_PASSWORD: ***"),
    ("  environment:\n    - N8N_ENCRYPTION_KEY: old-Value9\n    TZ: UTC",
     "  environment:\n    - N8N_ENCRYPTION_KEY: ***\n    TZ: UTC"),
    ('{"POSTGRES_PASSWORD": "old-Value9", "TZ": "UTC"}', '{"POSTGRES_PASSWORD": "***", "TZ": "UTC"}'),
    ('line 4: apiKey: "old-Value9" is invalid', 'line 4: apiKey: "***" is invalid'),
    ("postgres://u:ab/cd@db:5432/n8n", "postgres://u:***@db:5432/n8n"),
    ("dial postgres://u:ab@cd@db: refused", "dial postgres://u:***@db: refused"),
    ("redis://:p@ss/w9@redis:6379/0", "redis://:***@redis:6379/0"),
    ("postgresql+psycopg2://u:hunter22@db/x", "postgresql+psycopg2://u:***@db/x"),
    ("http://a:80/r?u=postgres://u:hunter22@db", "http://a:80/r?u=postgres://u:***@db"),
    # digits then punctuation is not a port when an `@` follows
    ("postgres://u:12345#abc@db:5432/x", "postgres://u:***@db:5432/x"),
    ("redis://:1234,abcd@redis:6379", "redis://:***@redis:6379"),
    ("amqp://u:99;zzz@mq", "amqp://u:***@mq"),
    ("amqp://u:99)zz@mq", "amqp://u:***@mq"),
    ("amqp://u:99]zz@mq", "amqp://u:***@mq"),
    ("amqp://u:99?zz@mq/vhost", "amqp://u:***@mq/vhost"),
    ("postgres://a[1]:hunter22@db", "postgres://a[1]:***@db"),
    ("postgres://u#1:hunter22@db", "postgres://u#1:***@db"),
    ("postgres://who?:hunter22@db", "postgres://who?:***@db"),
    # the words left readable below still leave these blanked
    ('{"key": "old-Value9"}', '{"key": "***"}'),
    ('invalid api key: "old-Value9"', 'invalid api key: "***"'),
    ("EOS_TOKEN=old-Value9 SORT_KEY=old-Value9", "EOS_TOKEN=*** SORT_KEY=***"),
    ("auth_token=old-Value9 my_sort_key=old-Value9", "auth_token=*** my_sort_key=***"),
    ('password="truest-value"', 'password="***"'),
])
def test_values_that_env_no_longer_has_are_blanked(env, shown, expected):
    assert env.secrets.redact(shown) == expected


# Ordinary compose, BuildKit and daemon output, with the words that name a secret.
READABLE = """\
 Network ai-workstation  Creating
 Container authentik-secret-init  Exited
 Volume "ai-workstation_secret-key"  Created
6a5b1f0c2d3e: Pulling fs layer
latest: Pulling from library/redis
Digest: sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
Status: Downloaded newer image for redis:7-alpine
#5 [2/9] FROM docker.io/library/python:3.12-slim@sha256:0123abc
time="2026-12-25T01:00:00Z" level=warning msg="compose.yml: the attribute `version` is obsolete"
level=warning msg="The \\"HUGGINGFACE_TOKEN\\" variable is not set. Defaulting to a blank string."
OPENHANDS_LLM_MAX_INPUT_TOKENS=32768 max_tokens=4096 ALERT_SMTP_PASSWORD_FILE=/run/secrets/smtp
      LOADOUT_MAX_TOKENS: 4096
      POSTGRES_PASSWORD_FILE: /run/secrets/pg
    secrets:
      MCP_ACCEPT_LEGACY_TOKEN was true, not false
npm error 404 Not Found - GET https://registry.npmjs.org:443/@scope%2fpkg
Get "http://registry:5000/v2/app/manifests/app@sha256:0a1b": context deadline exceeded
go: module lookup https://proxy.golang.org/github.com/x/y/@v/list: ssh://git@github.com:22/x/y
failed to solve: failed to compute cache key: failed to calculate checksum of ref a::b: "/requirements.txt": not found
failed to authorize: failed to fetch anonymous token: unexpected status from GET request to https://auth.docker.io/token?scope=repository%3Alibrary%2Fredis%3Apull&service=registry.docker.io: 401 Unauthorized
failed to fetch oauth token: Post "https://ghcr.io/token": denied: denied
error while interpolating services.postgres.environment.POSTGRES_PASSWORD: required variable POSTGRES_ADMIN_PASSWORD is missing a value: set it in docker/.env
services.langfuse.environment.SALT: required
dependency failed to start: container postgres is unhealthy
Get "http://registry:5000": dial tcp (see http://host:80), then http://[::1]:80/@x and http://[fe80::1%eth0]:8080/@scope
yaml: Duplicate key: "services" (duplicate key: "x", mapping key: "y", mapping key "z")
sort_key=name primary_key: "id" skip_special_token=True add_bos_token: "false" eos_token='</s>' pad_token="<pad>"
Error response from daemon: driver failed programming external connectivity on endpoint vllm: Bind for 0.0.0.0:8000 failed: port is already allocated"""


def test_ordinary_compose_output_stays_readable(env):
    env.env_file.write_text(f"POSTGRES_ADMIN_PASSWORD={PASSWORD}\nMCP_ACCEPT_LEGACY_TOKEN=true\n"
                            "AUTHENTIK_TOKEN=false\n")
    assert env.secrets.redact(READABLE) == READABLE


@pytest.mark.parametrize("q", ['"', "'"])
def test_every_line_of_a_multi_line_value_is_blanked(env, q):
    env.env_file.write_text(
        f"export AUTHENTIK_SECRET_KEY={q}first-line-9q\n  second-line-7z\nthird-line-5w{q}  # pem\n"
        f"WORKSTATION_HOST=workstation.example\nDIFY_SECRET_KEY={q}never-closed-4r\n"
        "TZ=Europe/Berlin\n")
    out = env.secrets.log_tail("bad first-line-9q\nbad second-line-7z\nbad third-line-5w\n"
                               "workstation.example TZ=Europe/Berlin REAL-REASON never-closed-4r")
    # what follows the value, or an unterminated one, is not taken for part of it
    assert out == ("bad ***\nbad ***\nbad ***\n"
                   "workstation.example TZ=Europe/Berlin REAL-REASON ***")


# 200,000 characters each. Linear patterns need well under a second in all; the
# quadratic ones needed from half a minute to many minutes per input, so the
# limit is loose enough for a loaded CI runner.
N = 200_000


@pytest.mark.parametrize("unit,head", [
    ("a", ""), ("a+", ""), ("KEY", ""), ("key_", ""), ("-", ""), ("A_", "PASSWORD"),
    (" ", ""), (" ", "PASSWORD"), (" ", "PASSWORD:"), (" ", "  KEY: x"), ("\n", ""),
    ("\\a", 'PASSWORD="'), ('KEY=\\"', ""), ("KEY: ", ""), ("KEY=x ", ""), ("  KEY: x y\n", ""),
    ("://", ""), ("://a:", ""), ("a://u:@/", ""), ("@", "://u:"), ("1", "://u:"), ("/@", "://u:1"),
    (":", "://["), ("://[:", ""), ("1", "://[::"),
], ids=repr)
def test_hostile_output_is_redacted_in_linear_time(env, unit, head):
    env.env_file.write_text(f"POSTGRES_ADMIN_PASSWORD={PASSWORD}\nMINIO_ROOT_PASSWORD=pa$sw0rdTail\n")
    text = head + unit * (N // len(unit)) + "\nREAL-REASON"
    started = time.process_time()
    out = env.secrets.log_tail(text)
    assert time.process_time() - started < 5
    assert out.endswith("REAL-REASON")
