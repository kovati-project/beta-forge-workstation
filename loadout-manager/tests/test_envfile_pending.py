"""While a write of docker/.env by the host scripts is unfinished (a
docker/.env.bak-write-* that differs from it, scripts/lib/env-file.sh), the
loadout manager writes nothing to it. All values are fake."""

import pytest

# `api` reads host paths when it is imported: only after conftest.py has redirected them.

CUT = "LANGFUSE_DB_PASSWORD=fake-old\nWEBUI_SECR"
WHOLE = "LANGFUSE_DB_PASSWORD=fake-old\nWEBUI_SECRET_KEY=fake-webui\n"


@pytest.fixture
def envfile(main_module):
    from api import envfile
    return envfile


@pytest.fixture
def env(tmp_path):
    path = tmp_path / "docker" / ".env"
    path.parent.mkdir(exist_ok=True)        # the `api` fixture uses the same one
    path.write_text(CUT)
    (path.parent / ".env.bak-write-abc123").write_text(WHOLE)
    return path


def _refusal(text):
    assert "did not finish" in text and "docker/.env.bak-write-abc123" in text
    assert "fake" not in text


@pytest.mark.parametrize("write", [
    lambda envfile, path: envfile.set_env_values(path, {"LANGFUSE_DB_PASSWORD": "fake-new"}),
    lambda envfile, path: envfile.check_env_values(path, ["LANGFUSE_DB_PASSWORD"]),
])
def test_the_writer_and_its_check_refuse(envfile, env, write):
    with pytest.raises(envfile.EnvPendingError) as refused:
        write(envfile, env)
    _refusal(str(refused.value))
    assert env.read_text() == CUT
    assert (env.parent / ".env.bak-write-abc123").read_text() == WHOLE


def test_a_missing_env_file_is_not_created(envfile, env):
    env.unlink()
    with pytest.raises(envfile.EnvPendingError):
        envfile.set_env_values(env, {"LANGFUSE_DB_PASSWORD": "fake-new"})
    assert not env.exists()


def test_a_copy_that_cannot_be_read_counts(envfile, env, monkeypatch):
    real = type(env).read_bytes

    def read_bytes(path):
        if path.name.startswith(".env.bak-write-"):
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(type(env), "read_bytes", read_bytes)
    with pytest.raises(envfile.EnvPendingError):
        envfile.set_env_values(env, {"LANGFUSE_DB_PASSWORD": "fake-new"})


@pytest.mark.parametrize("name, content", [
    (".env.bak-write-abc123", CUT),             # equal: the write had finished
    (".env.bak-20260101-000000", WHOLE),        # an ordinary backup
    (".env.bak-new-abc123", "JUPYTER"),         # a killed run's partial file
    (".env.bak-kept-abc123", WHOLE),            # set aside by the operator
])
def test_nothing_else_blocks_a_write(envfile, env, name, content):
    (env.parent / ".env.bak-write-abc123").unlink()
    (env.parent / name).write_text(content)
    envfile.set_env_values(env, {"LANGFUSE_DB_PASSWORD": "fake-new"})
    assert env.read_text().startswith("LANGFUSE_DB_PASSWORD=fake-new\n")


def test_secret_generation_writes_nothing(api, env):
    r = api.client.post("/api/setup/generate-secrets")
    assert r.status_code == 409, r.text
    _refusal(r.json()["detail"]["message"])
    assert env.read_text() == CUT


def test_rotation_refuses_before_any_role_changes(api, env):
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    r = api.client.post("/api/secrets/LANGFUSE_DB_PASSWORD/rotate")
    assert r.status_code == 409, r.text
    _refusal(r.json()["detail"]["message"])
    assert env.read_text() == CUT
    assert api.exec.procs == []             # no psql, no compose
