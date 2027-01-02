"""Every repo file a running service uses is dealt with by scripts/update.sh.

update.sh decides by path what a pull needs (rebuild, restart, tell the
operator). A file it does not match is silently recorded as applied. This lists
what the compose files mount and build from, runs update.sh's own matching loop
on every tracked file there, and wants each one either matched or listed below
with the reason why nothing has to happen. What update.sh then does is checked by
scripts/tests/test-update-paths.sh.
"""
import os
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
UPDATE_SH = ROOT / "scripts" / "update.sh"

# Nothing to do when one of these changes. fnmatch: "*" also matches "/".
NO_ACTION = {
    # in no image, and no service reads them
    "*/tests/*": "tests",
    "*/pytest.ini": "tests",
    "*/.coveragerc": "tests",
    "*/requirements-dev*": "dev requirements",
    "loadout-manager/requirements-uv.txt": "the lock tool's pin",
    "loadout-manager/requirements.in": "lock source; the image installs requirements.txt",
    "loadout-manager/lock.sh": "writes the lock",
    "overseer/requirements.in": "lock source; the image installs requirements.txt",
    "overseer/lock.sh": "writes the locks",
    "docker/mcp/requirements-ci.txt": "CI requirements",
    "docker/mcp/*.in": "lock sources; the images install the .txt locks",
    "docker/mcp/lock.sh": "writes the locks",
    "ui/tools/*": "development tools",
    "ui/*.md": "docs",
    "ui/eslint.config.js": "lint settings",
    "ui/.gitignore": "git",
    "configs/sso-ca/.gitignore": "git; the certificate beside it is written by setup-sso.sh",
    "configs/alertmanager/*.md": "docs",
    # mounted, but read again by the service whenever it needs them
    "configs/authentik/blueprints/*": "the Authentik worker watches the directory",
    "configs/kohya/*": "read when a training run is started",
    "configs/axolotl/*": "read when a training run is started",
    # in the mounted docker/ directory, read by nothing
    "docker/.env.example": "example file",
    "docker/env-pending/*": "placeholder of a runtime directory",
}

# Mounted files that git does not track.
UNTRACKED = {
    "docker/.env": "the host's own secrets",
    "configs/postgres/init.sql": "rendered from init.sql.template, which update.sh reports",
}

# Not in a compose file: deploy-ui.sh builds the UI into the loadout-manager.
OTHER_SOURCES = {"ui", "VERSION"}


def compose_sources():
    """Repo paths that the compose files mount, read or build from."""
    found = set()

    def add(source):
        if isinstance(source, str) and source.startswith("."):
            path = os.path.normpath(os.path.join("docker", source))
            found.add(path)
        else:
            # a variable could point anywhere, the repo included
            assert not str(source).startswith("$"), f"cannot tell what {source} is"

    for compose in sorted((ROOT / "docker").glob("compose.*.yml")):
        doc = yaml.safe_load(compose.read_text()) or {}
        for kind in ("configs", "secrets"):
            for entry in (doc.get(kind) or {}).values():
                if "file" in (entry or {}):
                    add(entry["file"])
        for service in (doc.get("services") or {}).values():
            for volume in service.get("volumes") or []:
                add(volume.get("source", "") if isinstance(volume, dict) else volume.split(":")[0])
            build = service.get("build")
            if build:
                add(build if isinstance(build, str) else build.get("context", "."))
            env_files = service.get("env_file") or []
            for env_file in [env_files] if isinstance(env_files, str) else env_files:
                add("./" + (env_file["path"] if isinstance(env_file, dict) else env_file))
    return found


def tracked(path):
    out = subprocess.run(["git", "ls-files", "--", path], cwd=ROOT, check=True,
                         capture_output=True, text=True).stdout
    return out.splitlines()


def acted_on(files):
    """The files for which update.sh's matching loop sets any *_CHANGED."""
    text = UPDATE_SH.read_text()
    start = text.index("\nUI_CHANGED=false\n")
    end = 'done <<< "$CHANGED"\n'
    loop = text[start:text.index(end, start) + len(end)]
    script = (
        "docker() { :; }\n"   # in case an arm asks docker: never the real one
        "state() { local v; for v in $(compgen -v | grep '_CHANGED$'); do declare -p \"$v\"; done; }\n"
        "for one in '' \"$@\"; do\n"
        "(\nCHANGED=$one\n" + loop +
        "printf '%s\\t%s\\n' \"$one\" \"$(state | tr '\\n' ' ')\"\n)\ndone\n"
    )
    out = subprocess.run(["bash", "-c", script, "update-paths", *files], cwd=ROOT,
                         check=True, capture_output=True, text=True).stdout
    states = dict(line.split("\t", 1) for line in out.splitlines())
    return {f for f in files if states[f] != states[""]}


def why_no_action(path):
    return next((why for pattern, why in NO_ACTION.items() if fnmatchcase(path, pattern)), None)


def source_files():
    files, untracked = set(), set()
    for source in compose_sources() | OTHER_SOURCES:
        here = tracked(source)
        files.update(here)
        if not here:
            untracked.add(source)
    return sorted(files), untracked


def test_the_compose_files_are_read():
    sources = compose_sources()
    assert {"loadout-manager", "docker/mcp", "docker/minio", "docker",
            "docker/piper-openai/piper_openai.py", "configs/nccl/nccl.conf"} <= sources


def test_every_file_a_service_uses_is_handled_or_listed():
    files, _ = source_files()
    acted = acted_on(files)
    missed = [f for f in files if f not in acted and not why_no_action(f)]
    assert not missed, (
        "a service mounts or is built from these, and scripts/update.sh ignores a change "
        f"to them. Add a case arm there, or list them in NO_ACTION with the reason: {missed}")


def test_nothing_is_done_for_files_listed_as_needing_nothing():
    files, _ = source_files()
    needless = sorted(f for f in acted_on(files) if why_no_action(f))
    assert not needless, f"update.sh acts on files that cannot matter: {needless}"


def test_untracked_mounts_are_listed():
    _, untracked = source_files()
    unknown = sorted(untracked - set(UNTRACKED))
    assert not unknown, f"mounted, not tracked by git; list them in UNTRACKED: {unknown}"
