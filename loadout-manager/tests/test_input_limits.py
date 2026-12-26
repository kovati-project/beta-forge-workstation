"""Upper bounds on text the API saves or passes on (api/limits.py): an oversized
value is refused before anything is written or forwarded, and one at the limit is
still accepted. The Alertmanager webhook cuts instead of refusing.

httpx is swapped for a MockTransport (or a stub that fails the test), so nothing
leaves the process.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

REPO = Path(__file__).resolve().parents[2]
HUGE = "x" * 200_000


def _refused(r, field, status=422):
    """A clear refusal naming the field, without the submitted value in it."""
    assert r.status_code == status, r.text[:300]
    assert field in r.json()["detail"]["message"]
    assert len(r.content) < 2000


def _upstream(monkeypatch, module, handler=None):
    """Record what ``module`` sends; without a handler, nothing may be sent."""
    seen = []
    real = httpx.AsyncClient

    def handle(request):
        seen.append(request)
        assert handler is not None, f"nothing may be sent: {request.method} {request.url.path}"
        return handler(request)

    monkeypatch.setattr(module, "httpx", SimpleNamespace(
        AsyncClient=lambda *a, **kw: real(*a, transport=httpx.MockTransport(handle), **kw),
        HTTPError=httpx.HTTPError, ConnectError=httpx.ConnectError,
        TimeoutException=httpx.TimeoutException, HTTPStatusError=httpx.HTTPStatusError))
    return seen


# ── models ───────────────────────────────────────────────────────────────────

@pytest.fixture
def vllm(api, monkeypatch, tmp_path):
    from api import models
    root = tmp_path / "data"
    monkeypatch.setattr(models, "MODELS_ROOT", root / "models")
    monkeypatch.setattr(models, "CHECKPOINTS_ROOT", root / "checkpoints")
    monkeypatch.setattr(models, "VLLM_MODEL_DIR", root / "models" / "vllm")
    (root / "models" / "vllm").mkdir(parents=True)
    monkeypatch.setattr(models, "_download_state", {})
    return SimpleNamespace(client=api.client, dir=root / "models" / "vllm", models=models,
                           root=root)


@pytest.mark.parametrize("path,body,field", [
    ("/api/models/local/register", {"path": HUGE, "name": "m"}, "path"),
    ("/api/models/local/register", {"path": "/data/models/m", "name": "n" * 256}, "name"),
    ("/api/models/vllm/activate", {"slot": HUGE, "model": "m"}, "slot"),
    ("/api/models/vllm/activate", {"slot": "4gpu", "model": HUGE}, "model"),
    ("/api/models/vllm/download", {"repo_id": "o/" + HUGE, "local_name": "m"}, "repo_id"),
    ("/api/models/vllm/download", {"repo_id": "o/m", "local_name": HUGE}, "local_name"),
])
def test_oversized_model_fields_are_refused(vllm, path, body, field):
    _refused(vllm.client.post(path, json=body), field)
    assert list(vllm.dir.iterdir()) == []
    assert vllm.models._download_state == {}


# 100 characters, 300 bytes: more than a file name can have, which used to be a 500.
WIDE = "€" * 100


def test_a_name_too_long_in_bytes_is_refused_not_a_500(vllm):
    src = vllm.root / "models" / "custom"
    src.mkdir(parents=True)
    (src / "config.json").write_text("{}")

    r = vllm.client.post("/api/models/local/register", json={"path": str(src), "name": WIDE})
    assert r.status_code == 400, r.text
    r = vllm.client.post("/api/models/vllm/activate", json={"slot": "4gpu", "model": WIDE})
    assert r.status_code == 404, r.text
    r = vllm.client.post("/api/models/vllm/download", json={"repo_id": "o/m", "local_name": WIDE})
    assert r.status_code == 400, r.text
    r = vllm.client.delete(f"/api/models/vllm/incomplete/{'n' * 400}")
    assert r.status_code == 404, r.text
    assert list(vllm.dir.iterdir()) == []


def test_the_longest_file_name_is_still_a_model_name(vllm, symlinks):
    src = vllm.root / "models" / "custom"
    src.mkdir(parents=True)
    (src / "config.json").write_text("{}")
    name = "n" * 255

    r = vllm.client.post("/api/models/local/register", json={"path": str(src), "name": name})
    assert r.status_code == 200, r.text
    r = vllm.client.post("/api/models/vllm/activate", json={"slot": "4gpu", "model": name})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("params,field", [({"q": HUGE[:513]}, "q"),
                                          ({"task": HUGE[:257]}, "task")])
def test_oversized_hub_search_is_not_sent(api, monkeypatch, params, field):
    from api import models
    seen = _upstream(monkeypatch, models)
    _refused(api.client.get("/api/models/hf/search", params=params), field)
    assert seen == []


# ── voice ────────────────────────────────────────────────────────────────────

@pytest.fixture
def voice(api, lm, monkeypatch):
    from api import voice as mod
    lm.make_active("inference-4gpu")        # a loadout with whisper

    def handler(request):
        if request.url.path.endswith("/transcriptions"):
            return httpx.Response(200, json={"text": "ok"})
        return httpx.Response(200, content=b"RIFF")

    seen = _upstream(monkeypatch, mod, handler)
    return SimpleNamespace(client=api.client, seen=seen)


@pytest.mark.parametrize("body,field", [({"text": "a" * 100_001}, "text"),
                                        ({"text": "hi", "voice": "v" * 257}, "voice")])
def test_oversized_speech_is_not_sent_to_piper(voice, body, field):
    _refused(voice.client.post("/api/voice/synthesize", json=body), field)
    assert voice.seen == []


def test_speech_at_the_limit_is_sent_whole(voice):
    r = voice.client.post("/api/voice/synthesize", json={"text": "a" * 100_000})
    assert r.status_code == 200, r.text
    assert len(json.loads(voice.seen[0].content)["input"]) == 100_000


def test_a_long_upload_name_is_cut_and_keeps_its_extension(voice):
    r = voice.client.post("/api/voice/transcribe",
                          files={"file": ("a" * 1000 + ".webm", b"audio", "audio/webm")})
    assert r.status_code == 200, r.text
    assert b'filename="' + b"a" * 250 + b'.webm"' in voice.seen[0].content


# ── settings and setup (docker/.env) ─────────────────────────────────────────

def test_oversized_setting_is_not_written(api):
    api.env_file.write_text("GHCR_USER=octocat\n")
    r = api.client.patch("/api/config/GHCR_USER", json={"value": "v" * (16 * 1024 + 1)})
    _refused(r, "value")
    assert api.env_file.read_text() == "GHCR_USER=octocat\n"

    r = api.client.patch("/api/config/GHCR_USER", json={"value": "v" * (16 * 1024)})
    assert r.status_code == 200, r.text
    assert "v" * (16 * 1024) in api.env_file.read_text()


def test_an_ip_with_an_endless_zone_id_is_not_written(api):
    api.env_file.write_text("GHCR_USER=octocat\n")
    r = api.client.post("/api/setup/network", json={"lan_ip": "fe80::1%" + HUGE})
    assert r.status_code == 400, r.text[:300]
    assert r.json()["detail"]["message"] == "lan_ip is not an IP address"
    assert api.env_file.read_text() == "GHCR_USER=octocat\n"


# ── Authentik users ──────────────────────────────────────────────────────────

NEW_USER = {"username": "dave", "email": "dave@x.test", "password": "pw-long-enough"}


@pytest.fixture
def authentik(lm, monkeypatch):
    from api import admin
    monkeypatch.setattr(admin, "AUTHENTIK_TOKEN", "test-token")
    seen = _upstream(monkeypatch, admin)
    return SimpleNamespace(client=lm.client, seen=seen)


@pytest.mark.parametrize("over,field", [
    ({"username": "u" * 257}, "username"),
    ({"email": "e" * 321}, "email"),
    ({"password": "p" * 4097}, "password"),
    ({"name": "n" * 513}, "name"),
    ({"groups": ["g"] * 257}, "groups"),
    ({"groups": ["g" * 257]}, "groups.0"),
])
def test_oversized_user_is_not_sent_to_authentik(authentik, over, field):
    r = authentik.client.post("/api/admin/users", json={**NEW_USER, **over})
    _refused(r, field)
    assert authentik.seen == []


@pytest.mark.parametrize("body,field", [
    ({"email": "e" * 321}, "email"),
    ({"name": "n" * 513}, "name"),
    ({"groups": ["g"] * 257}, "groups"),
    ({"groups": ["g" * 257]}, "groups.0"),
])
def test_oversized_user_change_is_not_sent_to_authentik(authentik, body, field):
    _refused(authentik.client.patch("/api/admin/users/3", json=body), field)
    assert authentik.seen == []


# ── alert routing ────────────────────────────────────────────────────────────

def test_oversized_alert_routing_is_not_written(lm, monkeypatch, tmp_path):
    from api import operations
    path = tmp_path / "alertmanager.yml"
    original = (REPO / "configs/prometheus/alertmanager.yml").read_text()
    path.write_text(original)
    monkeypatch.setattr(operations, "ALERTMANAGER_CONFIG", str(path))
    seen = _upstream(monkeypatch, operations)

    r = lm.client.patch("/api/operations/alert-routing",
                        json={"inhibit_rules": [{"equal": ["a" * 1_000_000]}]})
    assert r.status_code == 413, r.text[:300]
    assert "too large" in r.json()["detail"]["message"]
    assert len(r.content) < 2000
    assert path.read_text() == original and seen == []


# ── Alertmanager webhook: cut, never refused ─────────────────────────────────

def test_long_alert_text_is_cut_and_the_alert_is_kept(lm, monkeypatch, tmp_path):
    from api import alerts, notify
    history = tmp_path / "alert-history.json"
    monkeypatch.setattr(alerts, "ALERT_HISTORY_PATH", history)
    monkeypatch.setattr(alerts, "_history", {})
    monkeypatch.setattr(alerts, "_loaded", False)
    sent = []
    monkeypatch.setattr(notify, "schedule", sent.append)

    alert = {"status": "firing",
             "labels": {"alertname": HUGE, "severity": "critical", "instance": HUGE,
                        "component": "c" * 8192},
             "annotations": {"summary": HUGE},
             "startsAt": datetime.now(timezone.utc).isoformat(),
             "generatorURL": HUGE, "fingerprint": HUGE}
    r = lm.client.post("/api/alerts/webhook",
                       json={"version": "4", "receiver": HUGE, "alerts": [alert]})
    assert r.status_code == 200, r.text

    (rec,) = json.loads(history.read_text())["alerts"]
    for field in ("name", "instance", "summary", "generator_url", "fingerprint", "receiver"):
        assert len(rec[field]) == 8192 and rec[field].endswith("…"), field
    assert rec["component"] == "c" * 8192          # at the limit: as sent
    assert len(sent[0]["alerts"][0]["annotations"]["summary"]) == 8192
    assert history.stat().st_size < 100_000


# ── custom loadouts ──────────────────────────────────────────────────────────

PAIR_B_COMFY = {"name": "pair-b-comfy", "description": "Pair B plus ComfyUI",
                "services": ["vllm-pair-b", "comfyui"], "vram_required_gb": 60}


@pytest.mark.parametrize("field,value", [("incompatible_with", "idle"),
                                         ("incompatible_with", "dual-stack"),
                                         ("exclusive_gpus", "0")])
def test_a_loadout_list_of_endless_repeats_is_not_saved(lm, field, value):
    body = {**PAIR_B_COMFY, field: [value] * 100_000}
    r = lm.client.post("/loadouts", json=body)
    assert r.status_code == 422, r.text[:300]
    assert f"{field} has more than 256 entries" in r.json()["detail"]["errors"]
    assert len(r.content) < 2000
    assert not lm.main.custom_loadouts.CUSTOM_PATH.exists()


def test_a_loadout_list_at_the_limit_is_saved(lm):
    r = lm.client.post("/loadouts", json={**PAIR_B_COMFY, "incompatible_with": ["idle"] * 256})
    assert r.status_code == 201, r.text


# ── assistant config ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("body,needle", [
    ({"base_url": "http://vllm-4gpu:8000/" + "p" * 2048}, "base_url is longer than 2048"),
    ({"provider": "anthropic", "base_url": "https://a.example/" + "p" * 2048},
     "base_url is longer than 2048"),
    ({"provider": "bedrock", "region": "us" + "-east" * 100 + "-1"}, "region must be"),
])
def test_oversized_assistant_setting_is_not_saved(lm, body, needle):
    r = lm.client.put("/api/assistant/config", json=body)
    assert r.status_code == 422, r.text[:300]
    assert needle in r.json()["detail"]["message"]
    assert len(r.content) < 2000
    assert not lm.main.assistant_api.CONFIG_PATH.exists()


def test_an_assistant_url_at_the_limit_is_saved(lm):
    url = "http://vllm-4gpu:8000/"
    url += "p" * (2048 - len(url))
    r = lm.client.put("/api/assistant/config", json={"base_url": url})
    assert r.status_code == 200, r.text
    assert lm.main.assistant_api.load_config()["base_url"] == url


# ── query strings passed to the file system or Langfuse ──────────────────────

@pytest.mark.parametrize("method,path,params,field", [
    ("GET", "/api/storage/list", {"path": "p" * 4097}, "path"),
    ("GET", "/api/storage/preview", {"path": "p" * 4097}, "path"),
    ("DELETE", "/api/storage/file", {"path": "p" * 4097}, "path"),
    ("GET", "/api/storage/detail", {"type": "filesystem", "name": "n" * 4097}, "name"),
    ("GET", "/api/storage/detail", {"type": "t" * 257, "name": "n"}, "type"),
    ("GET", "/api/traces", {"model": "m" * 513}, "model"),
    ("GET", "/api/traces", {"start_date": "d" * 257}, "start_date"),
    ("GET", "/api/traces", {"end_date": "d" * 257}, "end_date"),
    ("GET", "/api/traces", {"status": "s" * 257}, "status"),
])
def test_oversized_query_strings_are_refused(api, method, path, params, field):
    _refused(api.client.request(method, path, params=params), field)
