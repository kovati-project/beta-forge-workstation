"""docker/.env.example names every variable the repo reads from docker/.env.

A new ${VAR} in a compose file, a new env_file_value in a host script or a new
setting in loadout-manager fails here until the example documents it, as
`KEY=` or `# KEY=`. A commented image tag also has to show the compose default.
"""

import re
from pathlib import Path

import config

REPO = Path(__file__).resolve().parents[2]
DOCKER = REPO / "docker"
MANAGER = REPO / "loadout-manager"

# Read, but deliberately without a line in the example. Give the reason.
NOT_IN_EXAMPLE = {
    "REPO_ROOT",           # exported by the deploy scripts; the manager corrects it (#379)
    "N8N_ENCRYPTION_KEY",  # retired: start-all.sh removes the line (lib/n8n-key.sh)
}

EXAMPLE = (DOCKER / ".env.example").read_text(encoding="utf-8")
# KEY -> (commented, value)
LINES = {m[2]: (bool(m[1]), m[3].strip()) for m in
         re.finditer(r"^(# )?([A-Z][A-Z0-9_]*)=(.*)$", EXAMPLE, re.M)}


def _code(path):
    """The file without its comments (a # at the start or after a space)."""
    return re.sub(r"(^|[ \t])#.*$", "", path.read_text(encoding="utf-8"), flags=re.M)


def _compose_references():
    """(file, name, default or None) for every ${VAR} / $VAR compose interpolates."""
    pattern = re.compile(r"(?<!\$)\$(?:\{([A-Z_][A-Z0-9_]*)(?::?-([^}]*))?|([A-Z_][A-Z0-9_]*))")
    for path in sorted(DOCKER.glob("*.yml")):
        for m in pattern.finditer(_code(path)):
            yield path.name, m[1] or m[3], m[2]


def _script_keys():
    """Keys the host scripts name when they read docker/.env."""
    pattern = re.compile(
        r"(?:env_file_value|env_file_compose|env_file_assigns|read_env_value)"
        r"\s+\"?\$[^\s\"]+\"?\s+([A-Z][A-Z0-9_]*)"
        r"|(?:env_file_value\s+docker/\.env|\benv_value)\s+([A-Z][A-Z0-9_]*)")
    scripts = [*(REPO / "scripts").glob("*.sh"), *(REPO / "scripts" / "lib").glob("*.sh")]
    return {m[1] or m[2] for path in scripts for m in pattern.finditer(_code(path))}


def _manager_keys():
    """Settings page keys, and the constants naming a key read from docker/.env."""
    keys = {row[1] for row in config.CONFIG_SCHEMA}
    constant = re.compile(r"^[A-Z_]*SETTING = \"([A-Z][A-Z0-9_]*)\"", re.M)
    for path in (MANAGER / "api").glob("*.py"):
        keys.update(constant.findall(path.read_text(encoding="utf-8")))
    return keys


def _missing(names):
    return sorted(set(names) - set(LINES) - NOT_IN_EXAMPLE)


def test_every_compose_variable_is_in_the_example():
    assert _missing(name for _, name, _ in _compose_references()) == []


def test_every_key_the_scripts_read_is_in_the_example():
    keys = _script_keys()
    assert {"CADDY_ENABLED", "WORKSTATION_HOST", "WHISPER_MODEL"} <= keys  # the scan works
    assert _missing(keys) == []


def test_every_loadout_manager_setting_is_in_the_example():
    keys = _manager_keys()
    assert {"KOVATI_OS_MODE", "LOADOUT_REQUIRE_AUTH"} <= keys  # the scan works
    assert _missing(keys) == []


def test_commented_image_tags_show_the_compose_default():
    wrong = [(cf, name, LINES[name][1], default)
             for cf, name, default in _compose_references()
             if name.endswith("_TAG") and default is not None
             and name in LINES and LINES[name][1] != default]
    assert wrong == []
