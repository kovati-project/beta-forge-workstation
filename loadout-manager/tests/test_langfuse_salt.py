"""#197: Langfuse's SALT comes from docker/.env (LANGFUSE_SALT) and has no default.

langfuse:2 refuses to start without SALT, and a default would be a published value
for hashing API keys. compose.storage.yml therefore requires LANGFUSE_SALT, and
init-secrets.sh must generate it on a fresh install and be able to add it to an
older docker/.env without rotating an existing one (--ensure-langfuse-salt).
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
COMPOSE = (REPO / "docker" / "compose.storage.yml").read_text(encoding="utf-8")
INIT = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")


def _salt_lines():
    return [l.strip() for l in COMPOSE.splitlines()
            if re.search(r"\bSALT=", l) and not l.strip().startswith("#")]


def test_langfuse_gets_its_salt_from_a_required_variable():
    (line,) = _salt_lines()
    assert re.fullmatch(r"- SALT=\$\{LANGFUSE_SALT:\?[^}]+\}", line), line
    assert ":-" not in line


def test_the_error_names_the_fix():
    msg = re.search(r"\$\{LANGFUSE_SALT:\?([^}]+)\}", COMPOSE).group(1)
    assert "init-secrets.sh --ensure-langfuse-salt" in msg
    assert ": " not in msg          # a ": " would turn the YAML list item into a mapping


def test_the_salt_belongs_to_the_langfuse_service():
    block = COMPOSE.split("  langfuse:\n", 1)[1].split("\nvolumes:", 1)[0]
    assert "SALT=${LANGFUSE_SALT:?" in block


def test_init_secrets_generates_it_and_has_an_ensure_mode():
    assert re.search(r"^LANGFUSE_SALT=\$\(gen64\)$", INIT, re.M)
    assert re.search(r"^LANGFUSE_SALT=\$\{LANGFUSE_SALT\}$", INIT, re.M)
    assert "--ensure-langfuse-salt" in INIT
    assert " LANGFUSE_SALT " in re.search(r'^GENERATED_KEYS="(.*)"$', INIT, re.M).group(1)


def test_ensure_never_replaces_an_existing_value():
    body = INIT.split("ensure_langfuse_salt() {", 1)[1].split("\n}\n", 1)[0]
    # the only write happens after the "already set" early return
    assert body.index("already set") < body.index("openssl rand")
    assert "return 0" in body.split("openssl rand")[0]
