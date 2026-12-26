"""
server.py's numeric settings: a bad value neither stops the server nor lifts a
limit. Each case imports server.py in a fresh interpreter. No container needed.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent

pytest.importorskip("mcp")
pytest.importorskip("uvicorn")

# setting -> (attribute of server, default, maximum)
SETTINGS = {
    "MCP_PORT": ("PORT", 3102, 65535),
    "CODE_EXEC_MAX_TIMEOUT": ("MAX_TIMEOUT", 30, 3600),
    "CODE_EXEC_MAX_OUTPUT_BYTES": ("MAX_OUTPUT", 64 * 1024, 16 * 1024 * 1024),
}

READ = """
import json, sys
sys.path[:0] = sys.argv[1:]
import server
print(json.dumps([server.PORT, server.MAX_TIMEOUT, server.MAX_OUTPUT]))
"""


def _import_with(name, value):
    """The setting as a server started with ``name=value`` has it, and its stderr."""
    env = {k: v for k, v in os.environ.items() if k not in SETTINGS}
    env[name] = value
    done = subprocess.run(
        [sys.executable, "-c", READ, str(HERE.parent), str(HERE.parents[1] / "common")],
        env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    got = dict(zip(SETTINGS, json.loads(done.stdout)))
    return got[name], done.stderr


@pytest.mark.parametrize("name", SETTINGS)
@pytest.mark.parametrize("bad", ["ten", "1.5", "unlimited", "-1", "0", "over"])
def test_a_bad_value_gets_the_default(name, bad):
    _, default, maximum = SETTINGS[name]
    got, stderr = _import_with(name, str(maximum + 1) if bad == "over" else bad)
    assert got == default
    assert f"{name} is not a whole number" in stderr


@pytest.mark.parametrize("name", SETTINGS)
def test_an_empty_value_gets_the_default(name):
    got, stderr = _import_with(name, "")
    assert got == SETTINGS[name][1] and "is not a whole number" not in stderr


@pytest.mark.parametrize("name", SETTINGS)
def test_a_valid_value_is_used(name):
    maximum = SETTINGS[name][2]
    assert _import_with(name, "1")[0] == 1
    assert _import_with(name, str(maximum))[0] == maximum
