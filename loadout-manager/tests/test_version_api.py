"""
GET /api/version and the release-version consistency check (docs/releasing.md).

VERSION at the repository root is the single source of truth. The API reads it
from disk; ui/package.json, its lockfile and the newest CHANGELOG.md entry must
agree with it, so a release cannot be tagged half-bumped. Release workflow:
.github/workflows/release.yml.

App modules are imported inside the tests (via the ``lm`` fixture), not at
module level, like the other test files.
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml
from test_api_access import LAN_IP, _client, _make_key, access, enforce  # noqa: F401

REPO = Path(__file__).resolve().parents[2]
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def _file_version() -> str:
    return (REPO / "VERSION").read_text().strip()


# ── the endpoint ─────────────────────────────────────────────────────────────

def test_version_reports_the_version_file(lm, monkeypatch):
    monkeypatch.delenv("KOVATI_BUILD", raising=False)
    monkeypatch.delenv("GIT_SHA", raising=False)
    r = lm.client.get("/api/version")
    assert r.status_code == 200
    assert r.json() == {"version": _file_version(), "build": "unknown", "commit": "unknown"}


def test_version_reports_build_and_commit_from_the_environment(lm, monkeypatch):
    monkeypatch.setenv("KOVATI_BUILD", "build-42")
    monkeypatch.setenv("GIT_SHA", "abc1234")
    body = lm.client.get("/api/version").json()
    assert body["build"] == "build-42"
    assert body["commit"] == "abc1234"


def test_empty_build_variables_are_unknown_not_blank(lm, monkeypatch):
    # compose passes KOVATI_BUILD=${KOVATI_BUILD:-}: unset on the host arrives empty.
    monkeypatch.setenv("KOVATI_BUILD", "")
    monkeypatch.setenv("GIT_SHA", "  ")
    body = lm.client.get("/api/version").json()
    assert body["build"] == "unknown"
    assert body["commit"] == "unknown"


def test_a_missing_version_file_is_unknown_not_an_error(lm, monkeypatch, tmp_path):
    from api import version as version_api
    monkeypatch.setattr(version_api, "VERSION_FILE", tmp_path / "VERSION")
    assert lm.client.get("/api/version").json()["version"] == "unknown"
    # a directory where compose found no file to mount
    (tmp_path / "VERSION").mkdir()
    assert lm.client.get("/api/version").json()["version"] == "unknown"


def test_version_is_trimmed(lm, monkeypatch, tmp_path):
    from api import version as version_api
    f = tmp_path / "VERSION"
    f.write_text("  9.8.7\n\n")
    monkeypatch.setattr(version_api, "VERSION_FILE", f)
    assert lm.client.get("/api/version").json()["version"] == "9.8.7"


def test_the_app_reports_the_same_version(main_module):
    assert main_module.app.version == _file_version()


def test_version_needs_a_credential_when_enforcement_is_on(lm, enforce, access):
    # Default-deny (api/access.py): the version is not on the open allowlist, so a
    # script on the LAN needs a key; the UI sidebar fetches it signed in.
    assert _client(lm, LAN_IP).get("/api/version").status_code == 401
    key = _make_key(access)
    r = _client(lm, LAN_IP).get("/api/version", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200
    assert r.json()["version"] == _file_version()


def test_compose_gives_the_container_the_version_file():
    # The image build context is loadout-manager/ (it cannot COPY ../VERSION) and
    # /app is bind-mounted from the checkout, so VERSION is mounted at /VERSION:
    # api/version.py is /app/api/version.py there, and parents[2] is "/".
    compose = (REPO / "docker" / "compose.loadout.yml").read_text()
    assert "context: ../loadout-manager" in compose
    assert "- ../loadout-manager:/app:ro" in compose
    assert "- ../VERSION:/VERSION:ro" in compose
    assert "- KOVATI_BUILD=${KOVATI_BUILD:-}" in compose
    assert "- GIT_SHA=${GIT_SHA:-}" in compose


def test_no_script_injects_build_info_into_compose():
    # A GIT_SHA that only some commands set flips the container's compose config
    # hash, so compose would recreate loadout-manager (docker socket, switch
    # state) on alternating commands. Build info is optional docker/.env only.
    offenders = [str(p.relative_to(REPO)) for p in (REPO / "scripts").rglob("*.sh")
                 if p.name != "test-release.sh"
                 and ("GIT_SHA" in p.read_text() or "KOVATI_BUILD" in p.read_text())]
    assert offenders == []

# ── VERSION, package.json, lockfile and CHANGELOG agree ───────────────────────

def test_version_file_is_plain_semver():
    assert SEMVER.match(_file_version()), "VERSION must be X.Y.Z on one line"
    assert (REPO / "VERSION").read_text() == _file_version() + "\n"


def test_ui_package_and_lockfile_match_version():
    v = _file_version()
    pkg = json.loads((REPO / "ui" / "package.json").read_text())
    lock = json.loads((REPO / "ui" / "package-lock.json").read_text())
    assert pkg["version"] == v
    assert lock["version"] == v
    assert lock["packages"][""]["version"] == v


def test_top_changelog_entry_is_the_version():
    text = (REPO / "CHANGELOG.md").read_text()
    # first released heading; "## [Unreleased]" may sit above it
    entries = re.findall(r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}\s*$", text, re.M)
    assert entries, "CHANGELOG.md has no '## [X.Y.Z] - YYYY-MM-DD' entry"
    assert entries[0] == _file_version(), (
        f"top CHANGELOG entry is {entries[0]}, VERSION is {_file_version()}")
    assert len(entries) == len(set(entries)), "duplicate CHANGELOG version"


# ── the release workflow ─────────────────────────────────────────────────────

def _run_step(name, cwd, **env):
    """Run one step of release.yml the way GitHub does (bash -e)."""
    workflow = yaml.safe_load((REPO / ".github" / "workflows" / "release.yml").read_text())
    step = next(s for s in workflow["jobs"]["release"]["steps"] if s.get("name") == name)
    return subprocess.run(["bash", "-e", "-c", step["run"]], cwd=cwd, capture_output=True,
                          text=True, env={**os.environ, "TAG": "v1.2.3", **env}, timeout=30)


@pytest.mark.parametrize("tagged, ok", [("main~1", True), ("main", True), ("side", False)])
@pytest.mark.parametrize("annotated", [True, False])
def test_only_a_tag_on_main_is_released(tmp_path, tagged, ok, annotated):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                       cwd=tmp_path, check=True, capture_output=True, timeout=30)
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "one")
    git("switch", "-q", "-c", "side")
    git("commit", "-q", "--allow-empty", "-m", "not merged")
    git("switch", "-q", "main")
    git("commit", "-q", "--allow-empty", "-m", "two")
    git("update-ref", "refs/remotes/origin/main", "main")
    git("tag", *(["-a", "-m", "x"] if annotated else []), "v1.2.3", tagged)
    done = _run_step("tag is on main", tmp_path)
    assert (done.returncode == 0) is ok, done
    assert ("is not on main" in done.stdout) is not ok


def test_the_release_workflow_fetches_main():
    # Without the full history there is no origin/main to compare the tag with.
    workflow = yaml.safe_load((REPO / ".github" / "workflows" / "release.yml").read_text())
    checkout = workflow["jobs"]["release"]["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["fetch-depth"] == 0


@pytest.mark.parametrize("exists", [True, False])
def test_a_second_run_leaves_the_release_alone(tmp_path, exists):
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\necho "$2 $3" >> calls\n[ "$2" != view ] || exit "$MISSING"\n')
    gh.chmod(0o755)
    done = _run_step("create release", tmp_path, MISSING="0" if exists else "1",
                     PATH=f"{tmp_path}:{os.environ['PATH']}")
    assert done.returncode == 0, done
    calls = (tmp_path / "calls").read_text().splitlines()
    assert calls == ["view v1.2.3"] + ([] if exists else ["create v1.2.3"])


def test_a_version_file_that_is_not_utf8_is_unknown(lm, monkeypatch, tmp_path):
    from api import version as version_api
    f = tmp_path / "VERSION"
    f.write_bytes(b"\xff\xfe1.2.3")
    monkeypatch.setattr(version_api, "VERSION_FILE", f)
    r = lm.client.get("/api/version")
    assert r.status_code == 200 and r.json()["version"] == "unknown"
