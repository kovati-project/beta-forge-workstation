"""
/api/secrets/* — listing and rotating platform-managed values in docker/.env.

.env is a temp file seeded with ``ENV_SAMPLE``; psql and docker compose go to
FakeExec. What this can NOT prove: that real psql/compose accept these command
lines, or how a real consumer behaves on recreate. See
docs/runbooks/rotate-postgres-passwords.md for the procedure this mirrors.

Remaining defects are xfail(strict=True) so a fix fails the run until the
marker goes.
"""

import re
from pathlib import Path

import pytest
import yaml

from conftest import ENV_SAMPLE

REPO = Path(__file__).resolve().parents[2]
SECRET_WORDS = ("PASSWORD", "SECRET", "KEY", "TOKEN", "SALT")
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
# psql that could not connect: nothing was sent (secrets._surely_not_changed)
REFUSED = 'psql: error: connection to server at "localhost" (::1), port 5432 failed: Connection refused'


def _env(api):
    out = {}
    for line in api.env_file.read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def _is_psql(container=None):
    return lambda a: a[:2] == ["docker", "exec"] and "psql" in a and (
        container is None or container in a)


def _running(api, *services):
    """compose ps reports these services as running (others: not running)."""
    api.exec.on(lambda a: "ps" in a and a[-1] in services, lines=["c0ffee"])


def _alters(api):
    return [(argv, proc.input) for argv, proc in api.exec.procs if "psql" in argv]


def _inspect(container=None):
    return lambda a: a[:3] == ["docker", "container", "inspect"] and (
        container is None or a[-1] == container)


@pytest.fixture
def seeded(api):
    api.env_file.write_text(ENV_SAMPLE)
    return api


@pytest.fixture(autouse=True)
def _db_containers_running(api):
    """Every database container exists and is running unless a test says otherwise.
    Rules are checked in order, so a test's own inspect rule must be inserted first."""
    api.exec.on(_inspect(), lines=["true"])


# ── listing ─────────────────────────────────────────────────────────────────

def test_list_returns_managed_names_never_values(seeded):
    r = seeded.client.get("/api/secrets")
    assert r.status_code == 200
    keys = {s["key"] for s in r.json()["secrets"]}
    assert {"POSTGRES_ADMIN_PASSWORD", "MINIO_ROOT_PASSWORD"} <= keys
    # third-party credentials and plain config are not "secrets" the platform owns
    assert not keys & {"GHCR_USER", "GHCR_TOKEN", "HUGGINGFACE_TOKEN", "WANDB_API_KEY",
                       "KOVATI_OS_MODE"}
    for value in _env(seeded).values():
        assert value not in r.text


def test_list_marks_non_rotatable_secrets(seeded):
    by_key = {s["key"]: s for s in seeded.client.get("/api/secrets").json()["secrets"]}
    assert by_key["MINIO_ROOT_PASSWORD"]["rotatable"] is True
    assert by_key["AUTHENTIK_SECRET_KEY"]["rotatable"] is False
    assert by_key["AUTHENTIK_SECRET_KEY"]["note"]


def test_langfuse_salt_is_listed_but_never_rotated(seeded):
    """#197: the salt the stored Langfuse API-key hashes were made with is left alone."""
    seeded.env_file.write_text(seeded.env_file.read_text() + "LANGFUSE_SALT=salt-keep-me\n")
    by_key = {s["key"]: s for s in seeded.client.get("/api/secrets").json()["secrets"]}
    assert by_key["LANGFUSE_SALT"]["rotatable"] is False and by_key["LANGFUSE_SALT"]["note"]
    before = seeded.env_file.read_text()
    r = seeded.client.post("/api/secrets/LANGFUSE_SALT/rotate")
    assert r.status_code >= 400
    assert seeded.env_file.read_text() == before


def test_last_rotated_is_not_fabricated(seeded):
    for s in seeded.client.get("/api/secrets").json()["secrets"]:
        assert s["last_rotated"] is None


def test_list_with_no_env_file_is_empty(api):
    assert api.client.get("/api/secrets").json() == {"secrets": []}


# ── rotating one secret ─────────────────────────────────────────────────────

def test_rotate_changes_only_that_key_and_does_not_echo_it(seeded):
    before = seeded.env_file.read_text()
    r = seeded.client.post("/api/secrets/MINIO_ROOT_PASSWORD/rotate")
    assert r.status_code == 200 and r.json()["status"] == "rotated"
    new = _env(seeded)["MINIO_ROOT_PASSWORD"]
    assert new != "minio-old" and TOKEN.fullmatch(new)
    assert new not in r.text
    # every other line, comments included, is byte-for-byte unchanged
    def others(text):
        return [l for l in text.splitlines() if not l.startswith("MINIO_ROOT_PASSWORD=")]
    assert others(before) == others(seeded.env_file.read_text())


def test_rotate_unknown_key_is_refused_and_env_untouched(seeded):
    before = seeded.env_file.read_text()
    assert seeded.client.post("/api/secrets/NOT_A_KEY/rotate").status_code == 400
    assert seeded.env_file.read_text() == before
    assert seeded.exec.calls == []


@pytest.mark.parametrize("key", ["HUGGINGFACE_TOKEN", "GHCR_TOKEN", "N8N_ENCRYPTION_KEY"])
def test_third_party_and_self_managed_keys_cannot_be_rotated(seeded, key):
    before = seeded.env_file.read_text()
    assert seeded.client.post(f"/api/secrets/{key}/rotate").status_code == 400
    assert seeded.env_file.read_text() == before


@pytest.mark.parametrize("key", ["AUTHENTIK_SECRET_KEY", "DIFY_SECRET_KEY", "GF_ADMIN_PASSWORD"])
def test_non_rotatable_secret_is_refused_with_reason(seeded, key):
    before = seeded.env_file.read_text()
    r = seeded.client.post(f"/api/secrets/{key}/rotate")
    assert r.status_code == 409 and "cannot be rotated" in r.json()["detail"]["message"]
    assert seeded.env_file.read_text() == before
    assert seeded.exec.calls == []


def test_rotate_without_env_file_is_503(api):
    assert api.client.post("/api/secrets/MINIO_ROOT_PASSWORD/rotate").status_code == 503
    assert not api.env_file.exists()


def test_running_consumers_are_recreated_not_restarted(seeded):
    _running(seeded, "langfuse")
    r = seeded.client.post("/api/secrets/LANGFUSE_NEXTAUTH_SECRET/rotate")
    assert r.json()["services"] == [{"service": "langfuse", "status": "recreated"}]
    assert seeded.exec.find("restart") == []
    (up,) = seeded.exec.find("up")
    assert up[-4:] == ["-d", "--no-deps", "--force-recreate", "langfuse"]
    assert ["--env-file", str(seeded.env_file)] == up[up.index("--env-file"):up.index("--env-file") + 2]
    assert up[up.index("-f") + 1].endswith("compose.storage.yml")


def test_mcp_auth_token_rotation_recreates_its_servers_only(seeded):
    """#138, #164: the four servers are recreated; loadout-manager is not (it re-reads
    docker/.env per probe, and recreating it would kill this request), and neither is
    Open WebUI, which is given no MCP token."""
    seeded.env_file.write_text(seeded.env_file.read_text() + "MCP_AUTH_TOKEN=mcp-old-token-0123456789\n")
    _running(seeded, "mcp-fetch", "mcp-code-exec", "mcp-filesystem", "mcp-browser", "open-webui")
    body = seeded.client.post("/api/secrets/MCP_AUTH_TOKEN/rotate").json()
    assert body["status"] == "rotated"
    assert body["affects"] == ["mcp-fetch", "mcp-code-exec", "mcp-filesystem", "mcp-browser"]
    assert TOKEN.fullmatch(_env(seeded)["MCP_AUTH_TOKEN"])
    recreated = [up[-1] for up in seeded.exec.find("up")]
    assert recreated == ["mcp-fetch", "mcp-code-exec", "mcp-filesystem", "mcp-browser"]
    assert "loadout-manager" not in recreated


MCP_SERVER_KEYS = {"MCP_FILESYSTEM_TOKEN": "mcp-filesystem", "MCP_BROWSER_TOKEN": "mcp-browser",
                   "MCP_CODE_EXEC_TOKEN": "mcp-code-exec", "MCP_FETCH_TOKEN": "mcp-fetch"}


@pytest.mark.parametrize("key", list(MCP_SERVER_KEYS))
def test_per_server_mcp_rotation_recreates_only_that_server(seeded, key):
    """#215."""
    seeded.env_file.write_text(seeded.env_file.read_text() + "MCP_AUTH_TOKEN=mcp-shared-token-0123456789\n"
                               + "".join(f"{k}=old-{k}-0123456789\n" for k in MCP_SERVER_KEYS))
    before = _env(seeded)
    _running(seeded, "mcp-fetch", "mcp-code-exec", "mcp-filesystem", "mcp-browser", "open-webui")
    body = seeded.client.post(f"/api/secrets/{key}/rotate").json()
    assert body["status"] == "rotated"
    assert [up[-1] for up in seeded.exec.find("up")] == [MCP_SERVER_KEYS[key]]
    after = _env(seeded)
    assert {k for k in after if after[k] != before[k]} == {key} and TOKEN.fullmatch(after[key])


def test_open_webui_is_given_no_mcp_token():
    """Its tool server connections hold the token typed into its admin settings; code an
    admin installs in it must not find the tokens in its environment."""
    doc = yaml.safe_load((REPO / "docker" / "compose.webui.yml").read_text(encoding="utf-8"))
    service = doc["services"]["open-webui"]
    assert "MCP_" not in str(service)
    assert "env_file" not in service          # docker/.env would hand it every token


def test_every_mcp_server_takes_its_own_token_with_the_shared_one_as_fallback():
    """#215. The shared token is a second variable, never the server's own when one is set."""
    doc = yaml.safe_load((REPO / "docker" / "compose.agentic.yml").read_text(encoding="utf-8"))
    for key, service in MCP_SERVER_KEYS.items():
        env = dict(e.split("=", 1) for e in doc["services"][service]["environment"])
        assert env["MCP_AUTH_TOKEN"] == f"${{{key}:-${{MCP_AUTH_TOKEN}}}}", service
        assert env["MCP_LEGACY_TOKEN"] == "${MCP_AUTH_TOKEN}", service
        assert env["MCP_ACCEPT_LEGACY_TOKEN"] == "${MCP_ACCEPT_LEGACY_TOKEN:-1}", service
        others = set(MCP_SERVER_KEYS) - {key}
        assert not [o for o in others if o in str(doc["services"][service])], service


def test_stopped_consumers_are_not_started(seeded):
    r = seeded.client.post("/api/secrets/MINIO_ROOT_PASSWORD/rotate")
    assert r.json()["services"] == [{"service": "minio", "status": "not running"}]
    assert seeded.exec.find("up") == []


def test_failed_recreate_is_reported_as_partial(seeded):
    _running(seeded, "minio")
    seeded.exec.on(lambda a: "up" in a, rc=1, lines=["Error response from daemon: boom"])
    body = seeded.client.post("/api/secrets/MINIO_ROOT_PASSWORD/rotate").json()
    assert body["status"] == "partial"
    assert body["services"][0]["status"] == "error" and "exit 1" in body["services"][0]["detail"]
    assert "boom" not in body["services"][0]["detail"]


# ── database passwords ──────────────────────────────────────────────────────

def test_db_password_rotation_alters_the_role_before_touching_env(seeded):
    seen_env_at_alter = []
    seeded.exec.on(_is_psql(), effect=lambda a: seen_env_at_alter.append(
        _env(seeded)["LANGFUSE_DB_PASSWORD"]))
    _running(seeded, "langfuse")

    r = seeded.client.post("/api/secrets/LANGFUSE_DB_PASSWORD/rotate")
    assert r.status_code == 200 and r.json()["status"] == "rotated"
    new = _env(seeded)["LANGFUSE_DB_PASSWORD"]

    ((argv, sql),) = _alters(seeded)
    assert argv[:4] == ["docker", "exec", "-i", "postgres"]
    assert sql.strip() == f"ALTER ROLE \"langfuse\" WITH PASSWORD '{new}';"
    assert new not in " ".join(argv), "password must go on stdin, not argv"
    assert seen_env_at_alter == ["langfuse-db-old"]       # role changed first
    assert seeded.exec.find("--force-recreate", "langfuse")  # then consumer recreated


def test_failed_alter_role_leaves_env_and_services_alone(seeded, caplog):
    import logging
    from api.secrets import ROTATION_ROLLED_BACK
    before = seeded.env_file.read_text()
    _running(seeded, "langfuse")
    seeded.exec.on(_is_psql(), rc=3, lines=['ERROR:  role "langfuse" does not exist'])
    with caplog.at_level(logging.ERROR, logger="api.secrets"):
        r = seeded.client.post("/api/secrets/LANGFUSE_DB_PASSWORD/rotate")
    assert r.status_code == 502 and r.json()["detail"]["message"] == ROTATION_ROLLED_BACK
    assert "ALTER ROLE langfuse" in caplog.text           # the reason is in the log (#356)
    assert "does not exist" not in r.json()["detail"]["message"]
    assert seeded.env_file.read_text() == before
    assert seeded.exec.find("up") == []


def test_second_instance_failure_reverts_the_first(seeded):
    """DIFY_DB_PASSWORD lives in the shared postgres AND dify-db."""
    seeded.exec.on(_is_psql("dify-db"), rc=2, lines=[REFUSED])
    before = seeded.env_file.read_text()
    r = seeded.client.post("/api/secrets/DIFY_DB_PASSWORD/rotate")
    assert r.status_code == 502
    assert seeded.env_file.read_text() == before
    statements = [(a[3], sql) for a, sql in _alters(seeded)]
    assert [c for c, _ in statements] == ["postgres", "dify-db", "postgres"]
    assert "'dify-db-old'" in statements[-1][1]          # shared role put back


def test_failed_revert_is_reported(seeded, caplog):
    import logging
    from api.secrets import ROTATION_NOT_ROLLED_BACK
    seeded.exec.on(_is_psql("dify-db"), rc=2, lines=[REFUSED])
    calls = {"n": 0}

    def second_shared_call_fails(a):
        if _is_psql("postgres")(a) and "dify-db" not in a:
            calls["n"] += 1
            return calls["n"] == 2
    seeded.exec.on(second_shared_call_fails, rc=2, lines=["server closed the connection"])
    with caplog.at_level(logging.ERROR, logger="api.secrets"):
        detail = seeded.client.post("/api/secrets/DIFY_DB_PASSWORD/rotate").json()["detail"]["message"]
    assert detail == ROTATION_NOT_ROLLED_BACK
    assert "could NOT restore role dify in postgres" in caplog.text


def _container(api, name, rc, lines):
    """Override the autouse 'everything is running' rule for one container."""
    api.exec.rules.insert(0, lambda a: (rc, list(lines)) if _inspect(name)(a) else None)


def test_database_container_that_was_never_deployed_is_skipped(seeded):
    """The host runs no Dify: dify-db does not exist, so only the shared role changes."""
    _container(seeded, "dify-db", 1, ["Error: No such container: dify-db"])
    r = seeded.client.post("/api/secrets/DIFY_DB_PASSWORD/rotate")
    assert r.status_code == 200, r.text
    assert r.json()["not_deployed"] == ["dify-db"]
    assert [a[3] for a, _ in _alters(seeded)] == ["postgres"]
    assert _env(seeded)["DIFY_DB_PASSWORD"] != "dify-db-old"


def test_stopped_database_container_blocks_rotation(seeded, caplog):
    import logging
    from api.secrets import ROTATION_DB_STOPPED
    _container(seeded, "dify-db", 0, ["false"])
    before = seeded.env_file.read_text()
    with caplog.at_level(logging.ERROR, logger="api.secrets"):
        r = seeded.client.post("/api/secrets/DIFY_DB_PASSWORD/rotate")
    assert r.status_code == 502 and r.json()["detail"]["message"] == ROTATION_DB_STOPPED
    assert "dify-db is stopped" in caplog.text
    assert seeded.env_file.read_text() == before
    assert _alters(seeded) == []                  # nothing changed anywhere


def test_rotate_all_reports_not_deployed_containers(seeded):
    _container(seeded, "dify-db", 1, ["Error: No such container: dify-db"])
    body = seeded.client.post("/api/secrets/rotate-all").json()
    assert body["status"] == "rotated" and body["not_deployed"] == ["dify-db"]


# ── rotate-all ──────────────────────────────────────────────────────────────

def test_rotate_all_rotates_only_rotatable_managed_secrets(seeded):
    before = _env(seeded)
    body = seeded.client.post("/api/secrets/rotate-all").json()
    after = _env(seeded)
    for k in ("HUGGINGFACE_TOKEN", "WANDB_API_KEY", "GHCR_TOKEN", "GHCR_USER",
              "KOVATI_OS_MODE", "AUTHENTIK_SECRET_KEY"):
        assert after[k] == before[k], k
    rotated = {"POSTGRES_ADMIN_PASSWORD", "LANGFUSE_DB_PASSWORD", "LANGFUSE_NEXTAUTH_SECRET",
               "DIFY_DB_PASSWORD", "MINIO_ROOT_PASSWORD"}
    assert set(body["rotated"]) == rotated
    assert all(after[k] != before[k] and TOKEN.fullmatch(after[k]) for k in rotated)
    assert [s["key"] for s in body["skipped"]] == ["AUTHENTIK_SECRET_KEY"]
    assert body["status"] == "rotated"


def test_rotate_all_recreates_each_consumer_once(seeded):
    _running(seeded, "langfuse", "minio", "dify-api")
    body = seeded.client.post("/api/secrets/rotate-all").json()
    # the other Dify consumers (worker, beat, plugin daemon; #244) are listed but not running
    assert sorted(s["service"] for s in body["services"] if s["status"] == "recreated") == [
        "dify-api", "langfuse", "minio"]
    assert {s["service"] for s in body["services"] if s["status"] == "not running"} >= {
        "dify-worker", "dify-beat", "dify-plugin-daemon"}
    assert len(seeded.exec.find("--force-recreate", "langfuse")) == 1


def test_rotate_all_continues_past_a_failure(seeded):
    seeded.exec.on(_is_psql("dify-db"), rc=2, lines=[REFUSED])
    before = _env(seeded)
    body = seeded.client.post("/api/secrets/rotate-all").json()
    assert body["status"] == "partial"
    assert [f["key"] for f in body["failed"]] == ["DIFY_DB_PASSWORD"]
    assert _env(seeded)["DIFY_DB_PASSWORD"] == before["DIFY_DB_PASSWORD"]
    assert _env(seeded)["MINIO_ROOT_PASSWORD"] != before["MINIO_ROOT_PASSWORD"]


# ── configuration consistency ───────────────────────────────────────────────

def test_every_internal_secret_in_env_example_is_managed():
    from config import MANAGED_SECRETS, CONFIG_SCHEMA_MAP
    example = (REPO / "docker" / ".env.example").read_text(encoding="utf-8")
    keys = set(re.findall(r"^([A-Z0-9_]+)=", example, re.MULTILINE))
    internal = {k for k in keys if any(w in k for w in SECRET_WORDS)} - set(CONFIG_SCHEMA_MAP)
    internal.discard("MCP_ACCEPT_LEGACY_TOKEN")  # an on/off flag, not a secret
    assert internal - set(MANAGED_SECRETS) == set()


def test_managed_secret_consumers_exist_in_compose():
    from config import MANAGED_SECRETS
    for key, spec in MANAGED_SECRETS.items():
        for compose_file, service in spec["recreate"]:
            doc = yaml.safe_load((REPO / "docker" / compose_file).read_text(encoding="utf-8"))
            assert service in doc["services"], (key, compose_file, service)
            text = str(doc["services"][service])
            # `${KEY:-}` where an empty value is valid (an upgrade without the key);
            # the per-server MCP tokens fall back to the shared one (#215)
            assert any(ref in text for ref in (f"${{{key}}}", f"${{{key}:-}}",
                                               f"${{{key}:-${{MCP_AUTH_TOKEN}}}}")), (key, service)


def test_deployed_container_points_env_file_at_a_writable_env():
    svc = yaml.safe_load((REPO / "docker" / "compose.loadout.yml").read_text(encoding="utf-8"))
    lm = svc["services"]["loadout-manager"]
    env = dict(e.split("=", 1) for e in lm["environment"])
    mount = next(v for v in lm["volumes"]
                 if isinstance(v, dict) and v["target"] == env["ENV_FILE"])
    assert mount["source"] == "./.env" and not mount.get("read_only")
    assert mount["bind"]["create_host_path"] is False


# ── #221: no import of the entry-point module by name ───────────────────────

def test_secrets_api_gets_the_loadout_manager_from_a_hook_not_an_import(api, lm):
    from api import secrets
    assert secrets._main() is lm.main
    src = (REPO / "loadout-manager" / "api" / "secrets.py").read_text()
    assert not re.search(r"^\s*(import main\b|from main import)", src, re.M)


def test_secrets_api_fails_clearly_when_unbound(monkeypatch):
    from api import secrets
    monkeypatch.setattr(secrets, "_host", None)
    with pytest.raises(RuntimeError, match="bind_host"):
        secrets._main()
    assert secrets.active_profile_env() is None      # best effort, never raises


def test_rotation_uses_the_bound_module_not_a_second_copy(api, lm, monkeypatch):
    """A fake host with its own slot: the rotation claims and releases there."""
    from api import secrets
    events = []

    class Host:
        state = {"switching": False}
        _claim_rotation = staticmethod(lambda: events.append("claim") or True)
        _release_rotation = staticmethod(lambda: events.append("release"))
        active_profile_compose_env = staticmethod(lambda: None)

    monkeypatch.setattr(secrets, "_host", Host)
    api.env_file.write_text(ENV_SAMPLE)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    api.client.post("/api/secrets/MINIO_ROOT_PASSWORD/rotate")
    assert events == ["claim", "release"]


# ── psql echoes the statement: the password must not reach the log (#310) ────

def test_psql_error_echoing_the_statement_does_not_log_the_password(seeded, monkeypatch, caplog):
    import logging
    new_pw = "NEWpw-Zx9'quote_AbC"
    old_pw = "langfuse-db-old"
    monkeypatch.setattr(seeded.secrets.secrets, "token_urlsafe", lambda n=32: new_pw)
    _running(seeded, "langfuse")
    echo = [
        'ERROR:  syntax error at or near "x"',
        f"LINE 1: ALTER ROLE \"langfuse\" WITH PASSWORD '{new_pw.replace(chr(39), chr(39) * 2)}';",
        "                                               ^",
        f"LINE 1: ... WITH PASSWORD '{old_pw}",      # cut: no closing quote
    ]
    seeded.exec.on(_is_psql(), rc=2, lines=echo)
    with caplog.at_level(logging.ERROR, logger="api.secrets"):
        r = seeded.client.post("/api/secrets/LANGFUSE_DB_PASSWORD/rotate")
    assert r.status_code == 502
    assert "ALTER ROLE langfuse" in caplog.text            # still logged ...
    assert "syntax error" in caplog.text                   # ... with the useful part
    for pw in (new_pw, new_pw.replace("'", "''"), "Zx9", old_pw):
        assert pw not in caplog.text and pw not in r.text


def test_redact_psql_removes_literals_and_context():
    from api.secrets import _redact_psql
    out = ("ERROR:  role \"x\" does not exist\n"
           "LINE 1: ALTER ROLE \"x\" WITH PASSWORD 'abc''def';\n"
           "                          ^\n"
           "detail: abc'def was rejected")
    red = _redact_psql(out, "abc'def")
    assert "does not exist" in red
    assert "abc" not in red and "def" not in red and "LINE" not in red


def test_rotating_minios_password_recreates_it_with_its_init(seeded, monkeypatch):
    """#68: minio runs as 10900 on /data/minio that minio-init-permissions hands it, so
    its recreate runs without --no-deps (compose runs the init first and waits)."""
    monkeypatch.setattr(seeded.secrets, "COMPOSE_DIR", REPO / "docker")
    _running(seeded, "minio")
    r = seeded.client.post("/api/secrets/MINIO_ROOT_PASSWORD/rotate")
    assert {"service": "minio", "status": "recreated"} in r.json()["services"]
    (up,) = seeded.exec.find("up")
    assert up[-3:] == ["-d", "--force-recreate", "minio"] and "--no-deps" not in up
    assert up[up.index("-f") + 1].endswith("compose.storage.yml")
