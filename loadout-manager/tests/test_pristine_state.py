"""conftest.py restores the app's module state before every test (pristine.py).
If it stopped covering some kind of state, the suite would go back to depending
on the order it runs in, so each kind is checked here."""

import os
import subprocess
import sys
from collections import deque
from pathlib import Path

import pytest


def test_every_kind_of_module_state_is_put_back(main_module, _as_imported, tmp_path):
    from api import activity, alerts, llm_proxy, service_locks, voice

    main = main_module
    host, feed = llm_proxy._host, activity.activity_log
    running = main.state["running_services"]

    running.append("vllm-fast")                      # a list inside a dict
    main.state["active_profile"] = "idle"
    feed.appendleft({"type": "x"})                   # a deque
    service_locks._claims["vllm-fast"] = (object(), "a restart")
    voice._probe_cache.update(at=1.0, result=(False, "left over"))
    activity.activity_log = deque()                  # a container, rebound
    alerts._loaded = True                            # `global` names
    llm_proxy._host = object()
    profiles = tmp_path / "profiles.yaml"
    profiles.write_text("a: 1")
    main._profiles_cache._key, main._profiles_cache._value = ("k",), "stale"   # a FileCache

    _as_imported.restore()

    assert main.state["active_profile"] is None
    assert main.state["running_services"] == []
    assert activity.activity_log is feed and not feed
    assert service_locks._claims == {}
    assert voice._probe_cache == {"at": 0.0, "result": None}
    assert alerts._loaded is False
    assert llm_proxy._host is host is main
    assert main._profiles_cache.get([profiles], lambda: "fresh") == "fresh"


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_test_run_removes_its_scratch_dir_and_no_other(tmp_path, workers):
    other = tmp_path / "loadout-tests-of-another-run"
    other.mkdir()
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-n", workers, "-p", "no:cacheprovider",
         "--basetemp", str(tmp_path / "base"), "tests/test_ui_files.py"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=120,
        env={**{k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")},
             "TMPDIR": str(tmp_path), "TEMP": str(tmp_path), "TMP": str(tmp_path)})

    assert run.returncode == 0, run.stdout + run.stderr
    assert list(tmp_path.glob("loadout-tests-*")) == [other]
