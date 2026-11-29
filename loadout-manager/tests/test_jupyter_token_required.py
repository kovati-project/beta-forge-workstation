"""compose.training.yml must not fall back to a well-known JupyterLab token.

`${JUPYTER_TOKEN:-changeme}` made a notebook server (code execution on the host's
/data) reachable with a guessable token whenever docker/.env lacked the variable.
The variable is now required, and init-secrets.sh must still generate it for a
fresh install so that requirement is satisfied by the normal setup path.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
COMPOSE = (REPO / "docker" / "compose.training.yml").read_text(encoding="utf-8")


def _jupyter_token_lines():
    return [l.strip() for l in COMPOSE.splitlines()
            if "JUPYTER_TOKEN" in l and not l.strip().startswith("#")]


def test_jupyter_token_is_required_not_defaulted():
    lines = _jupyter_token_lines()
    assert len(lines) == 1, lines
    assert re.search(r"\$\{JUPYTER_TOKEN:\?[^}]+\}", lines[0]), lines[0]
    assert "changeme" not in lines[0]
    assert ":-" not in lines[0]


def test_the_error_names_the_fix():
    msg = re.search(r"\$\{JUPYTER_TOKEN:\?([^}]+)\}", COMPOSE).group(1)
    assert "init-secrets.sh --ensure-jupyter-token" in msg


def test_init_secrets_generates_the_token_and_has_an_ensure_mode():
    src = (REPO / "scripts" / "init-secrets.sh").read_text(encoding="utf-8")
    assert re.search(r"^JUPYTER_TOKEN=\$\(gen32\)$", src, re.M)
    assert "--ensure-jupyter-token" in src
    # a regenerated docker/.env must not drop the token it just wrote
    assert " JUPYTER_TOKEN " in re.search(r'^GENERATED_KEYS="(.*)"$', src, re.M).group(1)
