"""Open WebUI must not be claimable by the first stranger who opens it (#245).

Open WebUI (v0.13.5, backend/open_webui/routers/auths.py `signup`) lets the first
sign-up through while the user table is empty and makes that person admin, whatever
ENABLE_SIGNUP says; only ENABLE_LOGIN_FORM=false would stop it, and that locks every
real user out. The supported headless alternative is WEBUI_ADMIN_EMAIL +
WEBUI_ADMIN_PASSWORD (main.py lifespan -> utils/auth.py `create_admin_user`): the
container creates the admin at start, only while there are no users, and then turns
sign-up off. An install that already has users is not touched.

compose.webui.yml therefore passes those variables with non-fatal defaults (a host
.env without the new secret must still start; `${VAR:?}` would fail the whole file on
every stop/switch), and init-secrets.sh generates the password. Trusted-header login
(WEBUI_AUTH_TRUSTED_EMAIL_HEADER) is rejected on purpose: it trusts any request that
reaches :3000 with that header and replaces the login of the existing users.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE_TEXT = (REPO / "docker" / "compose.webui.yml").read_text(encoding="utf-8")
INIT = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")


def _env():
    items = yaml.safe_load(COMPOSE_TEXT)["services"]["open-webui"]["environment"]
    return dict(i.split("=", 1) for i in items)


def test_headless_admin_is_configured_with_non_fatal_defaults():
    env = _env()
    assert env["WEBUI_ADMIN_EMAIL"] == "${WEBUI_ADMIN_EMAIL:-admin@kovati.local}"
    # empty default: no password is ever baked into the repo; empty = Open WebUI skips creation
    assert env["WEBUI_ADMIN_PASSWORD"] == "${WEBUI_ADMIN_PASSWORD:-}"
    assert env["WEBUI_ADMIN_NAME"] == "${WEBUI_ADMIN_NAME:-Admin}"


def test_no_required_variable_form_in_the_file():
    # `${VAR:?}` would make compose fail for the whole file (every down/switch) on a
    # docker/.env that predates the new secret.
    code = "\n".join(l for l in COMPOSE_TEXT.splitlines() if not l.strip().startswith("#"))
    assert ":?" not in code


def test_sign_in_is_not_weakened():
    env = _env()
    assert env["ENABLE_SIGNUP"] == "false"
    assert env["DEFAULT_USER_ROLE"] == "user"
    # the login form must stay on (turning it off locks existing users out) and auth must
    # stay on (WEBUI_AUTH=false logs everyone in as a shared admin)
    for name in ("ENABLE_LOGIN_FORM", "WEBUI_AUTH", "ENABLE_INITIAL_ADMIN_SIGNUP"):
        assert name not in env
    # trusted-header auth is only safe if :3000 is unreachable without Caddy
    assert not [k for k in env if k.startswith("WEBUI_AUTH_TRUSTED")]


def test_env_example_documents_an_empty_password():
    example = (REPO / "docker" / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^WEBUI_ADMIN_PASSWORD=$", example, re.M)
    assert "--ensure-webui-admin" in example


def test_secret_is_managed_but_not_rotatable():
    from config import GENERATED_SECRETS, MANAGED_SECRETS
    assert "WEBUI_ADMIN_PASSWORD" in GENERATED_SECRETS
    spec = MANAGED_SECRETS["WEBUI_ADMIN_PASSWORD"]
    # only used to create the first admin: rotating it would just make .env lie
    assert spec["rotate"] and spec["recreate"] == []


def test_init_secrets_generates_it_and_has_an_ensure_mode():
    assert re.search(r"^WEBUI_ADMIN_PASSWORD=\$\(gen32\)$", INIT, re.M)
    assert re.search(r"^WEBUI_ADMIN_PASSWORD=\$\{WEBUI_ADMIN_PASSWORD\}$", INIT, re.M)
    assert "--ensure-webui-admin" in INIT
    assert " WEBUI_ADMIN_PASSWORD " in re.search(r'^GENERATED_KEYS="(.*)"$', INIT, re.M).group(1)


@pytest.mark.parametrize("script", ["update.sh", "start-all.sh", "deploy-phase05.sh"])
def test_scripts_that_apply_the_webui_stack_ensure_the_password(script):
    text = (REPO / "scripts" / script).read_text(encoding="utf-8")
    assert "lib/webui-admin.sh" in text
    assert "ensure_webui_admin" in text
    # a failure must warn, not abort: compose.webui.yml starts without it
    for line in text.splitlines():
        if "ensure_webui_admin" in line and not line.lstrip().startswith("#") and "||" not in line \
                and not line.lstrip().startswith("if "):
            raise AssertionError(f"{script}: unguarded call: {line}")


# ── behaviour of `init-secrets.sh --ensure-webui-admin` against a scratch tree ──

@pytest.fixture
def tree(tmp_path):
    if not shutil.which("openssl") or not shutil.which("bash"):
        pytest.skip("needs bash and openssl")
    (tmp_path / "scripts" / "lib").mkdir(parents=True)
    (tmp_path / "docker").mkdir()
    shutil.copy(REPO / "scripts" / "init-secrets.sh", tmp_path / "scripts")
    for lib in ("env-file.sh", "workstation-host.sh"):
        shutil.copy(REPO / "scripts" / "lib" / lib, tmp_path / "scripts" / "lib")
    return tmp_path


def _ensure(tree):
    return subprocess.run(["bash", str(tree / "scripts" / "init-secrets.sh"), "--ensure-webui-admin"],
                          capture_output=True, text=True)


def _lines(tree):
    return (tree / "docker" / ".env").read_text().splitlines()


def test_ensure_adds_a_password_and_touches_nothing_else(tree):
    (tree / "docker" / ".env").write_text("FOO=1\nWEBUI_SECRET_KEY=abc\nBAR=2")  # no trailing newline
    r = _ensure(tree)
    assert r.returncode == 0, r.stderr
    lines = _lines(tree)
    assert lines[:3] == ["FOO=1", "WEBUI_SECRET_KEY=abc", "BAR=2"]
    assert re.fullmatch(r"WEBUI_ADMIN_PASSWORD=[0-9a-f]{32}", lines[3]) and len(lines) == 4
    assert lines[3].split("=", 1)[1] not in r.stdout + r.stderr          # never printed


def test_ensure_fills_an_empty_value_in_place(tree):
    (tree / "docker" / ".env").write_text("A=1\nWEBUI_ADMIN_PASSWORD=\nB=2\n")
    assert _ensure(tree).returncode == 0
    lines = _lines(tree)
    assert lines[0] == "A=1" and lines[2] == "B=2"
    assert re.fullmatch(r"WEBUI_ADMIN_PASSWORD=[0-9a-f]{32}", lines[1]) and len(lines) == 3


def test_ensure_never_replaces_an_existing_password(tree):
    before = "A=1\nWEBUI_ADMIN_PASSWORD=keep-me-please\n"
    (tree / "docker" / ".env").write_text(before)
    r = _ensure(tree)
    assert r.returncode == 0
    assert (tree / "docker" / ".env").read_text() == before


def test_ensure_without_an_env_file_fails_and_creates_none(tree):
    assert _ensure(tree).returncode != 0
    assert not (tree / "docker" / ".env").exists()
