"""Open WebUI single sign-on through Authentik (#452): native OIDC, off by default.

Each OIDC line in compose.webui.yml renders as `NAME=<docker/.env value>` when its
WEBUI_OIDC_* key is set, and as a word-for-word copy of an entry already in the list
when it is not, which compose merges away. scripts/tests/test-webui-oidc.sh renders
both cases with real compose; here are the rules that keep it true, and the handling
of the client secret.
"""

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((REPO / "docker" / "compose.webui.yml").read_text(encoding="utf-8"))
ENV_LIST = COMPOSE["services"]["open-webui"]["environment"]
CONDITIONAL = re.compile(r"^\$\{(WEBUI_OIDC_\w+):\+(\w+)=\}\$\{\1:-([^}]*)\}$")


def _oidc_entries():
    return [m.groups() for m in map(CONDITIONAL.match, ENV_LIST) if m]


def test_every_mention_of_an_oidc_key_has_the_conditional_form():
    # `NAME=${KEY:-}` would put an empty variable into the default container
    assert [e for e in ENV_LIST if "WEBUI_OIDC_" in e and not CONDITIONAL.match(e)] == []
    assert {name for _, name, _ in _oidc_entries()} == {
        "OAUTH_CLIENT_ID", "OAUTH_CLIENT_SECRET", "OPENID_PROVIDER_URL", "OPENID_REDIRECT_URI",
        "OAUTH_PROVIDER_NAME", "ENABLE_OAUTH_SIGNUP", "OAUTH_MERGE_ACCOUNTS_BY_EMAIL",
        "SSL_CERT_FILE"}


def test_the_fallback_repeats_an_existing_entry_word_for_word():
    """A fallback that differs from the entry it names would, being later in the
    list, silently override that entry."""
    literals = [e for e in ENV_LIST if not CONDITIONAL.match(e)]
    for key, _, fallback in _oidc_entries():
        assert literals.count(fallback) == 1, key
        name = fallback.split("=", 1)[0]
        assert [e for e in literals if e.startswith(f"{name}=")] == [fallback], key


def test_no_fixed_name_would_be_overridden_by_an_opt_in_line():
    literal = {e.split("=", 1)[0] for e in ENV_LIST if not CONDITIONAL.match(e)}
    assert literal.isdisjoint(name for _, name, _ in _oidc_entries())


def test_the_client_secret_is_never_generated_or_rotated_here():
    """Authentik issues it: a value made up by the wizard, init-secrets.sh or the
    Secrets page would only break the sign-in. Not being in GENERATED_KEYS is what
    makes a re-run of init-secrets.sh keep it."""
    from config import GENERATED_SECRETS, MANAGED_SECRETS
    assert not [k for k in [*MANAGED_SECRETS, *GENERATED_SECRETS] if k.startswith("WEBUI_OIDC_")]
    init = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")
    assert "WEBUI_OIDC_" not in init


def test_the_client_secret_is_redacted(main_module, tmp_path, monkeypatch):
    # main_module first: it installs the pynvml/docker stubs before api is imported
    from api import secrets
    env = tmp_path / ".env"
    env.write_text("WEBUI_OIDC_CLIENT_SECRET=fakeOidcSecret0123456789\n")
    monkeypatch.setattr(secrets, "ENV_FILE", env)
    # by value, wherever it turns up, and by either variable name
    out = secrets.redact("token exchange failed for fakeOidcSecret0123456789\n"
                         "OAUTH_CLIENT_SECRET=someOtherFakeValue42\n"
                         "WEBUI_OIDC_CLIENT_SECRET: 'yetAnotherFake77'\n")
    assert "fakeOidcSecret" not in out
    assert "someOtherFakeValue42" not in out
    assert "yetAnotherFake77" not in out
