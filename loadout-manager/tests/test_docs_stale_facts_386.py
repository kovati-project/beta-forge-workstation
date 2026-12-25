"""The documented trusted-proxies check must print something with auth off (#386).

log_startup_posture names the trusted proxies only when authentication is
enforced, which it is not by default, so grepping the log for them finds nothing.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

MANAGER = Path(__file__).resolve().parents[1]
REPO = MANAGER.parent
DOCS = ["CHANGELOG.md", "docs/security-api-access.md"]
COMMAND = re.compile(r"docker exec loadout-manager python -c '(from api import access; [^']+)'")


@pytest.mark.parametrize("doc", DOCS)
def test_documented_check_prints_caddys_address_with_auth_off(doc, tmp_path):
    text = (REPO / doc).read_text(encoding="utf-8")
    assert "grep 'trusted proxies'" not in text
    code = COMMAND.search(text).group(1)
    # A clean environment: no LOADOUT_* from the test session, no docker/.env.
    env = {"PATH": os.environ.get("PATH", ""), "ENV_FILE": str(tmp_path / "no.env"),
           "PYTHONDONTWRITEBYTECODE": "1"}
    if "SYSTEMROOT" in os.environ:  # Windows cannot start Python without it
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    done = subprocess.run([sys.executable, "-c", code], cwd=MANAGER, env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "172.29.250.254/32"
