"""
A numeric setting that is not a number, or is out of range, gets the default
instead of stopping the service; and compose hands PIPER_VOICE to the manager.

The import-time settings are read by a fresh interpreter, so that reloading a
module does not replace the objects other tests hold.
"""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "loadout-manager"

# setting -> (expression that reads the parsed value, default, valid text, parsed, bad texts)
IMPORT_TIME = {
    "LOADOUT_MAX_REQUEST_MB": ("request_size.MAX_REQUEST_BYTES", 10 * 1024 * 1024, "25",
                               25 * 1024 * 1024, ["10MB", "-1", "0", "inf", "nan", "1e300"]),
    "VOICE_MAX_UPLOAD_MB": ("voice.MAX_UPLOAD_BYTES", 25 * 1024 * 1024, "0.5", 512 * 1024,
                            ["25MB", "-1", "0", "inf", "nan", "1e300"]),
    "ALERT_FIRING_STALE_HOURS": ("alerts.FIRING_STALE_AFTER.total_seconds()", 8 * 3600, "1.5", 5400,
                                 ["8h", "-1", "0", "inf", "nan", "1e300"]),
    "KOVATI_SETUP_PULL_TIMEOUT": ("setup.PULL_TIMEOUT_S", 3600, "90", 90,
                                  ["1h", "1.5", "-1", "0", "9" * 400]),
    "KOVATI_UPDATE_PULL_IDLE_TIMEOUT": ("stack.PULL_IDLE_TIMEOUT_S", 3600, "90", 90,
                                        ["1h", "1.5", "-1", "0", "9" * 400]),
    "LOADOUT_GPU_COUNT": ("custom_loadouts.GPU_COUNT", 4, "2", 2,
                          ["two", "-1", "0", "inf", "nan", "1000000000"]),
    "LOADOUT_GPU_VRAM_GB": ("custom_loadouts.CARD_VRAM_GB", 24, "16", 16,
                            ["24GB", "-1", "0", "inf", "nan"]),
}

READ = """
import json, sys
sys.path.insert(0, sys.argv[1])
from api import alerts, custom_loadouts, request_size, setup, stack, voice
print(json.dumps([{}]))
""".format(", ".join(expr for expr, *_ in IMPORT_TIME.values()))


def _import_with(values):
    """The parsed settings of a process started with ``values``, and its stderr."""
    env = {k: v for k, v in os.environ.items() if k not in IMPORT_TIME}
    env.update(values)
    done = subprocess.run([sys.executable, "-c", READ, str(APP)], env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return dict(zip(IMPORT_TIME, json.loads(done.stdout.splitlines()[-1]))), done.stderr


@pytest.mark.parametrize("name, bad", [(n, b) for n, row in IMPORT_TIME.items() for b in row[4]])
def test_a_bad_value_does_not_stop_the_import_and_gets_the_default(main_module, name, bad):
    got, stderr = _import_with({name: bad})
    assert got[name] == IMPORT_TIME[name][1]
    assert f"{name} is not a number" in stderr


@pytest.mark.parametrize("text", ["", "  "], ids=["empty", "blank"])
def test_empty_values_get_the_defaults_without_a_warning(main_module, text):
    got, stderr = _import_with({name: text for name in IMPORT_TIME})
    assert got == {name: row[1] for name, row in IMPORT_TIME.items()}
    assert "is not a number" not in stderr


def test_valid_values_are_used(main_module):
    got, _ = _import_with({name: row[2] for name, row in IMPORT_TIME.items()})
    assert got == {name: row[3] for name, row in IMPORT_TIME.items()}


# ── read per request ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, slots", [
    (None, 4), ("", 4), ("four", 4), ("-1", 4), ("0", 4), ("1000", 4), ("2", 2),
])
def test_gpu_slots_without_telemetry(api, monkeypatch, text, slots):
    from api import metrics
    monkeypatch.setattr(metrics, "_read_gpus", lambda: ({}, "no NVML", {}))
    if text is None:
        monkeypatch.delenv("LOADOUT_GPU_SLOTS", raising=False)
    else:
        monkeypatch.setenv("LOADOUT_GPU_SLOTS", text)
    r = api.client.get("/api/metrics/gpu")
    assert r.status_code == 200, r.text
    assert [k for k in r.json() if k.startswith("GPU")] == [f"GPU{i}" for i in range(slots)]


@pytest.mark.parametrize("text, port", [
    ("", 5432), ("db", 5432), ("-1", 5432), ("0", 5432), ("70000", 5432), ("6000", 6000),
])
def test_postgres_port(main_module, monkeypatch, text, port):
    from api import storage
    monkeypatch.setenv("POSTGRES_PORT", text)
    assert storage._postgres_port() == port


@pytest.mark.parametrize("text, port", [
    ("", 8801), ("http", 8801), ("-1", 8801), ("70000", 8801), ("0", 0), ("9000", 9000),
])
def test_llm_proxy_port(main_module, monkeypatch, text, port):
    from api import llm_proxy
    monkeypatch.setenv("LLM_PROXY_PORT", text)
    assert llm_proxy.proxy_port() == port


def test_the_warning_does_not_repeat_the_value(main_module, monkeypatch, caplog):
    from api import log_limit
    from api.env_number import env_number
    log_limit._warned.clear()
    monkeypatch.setenv("SOME_SETTING", "pasted-by-mistake")
    with caplog.at_level(logging.WARNING):
        assert env_number("SOME_SETTING", 7, minimum=1, maximum=9) == 7
    assert "SOME_SETTING" in caplog.text and "pasted-by-mistake" not in caplog.text


def test_the_switch_timeouts_survive_a_bad_value(main_module, monkeypatch):
    """LOADOUT_UP_TIMEOUT and its neighbours, read when the manager starts."""
    from api import switch_steps
    for text, seconds in (("900", 900), ("0", 1), ("-5", 1), ("5m", 300), ("", 300)):
        monkeypatch.setenv("LOADOUT_UP_TIMEOUT", text)
        assert switch_steps._env_seconds("LOADOUT_UP_TIMEOUT", 300) == seconds, text


# ── compose ──────────────────────────────────────────────────────────────────

def test_every_service_that_names_the_piper_voice_gets_the_same_one():
    seen = {}
    for compose, service, key in (("compose.loadout.yml", "loadout-manager", "PIPER_VOICE"),
                                  ("compose.voice.yml", "piper", "PIPER_VOICE"),
                                  ("compose.voice.yml", "piper-openai", "PIPER_VOICE"),
                                  ("compose.webui.yml", "open-webui", "AUDIO_TTS_VOICE")):
        doc = yaml.safe_load((REPO / "docker" / compose).read_text(encoding="utf-8"))
        env = dict(e.split("=", 1) for e in doc["services"][service]["environment"])
        seen[service] = env[key]
    assert set(seen.values()) == {"${PIPER_VOICE:-en_US-lessac-high}"}, seen
