"""Open WebUI single sign-on through Authentik (#452): native OIDC, off by default.

Each OIDC line in compose.webui.yml renders as `NAME=<docker/.env value>` when its
WEBUI_OIDC_* key is set, and otherwise as a throwaway ENABLE_COMMUNITY_SHARING value
that the real entry, listed after the block, overrides. No two items may ever be
equal: Compose up to 2.24.1 refuses such a file, newer releases (as in CI) do not,
so that rule is checked here. scripts/tests/test-webui-oidc.sh renders both cases
with real compose; also here is the handling of the client secret.
"""

import itertools
import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((REPO / "docker" / "compose.webui.yml").read_text(encoding="utf-8"))
ENV_LIST = COMPOSE["services"]["open-webui"]["environment"]
CONDITIONAL = re.compile(r"^\$\{(WEBUI_OIDC_\w+):\+(\w+)=\}\$\{\1:-([^}]*)\}$")
REAL = "ENABLE_COMMUNITY_SHARING=false"


def _oidc_entries():
    return [m.groups() for m in map(CONDITIONAL.match, ENV_LIST) if m]


def _interpolated(set_keys):
    """The list as compose sees it before merging, with these keys set. Entries
    outside the block stay as written: their names differ, so they cannot collide."""
    out = []
    for entry in ENV_LIST:
        m = CONDITIONAL.match(entry)
        if m:
            key, name, fallback = m.groups()
            entry = f"{name}=value" if key in set_keys else fallback
        out.append(entry)
    return out


def _merged(items):
    return dict(i.split("=", 1) for i in items)          # the later entry wins


def test_every_mention_of_an_oidc_key_has_the_conditional_form():
    # `NAME=${KEY:-}` would put an empty variable into the default container
    assert [e for e in ENV_LIST if "WEBUI_OIDC_" in e and not CONDITIONAL.match(e)] == []
    assert {name for _, name, _ in _oidc_entries()} == {
        "OAUTH_CLIENT_ID", "OAUTH_CLIENT_SECRET", "OPENID_PROVIDER_URL", "OPENID_REDIRECT_URI",
        "OAUTH_PROVIDER_NAME", "ENABLE_OAUTH_SIGNUP", "OAUTH_MERGE_ACCOUNTS_BY_EMAIL",
        "SSL_CERT_FILE"}


def test_no_two_items_are_equal_whatever_keys_are_set():
    keys = [key for key, _, _ in _oidc_entries()]
    for n in range(len(keys) + 1):
        for chosen in itertools.combinations(keys, n):
            items = _interpolated(set(chosen))
            assert len(items) == len(set(items)), chosen


def test_the_real_entry_overrides_every_throwaway_value():
    assert ENV_LIST.count(REAL) == 1
    for i, entry in enumerate(ENV_LIST):
        m = CONDITIONAL.match(entry)
        if m:
            name, value = m.group(3).split("=", 1)
            assert name == "ENABLE_COMMUNITY_SHARING" and i < ENV_LIST.index(REAL), m.group(1)
            assert value.lower() != "true", m.group(1)   # harmless even if it did win
    assert _merged(_interpolated(set()))["ENABLE_COMMUNITY_SHARING"] == "false"


def test_the_block_adds_nothing_but_its_own_names():
    plain = [e for e in ENV_LIST if not CONDITIONAL.match(e)]
    assert _merged(_interpolated(set())) == _merged(plain)
    assert set(_merged(plain)).isdisjoint(name for _, name, _ in _oidc_entries())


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
